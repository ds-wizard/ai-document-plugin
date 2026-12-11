"""Mark existing cover sections using the deployed cover definition.

Run before changing the section count: historical templates stored no boundary.
"""

import sqlalchemy as sa
from alembic import context, op

from ai_document_plugin_service.ai.common.config import load_config

revision = '20261211_02'
down_revision = '20261211_01'
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = context.get_context().version_table_schema
    config = context.config.attributes.get('app_config') or load_config(context.config.attributes.get('config_path'))
    definition = config.cover_definition
    cover_count = len(definition.sections)
    template = sa.table(
        'template',
        sa.column('uuid', sa.Uuid()),
        sa.column('content', sa.JSON()),
        sa.column('cover_page_version', sa.Text()),
        schema=schema,
    )
    connection = op.get_bind()
    records = connection.execute(sa.select(template).where(template.c.cover_page_version.is_not(None))).mappings()
    for record in records:
        content = record['content']
        sections = content['sections']
        # New templates already have an explicit boundary; preserve it.
        if any(section.get('is_cover_section') is True for section in sections):
            continue
        if record['cover_page_version'] != definition.version or len(sections) < cover_count:
            msg = (
                f'Cannot migrate cover sections of template {record["uuid"]}: '
                'deploy the cover definition used to save this template before migrating.'
            )
            raise ValueError(msg)
        if not cover_count:
            continue
        marked_sections = [
            {**section, 'is_cover_section': True} if index < cover_count else section
            for index, section in enumerate(sections)
        ]
        connection.execute(
            template.update()
            .where(template.c.uuid == record['uuid'])
            .values(content={**content, 'sections': marked_sections}),
        )
