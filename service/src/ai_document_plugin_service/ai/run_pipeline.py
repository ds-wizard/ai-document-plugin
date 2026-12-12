from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from haystack import Pipeline

from ai_document_plugin_service.ai.assignment.assignment_component import AssignmentComponent
from ai_document_plugin_service.ai.common import (
    Config,
    PipelineMetricsCollector,
    PipelineStats,
    StepUsage,
    get_component_markdown,
    get_component_stats,
)
from ai_document_plugin_service.ai.common.pipeline_runner import run_haystack_pipeline
from ai_document_plugin_service.ai.common.source_ids import build_source_ids, restore_source_paths
from ai_document_plugin_service.ai.generation.cover_page_component import CoverPageComponent
from ai_document_plugin_service.ai.generation.dmp_generator_component import DmpGeneratorComponent
from ai_document_plugin_service.ai.generation.llm import SectionGenerationLLM
from ai_document_plugin_service.ai.knowledgemodel.parser_component import ParserComponent
from ai_document_plugin_service.ai.knowledgemodel.questionnaire_snapshot import StoredReply, build_snapshot
from ai_document_plugin_service.ai.persistence.assignment_loader_component import AssignmentLoaderComponent
from ai_document_plugin_service.ai.persistence.assignment_saver_component import (
    AssignmentSaverComponent,
    DBSaver,
)
from ai_document_plugin_service.ai.polishing.dmp_polisher_component import DmpPolisherComponent
from ai_document_plugin_service.ai.polishing.llm import SectionPolishingLLM
from ai_document_plugin_service.cover_page.cover_page_definition import (
    cover_page_assignment_field_labels,
)
from ai_document_plugin_service.cover_page.cover_page_renderer import CoverPageRenderer
from ai_document_plugin_service.cover_page.translations import translate_cover_page

if TYPE_CHECKING:
    from ai_document_plugin_service.ai.common.llm_client import LLMClient
    from ai_document_plugin_service.ai.common.types import TemplateContent
    from ai_document_plugin_service.ai.persistence.database import Database
    from ai_document_plugin_service.dsw.client import DSWClient
    from ai_document_plugin_service.dsw.models import ProjectVersionList

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str], None]


@dataclass(frozen=True)
class PipelineOutput:
    knowledge_model_uuid: UUID
    markdown: str
    # Generator output before polishing (the text fed into the polisher).
    dmp_pre_polished: str
    stats: PipelineStats
    # The replies the document was generated from, kept to tell later what changed in the questionnaire.
    reply_snapshot: tuple[StoredReply, ...] = ()


@dataclass(frozen=True)
class CoverPagePipelineDependencies:
    generation_prompt: str
    field_labels: dict[str, str]
    renderer: CoverPageRenderer


def _collect_cover_page_dependencies(
    config: Config,
    language: str,
) -> CoverPagePipelineDependencies:
    definition = translate_cover_page(config.cover_definition, language)
    return CoverPagePipelineDependencies(
        generation_prompt=config.cover_page_generation,
        field_labels=cover_page_assignment_field_labels(definition),
        renderer=CoverPageRenderer(definition),
    )


def build_pipeline(
    database: Database, saver: DBSaver, config: Config, llm_client: LLMClient, language: str
) -> Pipeline:
    pipeline = Pipeline()
    cover_page = _collect_cover_page_dependencies(config, language)
    loader_component = AssignmentLoaderComponent(database=database)
    parser_component = ParserComponent()
    assignment_component = AssignmentComponent(llm_client, config)
    assignment_saver_component = AssignmentSaverComponent(saver=saver)
    dmp_generator_component = DmpGeneratorComponent(
        SectionGenerationLLM(llm_client, config, language),
        cover_page_generation_prompt=cover_page.generation_prompt,
        cover_page_llm=SectionGenerationLLM(llm_client, config, language),
        cover_page_field_labels=cover_page.field_labels,
        cover_page_renderer=cover_page.renderer,
    )
    dmp_polisher_component = DmpPolisherComponent(
        SectionPolishingLLM(llm_client, config, language), len(config.cover_definition.sections)
    )
    cover_page_component = CoverPageComponent()

    # COMPONENTS
    pipeline.add_component('loader_component', loader_component)
    pipeline.add_component('parser_component', parser_component)
    pipeline.add_component('assignment_component', assignment_component)
    pipeline.add_component('assignment_saver_component', assignment_saver_component)
    pipeline.add_component('dmp_generator_component', dmp_generator_component)
    pipeline.add_component('dmp_polisher_component', dmp_polisher_component)
    pipeline.add_component('cover_page_component', cover_page_component)

    # CONNECTIONS
    # loader_component -> assignment_component: stored sections are reused, only the missing ones are assigned
    pipeline.connect('loader_component.stored_question_paths', 'assignment_component.stored_question_paths')
    # parser_component -> assignment_component
    pipeline.connect('parser_component.data', 'assignment_component.data')
    # assignment_component -> assignment_saver_component
    pipeline.connect('assignment_component.assignments', 'assignment_saver_component.assignments')
    pipeline.connect('assignment_component.has_new_assignments', 'assignment_saver_component.has_new_assignments')
    # assignment_saver_component -> dmp_generator_component
    pipeline.connect('assignment_saver_component.assignments', 'dmp_generator_component.assignments')
    # dmp_generator_component -> dmp_polisher_component
    pipeline.connect('dmp_generator_component.markdown', 'dmp_polisher_component.markdown')
    # Add the cover page only after the LLM has polished the document body.
    pipeline.connect('dmp_generator_component.cover_page', 'cover_page_component.cover_page')
    pipeline.connect('dmp_polisher_component.markdown', 'cover_page_component.markdown')

    return pipeline


async def run_pipeline(
    questionnaire_uuid: UUID,
    template_uuid: UUID,
    template_data: TemplateContent,
    tenant_uuid: UUID,
    pipeline: Pipeline,
    dsw_client: DSWClient,
    *,
    include_cover_page: bool = False,
    created_at: datetime | None = None,
    project_versions: list[ProjectVersionList],
    on_progress: ProgressCallback | None = None,
) -> PipelineOutput:
    created_at = created_at or datetime.now(tz=UTC)
    pipeline_total_started = time.perf_counter()
    questionnaire_fetch_started = time.perf_counter()
    try:
        km_data = await dsw_client.get_questionnaire_detail(questionnaire_uuid=questionnaire_uuid)
    except Exception:
        logger.exception('Failed to load questionnaire detail', extra={'questionnaire_uuid': str(questionnaire_uuid)})
        raise
    logger.info(
        'Questionnaire detail loaded',
        extra={'duration_ms': round((time.perf_counter() - questionnaire_fetch_started) * 1000, 3)},
    )
    replies = km_data.replies
    source_ids = build_source_ids(replies)
    km = km_data.knowledge_model
    knowledge_model_uuid = km_data.knowledge_model_package.uuid
    knowledge_model_name = km_data.knowledge_model_package.name
    knowledge_model_version = km_data.knowledge_model_package.version

    if on_progress is not None:
        on_progress('Preparing document template')

    pipeline_started = time.perf_counter()
    try:
        result = await run_haystack_pipeline(
            pipeline,
            data={
                'loader_component': {
                    'knowledge_model_uuid': knowledge_model_uuid,
                    'template_uuid': template_uuid,
                },
                'parser_component': {'data': km},
                'assignment_component': {
                    'template_data': template_data,
                    'km': km,
                    'on_progress': on_progress,
                },
                'assignment_saver_component': {
                    'knowledge_model_uuid': knowledge_model_uuid,
                    'knowledge_model_name': knowledge_model_name,
                    'knowledge_model_version': knowledge_model_version,
                    'template_uuid': template_uuid,
                    'tenant_uuid': tenant_uuid,
                },
                'dmp_generator_component': {
                    'replies': replies,
                    'source_ids': source_ids,
                    'km': km,
                    'questionnaire_detail': km_data,
                    'project_versions': project_versions,
                    'created_at': created_at,
                    'include_cover_page': include_cover_page,
                    'on_progress': on_progress,
                },
                'dmp_polisher_component': {
                    'template_data': template_data,
                    'include_cover_page': include_cover_page,
                    'on_progress': on_progress,
                },
            },
            include_outputs_from={
                'assignment_component',
                'assignment_saver_component',
                'dmp_generator_component',
                'dmp_polisher_component',
                'cover_page_component',
            },
        )
    except Exception:
        logger.exception(
            'Pipeline component execution failed',
            extra={'questionnaire_uuid': str(questionnaire_uuid), 'template_uuid': str(template_uuid)},
        )
        raise
    logger.info(
        'Pipeline components finished',
        extra={'duration_ms': round((time.perf_counter() - pipeline_started) * 1000, 3)},
    )
    total_time = time.perf_counter() - pipeline_total_started

    # Persist the complete document, including the cover page added after polishing.
    result_markdown = get_component_markdown(result, 'cover_page_component')
    if result_markdown is None:
        msg = 'Missing markdown output from cover_page_component'
        logger.error(msg, extra={'template_uuid': str(template_uuid)})
        raise RuntimeError(msg)

    # The clean generator output, not its debug_markdown (which embeds the source-question tables).
    dmp_pre_polished = get_component_markdown(result, 'dmp_generator_component')
    if dmp_pre_polished is None:
        msg = 'Missing markdown output from dmp_generator_component'
        logger.error(msg, extra={'template_uuid': str(template_uuid)})
        raise RuntimeError(msg)

    assignment_stats = get_component_stats(result, 'assignment_component')
    generation_stats = get_component_stats(result, 'dmp_generator_component')
    polishing_stats = get_component_stats(result, 'dmp_polisher_component')

    pipeline_stats = collect_stats(result, total_time)
    step_stats = [stats for stats in (assignment_stats, generation_stats, polishing_stats) if stats is not None]
    logger.info(
        'Pipeline summary',
        extra={
            'generation_ms': generation_stats.total_duration_ms if generation_stats is not None else None,
            'polishing_ms': polishing_stats.total_duration_ms if polishing_stats is not None else None,
            'total_pipeline_ms': round(total_time * 1000, 3),
            'total_llm_wait_ms': round(sum(stats.total_llm_wait_ms for stats in step_stats), 3),
            'total_llm_response_ms': round(sum(stats.total_llm_response_ms for stats in step_stats), 3),
        },
    )
    return PipelineOutput(
        knowledge_model_uuid=knowledge_model_uuid,
        markdown=restore_source_paths(result_markdown, source_ids),
        dmp_pre_polished=restore_source_paths(dmp_pre_polished, source_ids),
        stats=pipeline_stats,
        reply_snapshot=tuple(build_snapshot(km, replies)),
    )


def collect_stats(result: Mapping[str, object], total_time: float) -> PipelineStats:
    """Collect per-step LLM usage. Pure, so it can never fail a finished run."""
    assignment_stats = get_component_stats(result, 'assignment_component')
    generation_stats = get_component_stats(result, 'dmp_generator_component')
    polishing_stats = get_component_stats(result, 'dmp_polisher_component')

    metrics = PipelineMetricsCollector()
    metrics.add_step('1. Hierarchical assignment', assignment_stats)
    metrics.add_step('2. DMP generator', generation_stats)
    metrics.add_step('3. DMP polisher', polishing_stats)
    metrics.log_summary(logger)

    return PipelineStats(
        assignment=StepUsage.from_stats(assignment_stats),
        generation=StepUsage.from_stats(generation_stats),
        polishing=StepUsage.from_stats(polishing_stats),
        elapsed_seconds=total_time,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Run the AI document pipeline from the command line.',
    )
    parser.add_argument('--questionnaire-uuid', required=True, type=UUID, help='DSW questionnaire UUID to process.')
    parser.add_argument('--token', required=True, help='DSW bearer token used to fetch the questionnaire.')
    parser.add_argument('--template-uuid', required=True, type=UUID, help='Template UUID stored in the database.')
    return parser.parse_args()
