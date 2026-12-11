import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict, Unpack
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import Column, ColumnElement, Connection, Row, and_, inspect, or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from ai_document_plugin_service.ai.assignment.types import SectionQuestionPaths
from ai_document_plugin_service.ai.common.config import DatabaseConfig, LLMConfig
from ai_document_plugin_service.ai.common.types import TemplateContent
from ai_document_plugin_service.ai.knowledgemodel.questionnaire_snapshot import StoredReply
from ai_document_plugin_service.ai.persistence.errors import TemplateTitleConflictError
from ai_document_plugin_service.ai.persistence.schema import create_persistence_schema
from ai_document_plugin_service.ai.persistence.secret_cipher import SecretCipher
from ai_document_plugin_service.api.types import PipelineStatus, TemplateScope
from ai_document_plugin_service.dsw.paths import QuestionPath

logger = logging.getLogger(__name__)


# Holds the connection of the transaction currently active on this asyncio task, if any.
# Set by PostgresDB.transaction(); read by every operation so it can join that transaction
# instead of opening its own. ContextVar is per-task, so concurrent requests stay isolated.
_active_connection: ContextVar[AsyncConnection | None] = ContextVar('active_connection', default=None)


@dataclass(frozen=True)
class SectionAssignmentsContainer:
    # Question paths of each stored leaf section, by section id.
    question_paths: SectionQuestionPaths
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_rows(cls, row: Row, section_rows: Sequence[Row]) -> 'SectionAssignmentsContainer':
        return cls(
            question_paths={
                section_row.section_id: _parse_question_paths(section_row.question_paths)
                for section_row in section_rows
            },
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


def _parse_question_paths(texts: Sequence[str]) -> list[QuestionPath]:
    """The stored question paths of a section; one that is not a path is skipped, so the others still apply."""
    paths: list[QuestionPath] = []
    for text in texts:
        try:
            paths.append(QuestionPath.parse(text))
        except ValueError:
            logger.warning('Skipping stored assignment path that is not a question path', extra={'question_path': text})
    return paths


@dataclass(frozen=True)
class TemplateRecord:
    """A template row with validated content and ownership for access rules."""

    uuid: UUID
    title: str
    content: TemplateContent
    tenant_uuid: UUID
    user_uuid: UUID | None
    cover_page_version: str | None = None

    @property
    def has_cover_page(self) -> bool:
        return self.cover_page_version is not None

    @property
    def scope(self) -> TemplateScope:
        return TemplateScope.for_user(self.user_uuid)

    @classmethod
    def from_row(cls, row: Row) -> 'TemplateRecord':
        return cls(
            uuid=row.uuid,
            title=row.title,
            content=TemplateContent.model_validate(row.content),
            tenant_uuid=row.tenant_uuid,
            user_uuid=row.user_uuid,
            cover_page_version=row.cover_page_version,
        )


class GenerationUpdate(TypedDict, total=False):
    title: str
    status: str
    knowledge_model_uuid: UUID | None
    error_type: str | None
    error_message: str | None
    result_markdown: str | None
    progress_message: str | None
    named_version: str | None
    source_event_uuid: UUID | None


class GenerationStats(TypedDict, total=False):
    dmp_pre_polished: str | None
    dmp_polished: str | None


@dataclass(frozen=True)
class GenerationRecord:
    """A raw generation (pipeline run) row."""

    run_id: UUID
    questionnaire_uuid: UUID
    template_uuid: UUID
    title: str
    language: str | None
    knowledge_model_uuid: UUID | None
    user_uuid: UUID
    tenant_uuid: UUID
    status: str
    error_type: str | None
    error_message: str | None
    result_markdown: str | None
    progress_message: str | None
    created_at: datetime
    updated_at: datetime
    named_version: str | None = None
    source_event_uuid: UUID | None = None

    @classmethod
    def from_row(cls, row: Row) -> 'GenerationRecord':
        return cls(
            run_id=row.run_id,
            questionnaire_uuid=row.questionnaire_uuid,
            template_uuid=row.template_uuid,
            title=row.title,
            language=row.language,
            knowledge_model_uuid=row.knowledge_model_uuid,
            user_uuid=row.user_uuid,
            tenant_uuid=row.tenant_uuid,
            status=row.status,
            error_type=row.error_type,
            error_message=row.error_message,
            result_markdown=row.result_markdown,
            progress_message=row.progress_message,
            created_at=row.created_at,
            updated_at=row.updated_at,
            named_version=row.named_version,
            source_event_uuid=row.source_event_uuid,
        )


class Database(ABC):
    @abstractmethod
    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Run several operations as one atomic transaction.

        Usage:
        async with database.transaction():
                record = await database.get_template(uuid, tenant, for_update=True)
                ...
                await database.update_template(...)

        Nesting is safe: an inner ``transaction()`` joins the outer one.
        """

    @abstractmethod
    async def create_template(
        self,
        title: str,
        content: TemplateContent,
        tenant_uuid: UUID,
        user_uuid: UUID | None,
        *,
        cover_page_version: str | None = None,
    ) -> UUID:
        """Create a new template in a database backend. Return created template UUID.

        A NULL user_uuid creates a tenant-wide template; a set user_uuid creates a
        personal template owned by that user.
        """

    @abstractmethod
    async def update_template(
        self,
        template_uuid: UUID,
        tenant_uuid: UUID,
        title: str,
        content: TemplateContent,
        *,
        cover_page_version: str | None = None,
    ) -> bool:
        """Update an existing template's title and content. Return whether a row was updated."""

    @abstractmethod
    async def delete_template(
        self,
        template_uuid: UUID,
        tenant_uuid: UUID,
    ) -> bool:
        """Soft-delete a template by marking it deleted. Return whether a row was updated."""

    @abstractmethod
    async def save_assignments(
        self,
        knowledge_model_uuid: UUID,
        knowledge_model_name: str,
        knowledge_model_version: str,
        question_paths: SectionQuestionPaths,
        template_uuid: UUID,
        created_at: datetime | None = None,
    ) -> None:
        """Persist the question paths of each leaf section by section id, replacing the stored sections."""

    @abstractmethod
    async def get_assignments(
        self,
        knowledge_model_uuid: UUID,
        template_uuid: UUID,
    ) -> SectionAssignmentsContainer | None:
        """Get assignments from a database backend."""

    @abstractmethod
    async def list_templates(self, tenant_uuid: UUID, user_uuid: UUID) -> list[TemplateRecord]:
        """List common templates plus the given user's personal templates."""

    @abstractmethod
    async def get_template(
        self,
        template_uuid: UUID,
        tenant_uuid: UUID,
        *,
        for_update: bool = False,
    ) -> TemplateRecord | None:
        """Get a raw template row by uuid and tenant, without visibility filtering.

        Pass ``for_update=True`` inside a ``transaction()`` to lock the row (SELECT ... FOR
        UPDATE) so it cannot change between this read and a follow-up write.
        """

    @abstractmethod
    async def create_generation(
        self,
        questionnaire_uuid: UUID,
        template_uuid: UUID,
        title: str,
        language: str,
        user_uuid: UUID,
        tenant_uuid: UUID,
        status: str,
        named_version: str | None = None,
    ) -> UUID:
        """Create a new generation (pipeline run) row. Return the created run id."""

    @abstractmethod
    async def update_generation(
        self,
        run_id: UUID,
        tenant_uuid: UUID,
        expected_statuses: tuple[str, ...] | None = None,
        **updates: Unpack[GenerationUpdate],
    ) -> GenerationRecord | None:
        """Partially update a generation row and return the updated record.

        Only the fields passed in ``updates`` are changed; any nullable field may be
        set to ``None`` to clear it. Returns ``None`` if no row matches
        ``run_id``/``tenant_uuid`` or its status is outside ``expected_statuses``.
        """

    @abstractmethod
    async def delete_generation(self, run_id: UUID, tenant_uuid: UUID, user_uuid: UUID) -> bool:
        """Delete an owned terminal run and its cascading stats; return whether it existed."""

    @abstractmethod
    async def create_generation_stats(
        self,
        run_id: UUID,
        trace_id: UUID | None,
        **stats: Unpack[GenerationStats],
    ) -> None:
        """Create the stats row of a finished generation."""

    @abstractmethod
    async def save_generation_replies(self, run_id: UUID, replies: Sequence[StoredReply]) -> None:
        """Store the replies a generation was made from."""

    @abstractmethod
    async def get_generation_replies(self, run_id: UUID) -> list[StoredReply]:
        """Get the replies stored with a generation, ordered by path. The caller checks ownership of the run."""

    @abstractmethod
    async def get_generation(
        self,
        run_id: UUID,
        tenant_uuid: UUID,
        user_uuid: UUID,
    ) -> GenerationRecord | None:
        """Get a single generation row, scoped to its owning tenant and user."""

    @abstractmethod
    async def list_generations(
        self,
        questionnaire_uuid: UUID,
        tenant_uuid: UUID,
        user_uuid: UUID,
    ) -> list[GenerationRecord]:
        """List a user's generations for a project, newest first."""

    @abstractmethod
    async def get_llm_settings(self, tenant_uuid: UUID) -> LLMConfig | None:
        """Get the tenant's LLM settings, or ``None`` if the tenant has not configured them."""

    @abstractmethod
    async def save_llm_settings(self, tenant_uuid: UUID, llm_config: LLMConfig, updated_by: UUID) -> None:
        """Create or replace the tenant's LLM settings."""


class PostgresDB(Database):
    def __init__(
        self,
        config: DatabaseConfig,
        secret_cipher: SecretCipher,
    ) -> None:
        self._secret_cipher = secret_cipher
        self.dsn = URL.create(
            drivername='postgresql+psycopg',
            username=config.user,
            password=config.password,
            host=config.host,
            port=config.port,
            database=config.name,
        )
        self.schema_name = _validate_identifier(config.schema)
        self.engine = create_async_engine(self.dsn)
        schema = create_persistence_schema(self.schema_name)
        self.metadata = schema.metadata
        self.assignment_table = schema.assignment_table
        self.assignment_section_table = schema.assignment_section_table
        self.template_table = schema.template_table
        self.generation_table = schema.generation_table
        self.generation_stats_table = schema.generation_stats_table
        self.generation_reply_table = schema.generation_reply_table
        self.llm_settings_table = schema.llm_settings_table
        self._database_verified = False
        logger.info(
            'Initialized Postgres database client',
            extra={
                'db.host': config.host,
                'db.port': config.port,
                'db.name': config.name,
                'db.schema': self.schema_name,
            },
        )

    async def dispose(self) -> None:
        """Close the engine's connection pool. Call on shutdown / when done with this instance."""
        await self.engine.dispose()
        logger.info('Disposed Postgres database engine', extra={'db.schema': self.schema_name})

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        if _active_connection.get() is not None:
            # Already inside a transaction on this task: join it so we commit as one unit.
            yield
            return
        await self._ensure_schema()
        async with self.engine.begin() as connection:
            token = _active_connection.set(connection)
            try:
                yield
            finally:
                _active_connection.reset(token)

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[AsyncConnection]:
        """Yield a connection, joining the active transaction if one is open, else its own.

        Every operation goes through this instead of ``self.engine.begin()`` directly, so a
        call made inside ``transaction()`` reuses that transaction's connection rather than
        opening a second, independent one.

        Yields:
            AsyncConnection: A database connection for the current operation.
        """
        existing = _active_connection.get()
        if existing is not None:
            yield existing
            return
        async with self.engine.begin() as connection:
            yield connection

    def _generation_record_columns(self) -> list[Column[Any]]:
        """Generation columns read into ``GenerationRecord``."""
        return [column for column in self.generation_table.c if column.name in GenerationRecord.__dataclass_fields__]

    def _list_existing_tables(self, connection: Connection) -> set[str]:
        return set(inspect(connection).get_table_names(schema=self.schema_name))

    async def _ensure_schema(self) -> None:
        if self._database_verified:
            return
        logger.debug('Verifying persistence schema availability', extra={'db.schema': self.schema_name})

        async with self.engine.connect() as connection:
            existing_tables = await connection.run_sync(self._list_existing_tables)

        required_tables = {
            'alembic_version',
            'template',
            'assignment',
            'assignment_section',
            'generation',
            'generation_stats',
            'generation_reply',
            'llm_settings',
        }
        missing_tables = sorted(required_tables - existing_tables)

        if missing_tables:
            msg = (
                f'Database schema "{self.schema_name}" is not ready. Missing tables: {", ".join(missing_tables)}. '
                'Startup migrations should create or update these tables. Check the application startup logs and '
                'database configuration.'
            )
            logger.error(
                'Database schema is not ready',
                extra={'db.schema': self.schema_name, 'missing_tables': missing_tables},
            )
            raise RuntimeError(msg)

        self._database_verified = True
        logger.info('Verified persistence schema', extra={'db.schema': self.schema_name})

    async def save_assignments(
        self,
        knowledge_model_uuid: UUID,
        knowledge_model_name: str,
        knowledge_model_version: str,
        question_paths: SectionQuestionPaths,
        template_uuid: UUID,
        created_at: datetime | None = None,
    ) -> None:
        await self._ensure_schema()
        created_at_value = created_at or datetime.now(tz=UTC)
        statement = postgresql_insert(self.assignment_table).values(
            knowledge_model_uuid=knowledge_model_uuid,
            knowledge_model_name=knowledge_model_name,
            knowledge_model_version=knowledge_model_version,
            created_at=created_at_value,
            updated_at=created_at_value,
            template_uuid=template_uuid,
        )
        upsert_statement = statement.on_conflict_do_update(
            index_elements=[
                self.assignment_table.c.knowledge_model_uuid,
                self.assignment_table.c.template_uuid,
            ],
            set_={
                'updated_at': datetime.now(tz=UTC),
            },
        )
        section_table = self.assignment_section_table
        # All stored sections of this template and knowledge model; they are replaced by the current ones below.
        delete_sections_statement = section_table.delete().where(
            (section_table.c.knowledge_model_uuid == knowledge_model_uuid)
            & (section_table.c.template_uuid == template_uuid),
        )

        async with self.transaction(), self._connect() as connection:
            await connection.execute(upsert_statement)
            await connection.execute(delete_sections_statement)
            if question_paths:
                # One row per current leaf section, with the question paths assigned to it.
                await connection.execute(
                    section_table.insert(),
                    [
                        {
                            'knowledge_model_uuid': knowledge_model_uuid,
                            'template_uuid': template_uuid,
                            'section_id': section_id,
                            'question_paths': [str(path) for path in paths],
                        }
                        for section_id, paths in question_paths.items()
                    ],
                )

        logger.info(
            'Saved assignments',
            extra={
                'knowledge_model_uuid': knowledge_model_uuid,
                'template_uuid': str(template_uuid),
                'section_count': len(question_paths),
                'db.schema': self.schema_name,
            },
        )
        logger.debug(
            'Saved assignments for KM package id=%s to %s.assignments',
            knowledge_model_uuid,
            self.schema_name,
        )

    async def create_template(
        self,
        title: str,
        content: TemplateContent,
        tenant_uuid: UUID,
        user_uuid: UUID | None,
        *,
        cover_page_version: str | None = None,
    ) -> UUID:
        template_uuid = uuid4()
        await self._ensure_schema()
        statement = postgresql_insert(self.template_table).values(
            uuid=template_uuid,
            cover_page_version=cover_page_version,
            title=title,
            content=content.model_dump(mode='json', exclude_unset=True),
            tenant_uuid=tenant_uuid,
            user_uuid=user_uuid,
        )

        try:
            async with self._connect() as connection:
                await connection.execute(statement)
        except IntegrityError as exc:
            msg = f'Template with title "{title}" already exists.'
            logger.warning(
                'Template insert failed because title already exists',
                extra={'template_title': title, 'tenant_uuid': str(tenant_uuid), 'db.schema': self.schema_name},
            )
            raise ValueError(msg) from exc
            raise TemplateTitleConflictError(title) from exc

        logger.info(
            'Created template in database',
            extra={
                'template_uuid': str(template_uuid),
                'template_title': title,
                'tenant_uuid': str(tenant_uuid),
                'db.schema': self.schema_name,
            },
        )
        return template_uuid

    async def update_template(
        self,
        template_uuid: UUID,
        tenant_uuid: UUID,
        title: str,
        content: TemplateContent,
        *,
        cover_page_version: str | None = None,
    ) -> bool:
        await self._ensure_schema()
        statement = (
            self.template_table.update()
            .where(
                (self.template_table.c.uuid == template_uuid)
                & (self.template_table.c.tenant_uuid == tenant_uuid)
                & (self.template_table.c.deleted_at.is_(None)),
            )
            .values(
                title=title,
                content=content.model_dump(mode='json', exclude_unset=True),
                cover_page_version=cover_page_version,
                updated_at=datetime.now(tz=UTC),
            )
        )

        try:
            async with self._connect() as connection:
                result = await connection.execute(statement)
        except IntegrityError as exc:
            raise TemplateTitleConflictError(title) from exc

        logger.debug('Updated template uuid=%s in %s.template', template_uuid, self.schema_name)
        return result.rowcount > 0

    async def delete_template(
        self,
        template_uuid: UUID,
        tenant_uuid: UUID,
    ) -> bool:
        await self._ensure_schema()

        statement = (
            self.template_table.update()
            .where(
                (self.template_table.c.uuid == template_uuid)
                & (self.template_table.c.tenant_uuid == tenant_uuid)
                & (self.template_table.c.deleted_at.is_(None)),
            )
            .values(deleted_at=datetime.now(tz=UTC))
        )

        async with self._connect() as connection:
            result = await connection.execute(statement)

        logger.debug('Soft-deleted template uuid=%s in %s.template', template_uuid, self.schema_name)
        return result.rowcount > 0

    async def get_assignments(
        self,
        knowledge_model_uuid: UUID,
        template_uuid: UUID,
    ) -> SectionAssignmentsContainer | None:
        await self._ensure_schema()

        statement = self.assignment_table.select().where(
            (self.assignment_table.c.knowledge_model_uuid == knowledge_model_uuid)
            & (self.assignment_table.c.template_uuid == template_uuid),
        )

        section_table = self.assignment_section_table
        sections_statement = section_table.select().where(
            (section_table.c.knowledge_model_uuid == knowledge_model_uuid)
            & (section_table.c.template_uuid == template_uuid),
        )

        async with self._connect() as connection:
            result = await connection.execute(statement)
            row = result.fetchone()
            section_rows = (await connection.execute(sections_statement)).fetchall() if row is not None else []

        if row is None:
            logger.info(
                'Assignments not found',
                extra={
                    'knowledge_model_uuid': knowledge_model_uuid,
                    'template_uuid': str(template_uuid),
                    'db.schema': self.schema_name,
                },
            )
            return None

        logger.debug(
            'Loaded assignments for KM package id=%s from %s.assignments',
            knowledge_model_uuid,
            self.schema_name,
        )

        return SectionAssignmentsContainer.from_rows(row, section_rows)

    def _template_visible_to_user(self, tenant_uuid: UUID, user_uuid: UUID) -> ColumnElement[bool]:
        """Templates visible to a user: tenant-wide (NULL user) plus their own personal ones."""
        return and_(
            self.template_table.c.tenant_uuid == tenant_uuid,
            self.template_table.c.deleted_at.is_(None),
            or_(
                self.template_table.c.user_uuid.is_(None),
                self.template_table.c.user_uuid == user_uuid,
            ),
        )

    async def list_templates(self, tenant_uuid: UUID, user_uuid: UUID) -> list[TemplateRecord]:
        await self._ensure_schema()
        statement = (
            self.template_table.select()
            .where(self._template_visible_to_user(tenant_uuid, user_uuid))
            .order_by(self.template_table.c.title.asc())
        )

        async with self._connect() as connection:
            result = await connection.execute(statement)
            rows = result.fetchall()

        logger.info(
            'Listed templates from database',
            extra={
                'tenant_uuid': str(tenant_uuid),
                'template_count': len(rows),
                'db.schema': self.schema_name,
            },
        )
        records = []
        for row in rows:
            # Rows saved before content was validated may be invalid. One of them must not break the whole list.
            try:
                records.append(TemplateRecord.from_row(row))
            except ValidationError:
                logger.warning(
                    'Skipping stored template with invalid content',
                    extra={'template_uuid': str(row.uuid), 'tenant_uuid': str(tenant_uuid)},
                )
        return records

    async def get_template(
        self,
        template_uuid: UUID,
        tenant_uuid: UUID,
        *,
        for_update: bool = False,
    ) -> TemplateRecord | None:
        await self._ensure_schema()
        statement = self.template_table.select().where(
            and_(
                self.template_table.c.uuid == template_uuid,
                self.template_table.c.tenant_uuid == tenant_uuid,
                self.template_table.c.deleted_at.is_(None),
            )
        )
        if for_update:
            statement = statement.with_for_update()

        async with self._connect() as connection:
            result = await connection.execute(statement)
            row = result.fetchone()

        if row is None:
            logger.debug(
                'No template found for uuid=%s tenant_uuid=%s in %s.template',
                template_uuid,
                tenant_uuid,
                self.schema_name,
            )
            return None
        return TemplateRecord.from_row(row)

    async def create_generation(
        self,
        questionnaire_uuid: UUID,
        template_uuid: UUID,
        title: str,
        language: str,
        user_uuid: UUID,
        tenant_uuid: UUID,
        status: str,
        named_version: str | None = None,
    ) -> UUID:
        run_id = uuid4()
        await self._ensure_schema()
        statement = self.generation_table.insert().values(
            run_id=run_id,
            questionnaire_uuid=questionnaire_uuid,
            template_uuid=template_uuid,
            title=title,
            language=language,
            user_uuid=user_uuid,
            tenant_uuid=tenant_uuid,
            status=status,
            named_version=named_version,
        )

        async with self._connect() as connection:
            await connection.execute(statement)

        logger.debug(
            'Created generation run_id=%s in %s.generation',
            run_id,
            self.schema_name,
        )
        return run_id

    async def update_generation(
        self,
        run_id: UUID,
        tenant_uuid: UUID,
        expected_statuses: tuple[str, ...] | None = None,
        **updates: Unpack[GenerationUpdate],
    ) -> GenerationRecord | None:
        await self._ensure_schema()

        unknown_fields = set(updates) - GenerationUpdate.__optional_keys__
        if unknown_fields:
            msg = f'Cannot update unknown generation fields: {sorted(unknown_fields)}'
            raise ValueError(msg)

        now = datetime.now(tz=UTC)
        statement = (
            self.generation_table.update()
            .where((self.generation_table.c.run_id == run_id) & (self.generation_table.c.tenant_uuid == tenant_uuid))
            .values(**updates, updated_at=now)
            .returning(*self._generation_record_columns())
        )

        if expected_statuses is not None:
            statement = statement.where(self.generation_table.c.status.in_(expected_statuses))

        async with self._connect() as connection:
            result = await connection.execute(statement)
            row = result.fetchone()

        if row is None:
            return None

        logger.debug(
            'Updated generation run_id=%s in %s.generation',
            run_id,
            self.schema_name,
        )
        return GenerationRecord.from_row(row)

    async def delete_generation(self, run_id: UUID, tenant_uuid: UUID, user_uuid: UUID) -> bool:
        await self._ensure_schema()
        # Keep ownership and terminal-state checks in the DELETE itself. The existing
        # ON DELETE CASCADE foreign key removes generation_stats in the same transaction.
        statement = (
            self.generation_table.delete()
            .where(
                self.generation_table.c.run_id == run_id,
                self.generation_table.c.tenant_uuid == tenant_uuid,
                self.generation_table.c.user_uuid == user_uuid,
                self.generation_table.c.status.in_(
                    (PipelineStatus.SUCCEEDED, PipelineStatus.FAILED, PipelineStatus.CANCELLED)
                ),
            )
            .returning(self.generation_table.c.run_id)
        )
        async with self._connect() as connection:
            result = await connection.execute(statement)
            return result.fetchone() is not None

    async def create_generation_stats(
        self,
        run_id: UUID,
        trace_id: UUID | None,
        **stats: Unpack[GenerationStats],
    ) -> None:
        await self._ensure_schema()
        statement = self.generation_stats_table.insert().values(run_id=run_id, trace_id=trace_id, **stats)

        async with self._connect() as connection:
            await connection.execute(statement)

    async def save_generation_replies(self, run_id: UUID, replies: Sequence[StoredReply]) -> None:
        if not replies:
            return
        await self._ensure_schema()
        rows = [
            {
                'run_id': run_id,
                'path': str(reply.path),
                'value': reply.value_json(),
                'display_text': reply.display_text,
            }
            for reply in replies
        ]

        async with self._connect() as connection:
            await connection.execute(self.generation_reply_table.insert(), rows)

    async def get_generation_replies(self, run_id: UUID) -> list[StoredReply]:
        await self._ensure_schema()
        table = self.generation_reply_table
        statement = select(table).where(table.c.run_id == run_id).order_by(table.c.path)

        async with self._connect() as connection:
            result = await connection.execute(statement)
            rows = result.fetchall()

        return [StoredReply.from_json(row.path, row.value, row.display_text) for row in rows]

    async def get_generation(
        self,
        run_id: UUID,
        tenant_uuid: UUID,
        user_uuid: UUID,
    ) -> GenerationRecord | None:
        await self._ensure_schema()
        statement = select(*self._generation_record_columns()).where(
            and_(
                self.generation_table.c.run_id == run_id,
                self.generation_table.c.tenant_uuid == tenant_uuid,
                self.generation_table.c.user_uuid == user_uuid,
            ),
        )

        async with self._connect() as connection:
            result = await connection.execute(statement)
            row = result.fetchone()

        return GenerationRecord.from_row(row) if row is not None else None

    async def list_generations(
        self,
        questionnaire_uuid: UUID,
        tenant_uuid: UUID,
        user_uuid: UUID,
    ) -> list[GenerationRecord]:
        await self._ensure_schema()
        statement = (
            select(*self._generation_record_columns())
            .where(
                and_(
                    self.generation_table.c.questionnaire_uuid == questionnaire_uuid,
                    self.generation_table.c.tenant_uuid == tenant_uuid,
                    self.generation_table.c.user_uuid == user_uuid,
                ),
            )
            .order_by(self.generation_table.c.created_at.desc())
        )

        async with self._connect() as connection:
            result = await connection.execute(statement)
            rows = result.fetchall()

        return [GenerationRecord.from_row(row) for row in rows]

    async def get_llm_settings(self, tenant_uuid: UUID) -> LLMConfig | None:
        await self._ensure_schema()
        statement = self.llm_settings_table.select().where(self.llm_settings_table.c.tenant_uuid == tenant_uuid)

        async with self._connect() as connection:
            result = await connection.execute(statement)
            row = result.fetchone()

        if row is None:
            return None
        return LLMConfig(
            model=row.model,
            api_key=self._secret_cipher.decrypt(row.api_key),
            api_url=row.api_url,
            parallel_workers=row.max_workers,
        )

    async def save_llm_settings(self, tenant_uuid: UUID, llm_config: LLMConfig, updated_by: UUID) -> None:
        await self._ensure_schema()
        values = {
            'model': llm_config.model,
            'api_url': llm_config.api_url,
            'api_key': self._secret_cipher.encrypt(llm_config.api_key),
            'max_workers': llm_config.parallel_workers,
            'updated_by': updated_by,
            'updated_at': datetime.now(tz=UTC),
        }
        statement = postgresql_insert(self.llm_settings_table).values(tenant_uuid=tenant_uuid, **values)
        upsert_statement = statement.on_conflict_do_update(
            index_elements=[self.llm_settings_table.c.tenant_uuid],
            set_=values,
        )

        async with self._connect() as connection:
            await connection.execute(upsert_statement)

        logger.info(
            'Saved LLM settings',
            extra={
                'tenant_uuid': str(tenant_uuid),
                'user_uuid': str(updated_by),
                'llm_model': llm_config.model,
            },
        )


def _validate_identifier(value: str) -> str:
    if not value.replace('_', '').isalnum() or not (value[0].isalpha() or value[0] == '_'):
        msg = f'Invalid SQL identifier: {value}'
        raise ValueError(msg)
    return value
