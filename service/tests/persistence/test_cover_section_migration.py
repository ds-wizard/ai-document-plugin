from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa

migration = import_module('ai_document_plugin_service.migrations.versions.20261209_01_mark_cover_sections')


@pytest.fixture
def migration_database(monkeypatch):
    metadata = sa.MetaData()
    template = sa.Table(
        'template',
        metadata,
        sa.Column('uuid', sa.Uuid(), primary_key=True),
        sa.Column('content', sa.JSON()),
        sa.Column('cover_page_version', sa.Text()),
    )
    engine = sa.create_engine('sqlite://')
    metadata.create_all(engine)
    definition = SimpleNamespace(version='1', sections=[{}])
    monkeypatch.setattr(migration.context, 'get_context', lambda: SimpleNamespace(version_table_schema=None))
    monkeypatch.setattr(
        migration.context,
        'config',
        SimpleNamespace(attributes={'app_config': SimpleNamespace(cover_definition=definition)}),
        raising=False,
    )
    with engine.begin() as connection:
        monkeypatch.setattr(migration.op, 'get_bind', lambda: connection)
        yield connection, template, definition
    engine.dispose()


@pytest.mark.parametrize('cover_count', [0, 1, 2])
def test_migration_marks_only_cover_prefix(cover_count, migration_database):
    connection, template, definition = migration_database
    definition.sections = [{}] * cover_count
    body = {'title': 'Body', 'id': 'custom', 'preview': 'Preview', 'fields': [], 'sections': [{'title': 'Child'}]}
    legacy = {'description': 'Keep metadata', 'sections': [{'title': 'Cover'}] * cover_count + [body]}
    no_cover = {'sections': [body]}
    already_marked = {'sections': [{'title': 'Cover', 'is_cover_section': True}, body]}
    contents = [legacy, no_cover, already_marked]
    identifiers = [uuid4() for _ in contents]
    for identifier, content, version in zip(identifiers, contents, ['1', None, '2'], strict=True):
        connection.execute(template.insert().values(uuid=identifier, content=content, cover_page_version=version))
    migration.upgrade()
    migration.upgrade()
    saved = {row.uuid: row.content for row in connection.execute(sa.select(template))}
    assert saved[identifiers[0]] == {
        **legacy,
        'sections': [{'title': 'Cover', 'is_cover_section': True}] * cover_count + [body],
    }
    assert saved[identifiers[1]] == no_cover
    assert saved[identifiers[2]] == already_marked


@pytest.mark.parametrize(('version', 'sections'), [('2', [{'title': 'Cover'}]), ('1', [])])
def test_migration_rejects_incompatible_definition(version, sections, migration_database):
    connection, template, _ = migration_database
    content = {'sections': sections}
    connection.execute(template.insert().values(uuid=uuid4(), content=content, cover_page_version=version))
    with pytest.raises(ValueError, match='deploy the cover definition'):
        migration.upgrade()
    assert connection.execute(sa.select(template.c.content)).scalar_one() == content
