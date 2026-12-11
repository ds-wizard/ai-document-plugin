from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from dsw_fixtures import group_permission, km_model, project_version, questionnaire_detail, uid, user_permission

from ai_document_plugin_service.cover_page.cover_page_definition import CoverPageDefinition
from ai_document_plugin_service.cover_page.cover_page_resolvers import (
    COVER_DATA_RESOLVERS,
    CoverDataSources,
    resolve_cover_data,
    validate_cover_data_resolvers,
)

SERVICE_DIR = Path(__file__).resolve().parents[2]


KM = {'entities': {'phases': {'phase-1': {'title': 'Before Submitting the Proposal'}}}}


def make_sources(permissions: list[dict[str, Any]] | None = None) -> CoverDataSources:
    detail = questionnaire_detail(
        KM,
        name='Potato project',
        phaseUuid=uid('phase-1'),
        knowledgeModelPackage={
            'uuid': uid('package'),
            'id': 'dsw:root:1.2.0',
            'name': 'DSW Knowledge Model',
            'version': '1.2.0',
            'description': '',
        },
        permissions=permissions or [],
    )
    return CoverDataSources(
        questionnaire_detail=detail,
        knowledge_model=detail.knowledge_model,
        project_versions=[
            project_version('Version 2', '2018-02-21T00:00:00Z'),
            project_version('Version 1', '2018-01-21T00:00:00Z'),
        ],
        generated_on=date(2026, 9, 1),
    )


@pytest.fixture
def sources() -> CoverDataSources:
    return make_sources()


def test_registry_resolves_current_cover_data(sources: CoverDataSources) -> None:
    assert resolve_cover_data('questionnaire.project_name', sources) == 'Potato project'
    assert resolve_cover_data('questionnaire.knowledge_model', sources) == 'DSW Knowledge Model, 1.2.0 (dsw:root:1.2.0)'
    assert resolve_cover_data('questionnaire.project_phase', sources) == 'Before Submitting the Proposal'
    assert resolve_cover_data('static.empty', sources) == ''
    assert resolve_cover_data('system.generated_on', sources) == '01.09.2026'
    versions = resolve_cover_data('project.versions', sources)
    assert isinstance(versions, list)
    assert [(version['name'], version['updatedAt']) for version in versions] == [
        ('Version 2', '2018-02-21T00:00:00Z'),
        ('Version 1', '2018-01-21T00:00:00Z'),
    ]


def test_knowledge_model_without_a_package_id_is_its_name_and_version() -> None:
    package = {'uuid': uid('package'), 'name': 'DSW Knowledge Model', 'version': '1.2.0'}
    detail = questionnaire_detail(KM, knowledgeModelPackage=package)
    sources = CoverDataSources(
        questionnaire_detail=detail,
        knowledge_model=detail.knowledge_model,
        project_versions=[],
        generated_on=date(2026, 9, 1),
    )

    assert resolve_cover_data('questionnaire.knowledge_model', sources) == 'DSW Knowledge Model, 1.2.0'


def test_questionnaire_resolvers_return_empty_values_for_missing_data() -> None:
    sources = CoverDataSources(
        questionnaire_detail=None,
        knowledge_model=km_model({}),
        project_versions=[],
        generated_on=date(2026, 9, 1),
    )

    assert resolve_cover_data('questionnaire.project_name', sources) == ''
    assert resolve_cover_data('questionnaire.knowledge_model', sources) == ''
    assert resolve_cover_data('questionnaire.project_phase', sources) == ''
    assert resolve_cover_data('questionnaire.created_by', sources) == ''
    assert resolve_cover_data('project.versions', sources) == []


def test_created_by_includes_only_members_with_edit_permission() -> None:
    sources = make_sources(
        [
            user_permission('Hana', 'Litavská', ['VIEW', 'EDIT', 'ADMIN']),
            user_permission('View', 'Only', ['VIEW', 'COMMENT']),
            user_permission('Jan', 'Novák', ['EDIT']),
            user_permission('Admin', 'Only', ['ADMIN']),
            group_permission('Editors', ['EDIT']),
        ]
    )

    assert resolve_cover_data('questionnaire.created_by', sources) == 'Hana Litavská, Jan Novák'


@pytest.mark.parametrize(
    'permissions',
    [
        [],
        [user_permission('View', 'Only', ['VIEW'])],
        [group_permission('Editors', ['EDIT'])],
        [user_permission(' ', '', ['EDIT'])],
    ],
)
def test_created_by_returns_empty_without_editors(permissions: list[dict[str, Any]]) -> None:
    assert resolve_cover_data('questionnaire.created_by', make_sources(permissions)) == ''


def test_unknown_resolver_is_rejected(sources: CoverDataSources) -> None:
    with pytest.raises(ValueError, match=r"Unknown cover data resolver: 'unknown\.value'"):
        resolve_cover_data('unknown.value', sources)


def test_default_cover_definition_only_uses_registered_resolvers() -> None:
    raw_definition = yaml.safe_load((SERVICE_DIR / 'cover-page.yaml').read_text(encoding='utf-8'))

    validate_cover_data_resolvers(CoverPageDefinition.model_validate(raw_definition))

    configured_resolvers = {
        *(field['resolver'] for field in raw_definition['metadata']['fields']),
        raw_definition['history']['resolver'],
    }
    assert configured_resolvers <= COVER_DATA_RESOLVERS.keys()
