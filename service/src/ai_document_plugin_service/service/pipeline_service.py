import asyncio
import logging
import threading
from asyncio import Task
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_document_plugin_service.ai.common.config import Config
from ai_document_plugin_service.ai.common.llm_client import LLMClient
from ai_document_plugin_service.ai.common.llm_error import LLMError
from ai_document_plugin_service.ai.common.run_context import RunLogContext, run_log_context
from ai_document_plugin_service.ai.common.trace_context import get_trace_uuid
from ai_document_plugin_service.ai.knowledgemodel.project_version import resolve_named_version
from ai_document_plugin_service.ai.knowledgemodel.questionnaire_diff import ChangeNode, change_tree
from ai_document_plugin_service.ai.persistence.assignment_loader_component import DBLoader
from ai_document_plugin_service.ai.persistence.assignment_saver_component import DBSaver
from ai_document_plugin_service.ai.persistence.database import (
    Database,
    GenerationRecord,
    GenerationStats,
    GenerationUpdate,
)
from ai_document_plugin_service.ai.run_pipeline import PipelineOutput, build_pipeline, run_pipeline
from ai_document_plugin_service.api.auth import AuthenticatedUser
from ai_document_plugin_service.api.types import (
    ErrorType,
    PipelineErrorResponse,
    PipelineRenameRequest,
    PipelineRunRequest,
    PipelineSaveRequest,
    PipelineStatus,
    PipelineStatusResponse,
    PipelineSummaryResponse,
    QuestionnaireChangeNodeResponse,
    QuestionnaireChangesResponse,
    QuestionnaireValueChangeResponse,
    TemplateDetail,
)
from ai_document_plugin_service.dsw.client import DSWClient
from ai_document_plugin_service.dsw.models import ProjectVersionList
from ai_document_plugin_service.service.errors import ConflictError, NotConfiguredError, NotFoundError
from ai_document_plugin_service.service.pipeline_queue_manager import PipelineQueueManager

logger = logging.getLogger(__name__)

ACTIVE_PIPELINE_STATUSES = (PipelineStatus.QUEUED, PipelineStatus.RUNNING)


def _pipeline_error_from_exception(error: BaseException) -> PipelineErrorResponse:
    # TaskGroup preserves concurrent failures in a group. Show the first failure
    # in the single-error API response; the full group is still logged by the caller.
    if isinstance(error, BaseExceptionGroup):
        return _pipeline_error_from_exception(error.exceptions[0])

    # Handle llm errors
    if isinstance(error, LLMError):
        return PipelineErrorResponse(type=error.error_type, message=error.message)

    return PipelineErrorResponse(
        type=ErrorType.SERVER_ERROR,
        message=ErrorType.SERVER_ERROR.message,
    )


def _generation_error(record: GenerationRecord) -> PipelineErrorResponse | None:
    if record.error_type is None or record.error_message is None:
        return None
    return PipelineErrorResponse(type=ErrorType(record.error_type), message=record.error_message)


def _generation_record_to_status_response(record: GenerationRecord) -> PipelineStatusResponse:
    return PipelineStatusResponse(
        run_id=record.run_id,
        status=PipelineStatus(record.status),
        questionnaire_uuid=record.questionnaire_uuid,
        knowledge_model_uuid=record.knowledge_model_uuid,
        template_uuid=record.template_uuid,
        template_title=record.title,
        error=_generation_error(record),
        result_format='markdown' if record.result_markdown is not None else None,
        result_markdown=record.result_markdown,
        created_at=record.created_at.isoformat(),
        progress_message=record.progress_message,
        updated_at=record.updated_at.isoformat(),
        named_version=record.named_version,
        source_event_uuid=record.source_event_uuid,
    )


def _generation_record_to_summary_response(record: GenerationRecord) -> PipelineSummaryResponse:
    return PipelineSummaryResponse(
        run_id=record.run_id,
        template_uuid=record.template_uuid,
        status=PipelineStatus(record.status),
        template_title=record.title,
        error=_generation_error(record),
        progress_message=record.progress_message,
        created_at=record.created_at.isoformat(),
        updated_at=record.updated_at.isoformat(),
        named_version=record.named_version,
        source_event_uuid=record.source_event_uuid,
    )


def _succeeded_update(output: PipelineOutput, source_event_uuid: UUID) -> GenerationUpdate:
    """The generation fields a finished run writes."""
    return {
        'status': PipelineStatus.SUCCEEDED,
        'knowledge_model_uuid': output.knowledge_model_uuid,
        'result_markdown': output.markdown,
        'progress_message': None,
        'source_event_uuid': source_event_uuid,
    }


def _log_run_stats(output: PipelineOutput) -> None:
    """Emit the run statistics to the log; they are no longer persisted.

    Per-step usage is None for steps that did not run (e.g. assignment when cached assignments are reused).
    """
    stats = output.stats
    fields: dict[str, object] = {'trace_id': get_trace_uuid(), 'elapsed_seconds': stats.elapsed_seconds}
    for step_name, usage in (
        ('assignment', stats.assignment),
        ('generation', stats.generation),
        ('polishing', stats.polishing),
    ):
        fields[f'{step_name}_llm_calls'] = usage.llm_calls if usage else None
        fields[f'{step_name}_input_tokens'] = usage.input_tokens if usage else None
        fields[f'{step_name}_output_tokens'] = usage.output_tokens if usage else None
    logger.info('Generation stats', extra=fields)


def _succeeded_stats(output: PipelineOutput) -> GenerationStats:
    """The analysis-only documents a finished run writes."""
    return {'dmp_pre_polished': output.dmp_pre_polished, 'dmp_polished': output.markdown}


class LlmClientTenantStore:
    """
    Manages LLM Clients for different tenants. Each tenant has its own LLM client with its own config and limits
    """

    def __init__(self) -> None:
        # tenant id -> llm client
        self._clients: dict[UUID, LLMClient] = {}
        self._lock = threading.Lock()

    def get_llm_client(self, tenant_uuid: UUID) -> LLMClient:
        """
        Returns LLM client, creates a new one if it currently doesn't exist
        :param tenant_uuid: Tenant to get the LLM client for.
        """
        with self._lock:
            if tenant_uuid not in self._clients:
                self._clients[tenant_uuid] = LLMClient(tenant_uuid)
            return self._clients[tenant_uuid]


def _log_background_update_failure(task: Task[object]) -> None:
    # Progress-message updates are best-effort and fired without awaiting; this guards
    # against an unhandled exception being silently swallowed.
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error('Failed to persist pipeline progress message', exc_info=error)


def _change_node_response(node: ChangeNode) -> QuestionnaireChangeNodeResponse:
    change = node.change
    return QuestionnaireChangeNodeResponse(
        path=str(node.path),
        kind=node.kind.value,
        title=node.title,
        change=QuestionnaireValueChangeResponse(
            kind=change.kind.value,
            old_value=change.old_value,
            new_value=change.new_value,
        )
        if change is not None
        else None,
        answer=node.answer,
        children=[_change_node_response(child) for child in node.children],
        reachable=node.reachable,
    )


class PipelineService:
    def __init__(
        self,
        pipeline_queue_manager: PipelineQueueManager,
        database: Database,
    ) -> None:
        self.pipeline_queue_manager = pipeline_queue_manager
        self.database = database
        self._llm_clients = LlmClientTenantStore()

    async def get_questionnaire_changes(self, run_id: UUID, auth: AuthenticatedUser) -> QuestionnaireChangesResponse:
        """What changed in the questionnaire's answers since the run was generated.

        Not available for runs that did not store their replies; those have no event baseline either.

        Raises:
            NotFoundError: If the run does not exist or belongs to another user.
        """
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)
        if record.status != PipelineStatus.SUCCEEDED or record.source_event_uuid is None:
            return QuestionnaireChangesResponse(available=False, tree=[])

        stored = await self.database.get_generation_replies(run_id)
        current_detail = await DSWClient(auth.token, auth.api_url).get_questionnaire_detail(record.questionnaire_uuid)
        tree = change_tree(stored, current_detail)
        return QuestionnaireChangesResponse(available=True, tree=[_change_node_response(node) for node in tree])

    async def get_pipeline_status(self, run_id: UUID, auth: AuthenticatedUser) -> PipelineStatusResponse | None:
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            return None

        status = _generation_record_to_status_response(record)
        if status.status != PipelineStatus.QUEUED:
            return status

        # Handle queued progress message (x dmps ahead in queue)
        progress_message = self.pipeline_queue_manager.progress_message(run_id)
        if progress_message is None:
            logger.debug('Queued pipeline status has no queue progress message', extra={'run_id': run_id})
            return status

        return status.model_copy(update={'progress_message': progress_message})

    async def cancel_pipeline(self, run_id: UUID, auth: AuthenticatedUser) -> PipelineStatusResponse:
        # Check ownership before changing persistent state or interrupting the job.
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)

        # expected_statuses filters the existing status column in the same SQL UPDATE.
        # Persist cancellation first so concurrent progress/completion writes are rejected,
        # even while coroutine cancellation is still being delivered.
        updated = await self.database.update_generation(
            run_id,
            auth.tenant_uuid,
            expected_statuses=ACTIVE_PIPELINE_STATUSES,
            status=PipelineStatus.CANCELLED,
            progress_message=None,
        )
        if updated is not None:
            self.pipeline_queue_manager.cancel(run_id)
            return _generation_record_to_status_response(updated)

        # Completion may have won the race. Return the actual terminal state.
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)
        return _generation_record_to_status_response(record)

    async def delete_pipeline(self, run_id: UUID, auth: AuthenticatedUser) -> None:
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)
        if record.status not in {PipelineStatus.SUCCEEDED, PipelineStatus.FAILED, PipelineStatus.CANCELLED}:
            raise ConflictError(ConflictError.PIPELINE_RUN_NOT_DELETABLE_MESSAGE)
        deleted = await self.database.delete_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if not deleted:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)

    async def list_history(self, questionnaire_uuid: UUID, auth: AuthenticatedUser) -> list[PipelineSummaryResponse]:
        records = await self.database.list_generations(questionnaire_uuid, auth.tenant_uuid, auth.user_uuid)
        return [_generation_record_to_summary_response(record) for record in records]

    async def enqueue_pipeline_job(
        self,
        payload: PipelineRunRequest,
        template: TemplateDetail,
        auth: AuthenticatedUser,
        config: Config,
        trace_id: UUID | None,
    ) -> UUID:
        """Queue a pipeline job; concurrency is limited by ``pipeline_queue_manager``.

        Raises:
            NotConfiguredError: If the tenant has no LLM settings saved.
            ConflictError: If this user already has an active run for the project and template.
            NotFoundError: If the template was deleted before admission.
        """
        if await self.database.get_llm_settings(auth.tenant_uuid) is None:
            raise NotConfiguredError
        logger.info(
            'Queueing pipeline job',
            extra={
                'questionnaire_uuid': str(payload.questionnaire_uuid),
                'template_uuid': str(payload.template_uuid),
                'include_cover_page': template.has_cover_page,
            },
        )
        project_versions = await DSWClient(auth.token, auth.api_url).get_project_versions(payload.questionnaire_uuid)
        async with self.database.transaction():
            # Reuse the template row lock to serialize admission, even without prior runs.
            # Keep the lock only for the history check and insert, not pipeline execution.
            locked_template = await self.database.get_template(
                payload.template_uuid,
                auth.tenant_uuid,
                for_update=True,
            )
            if locked_template is None:
                raise NotFoundError(NotFoundError.TEMPLATE_MESSAGE)
            records = await self.database.list_generations(
                payload.questionnaire_uuid,
                auth.tenant_uuid,
                auth.user_uuid,
            )
            if any(
                record.template_uuid == payload.template_uuid and record.status in ACTIVE_PIPELINE_STATUSES
                for record in records
            ):
                raise ConflictError(ConflictError.PIPELINE_ALREADY_ACTIVE_MESSAGE)
            run_id = await self.database.create_generation(
                questionnaire_uuid=payload.questionnaire_uuid,
                template_uuid=payload.template_uuid,
                title=template.title,
                language=payload.language,
                user_uuid=auth.user_uuid,
                tenant_uuid=auth.tenant_uuid,
                status=PipelineStatus.QUEUED,
                named_version=resolve_named_version(project_versions),
            )

        self.pipeline_queue_manager.enqueue(
            run_id,
            lambda: self._run_pipeline_job(
                run_id,
                payload.questionnaire_uuid,
                payload.template_uuid,
                payload.language,
                include_cover_page=template.has_cover_page,
                time_zone=payload.time_zone,
                project_versions=project_versions,
                auth=auth,
                config=config,
            ),
            trace_id=trace_id,
        )
        return run_id

    async def rename_pipeline(
        self, run_id: UUID, payload: PipelineRenameRequest, auth: AuthenticatedUser
    ) -> PipelineStatusResponse:
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)

        updated_record = await self.database.update_generation(run_id, auth.tenant_uuid, title=payload.title)
        if updated_record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)
        return _generation_record_to_status_response(updated_record)

    async def update_pipeline_result(
        self, run_id: UUID, save_request: PipelineSaveRequest, auth: AuthenticatedUser
    ) -> PipelineStatusResponse:
        record = await self.database.get_generation(run_id, auth.tenant_uuid, auth.user_uuid)
        if record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)

        if record.status != PipelineStatus.SUCCEEDED:
            raise ConflictError(ConflictError.PIPELINE_RUN_NOT_FINISHED_MESSAGE)

        updated_record = await self.database.update_generation(
            run_id,
            auth.tenant_uuid,
            result_markdown=save_request.result_markdown,
            progress_message=None,
        )
        if updated_record is None:
            raise NotFoundError(NotFoundError.PIPELINE_RUN_MESSAGE)
        return _generation_record_to_status_response(updated_record)

    async def _run_pipeline_job(
        self,
        run_id: UUID,
        questionnaire_uuid: UUID,
        template_uuid: UUID,
        language: str,
        *,
        include_cover_page: bool,
        time_zone: str,
        project_versions: list[ProjectVersionList],
        auth: AuthenticatedUser,
        config: Config,
    ) -> None:
        try:
            await self._run_pipeline(
                run_id,
                questionnaire_uuid,
                template_uuid,
                language,
                include_cover_page=include_cover_page,
                time_zone=time_zone,
                project_versions=project_versions,
                auth=auth,
                config=config,
            )
        # asyncio.CancelledError inherits BaseException and deliberately bypasses this
        # failure handler: user cancellation must never be persisted as FAILED.
        except Exception as error:
            logger.exception('Pipeline run failed', extra={'run_id': run_id, 'tenant_uuid': str(auth.tenant_uuid)})
            pipeline_error = _pipeline_error_from_exception(error)
            try:
                async with self.database.transaction():
                    record = await self.database.update_generation(
                        run_id,
                        auth.tenant_uuid,
                        expected_statuses=(PipelineStatus.QUEUED, PipelineStatus.RUNNING),
                        status=PipelineStatus.FAILED,
                        error_type=pipeline_error.type,
                        error_message=pipeline_error.message,
                        progress_message=None,
                    )
                    if record is not None:
                        await self.database.create_generation_stats(run_id, get_trace_uuid())
            except Exception:
                logger.exception(
                    'Failed to persist pipeline failure status',
                    extra={'run_id': run_id, 'tenant_uuid': str(auth.tenant_uuid)},
                )

    async def _run_pipeline(
        self,
        run_id: UUID,
        questionnaire_uuid: UUID,
        template_uuid: UUID,
        language: str,
        *,
        include_cover_page: bool,
        time_zone: str,
        project_versions: list[ProjectVersionList],
        auth: AuthenticatedUser,
        config: Config,
    ) -> None:
        template = await self.database.get_template(template_uuid, auth.tenant_uuid)
        if template is None:
            async with self.database.transaction():
                record = await self.database.update_generation(
                    run_id,
                    auth.tenant_uuid,
                    expected_statuses=(PipelineStatus.QUEUED, PipelineStatus.RUNNING),
                    status=PipelineStatus.FAILED,
                    error_type=ErrorType.TEMPLATE_NOT_FOUND,
                    error_message=ErrorType.TEMPLATE_NOT_FOUND.message,
                )
                if record is not None:
                    await self.database.create_generation_stats(run_id, get_trace_uuid())
            logger.error(
                'Pipeline run failed because template was not found',
                extra={'run_id': run_id, 'template_uuid': str(template_uuid), 'tenant_uuid': str(auth.tenant_uuid)},
            )
            return

        record = await self.database.update_generation(
            run_id,
            auth.tenant_uuid,
            expected_statuses=(PipelineStatus.QUEUED,),
            status=PipelineStatus.RUNNING,
            progress_message='Starting pipeline...',
        )
        if record is None:
            # A cancelled queued run must not start, even if it reaches this worker.
            return

        # Read at the start of every run so a queued job uses the settings saved at that moment.
        llm_config = await self.database.get_llm_settings(auth.tenant_uuid)
        if llm_config is None:
            raise NotConfiguredError

        llm_client = self._llm_clients.get_llm_client(auth.tenant_uuid)
        llm_client.update_config(llm_config.model, llm_config.api_key, llm_config.api_url, llm_config.parallel_workers)
        pipeline = build_pipeline(
            loader=DBLoader(self.database),
            saver=DBSaver(self.database),
            config=config,
            llm_client=llm_client,
            language=language,
        )
        logger.info(
            'Pipeline graph built and LLM client configured',
            extra={
                'run_id': run_id,
                'tenant_uuid': str(auth.tenant_uuid),
                'llm_model': llm_client.get_model_name(),
                'llm_max_workers': llm_client.get_max_workers(),
            },
        )

        def on_progress(message: str) -> None:
            # Called synchronously from deep inside the (async) pipeline; fire the DB
            # write without awaiting it so progress reporting never blocks generation.
            # The status filter also discards writes delivered after a terminal state.
            task = asyncio.ensure_future(
                self.database.update_generation(
                    run_id, auth.tenant_uuid, expected_statuses=(PipelineStatus.RUNNING,), progress_message=message
                ),
            )
            task.add_done_callback(_log_background_update_failure)

        # Every execution event (LLM calls, timings, stats) logged inside carries the run identifiers.
        log_context = RunLogContext(
            run_id=run_id,
            questionnaire_uuid=questionnaire_uuid,
            template_uuid=template_uuid,
            template_title=template.title,
            user_uuid=auth.user_uuid,
            tenant_uuid=auth.tenant_uuid,
        )
        with run_log_context(log_context):
            dsw_client = DSWClient(auth.token, auth.api_url)
            # Taken right before the answers are read, so an edit in between only makes the run look
            # changed, never unchanged. A failure here fails the run: it would otherwise lose the change check.
            source_event_uuid = await dsw_client.get_latest_event_uuid(questionnaire_uuid)
            questionnaire = await dsw_client.get_questionnaire_detail(questionnaire_uuid)
            output = await run_pipeline(
                questionnaire=questionnaire,
                template_uuid=template_uuid,
                template_data=template.content,
                tenant_uuid=auth.tenant_uuid,
                pipeline=pipeline,
                on_progress=on_progress,
                created_at=record.created_at.astimezone(ZoneInfo(time_zone)),
                project_versions=project_versions,
                include_cover_page=include_cover_page,
            )
            logger.info(
                'Pipeline generation finished', extra={'knowledge_model_uuid': str(output.knowledge_model_uuid)}
            )
            _log_run_stats(output)

        # Everything the run produced is written in one transaction, so it lands atomically.
        async with self.database.transaction():
            record = await self.database.update_generation(
                run_id,
                auth.tenant_uuid,
                expected_statuses=(PipelineStatus.RUNNING,),
                **_succeeded_update(output, source_event_uuid),
            )
            if record is None:
                # Cancellation won the atomic status transition. Discard the output
                # and skip success stats instead of reviving the cancelled run.
                return
            await self.database.save_generation_replies(run_id, output.reply_snapshot)
            await self.database.create_generation_stats(run_id, get_trace_uuid(), **_succeeded_stats(output))
        logger.info(
            'Pipeline run status updated to succeeded',
            extra={
                'run_id': run_id,
                'tenant_uuid': str(auth.tenant_uuid),
                'knowledge_model_uuid': str(output.knowledge_model_uuid),
                'result_markdown_length': len(output.markdown),
            },
        )
