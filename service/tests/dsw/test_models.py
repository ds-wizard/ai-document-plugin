import json
from pathlib import Path
from uuid import UUID

from dsw_fixtures import km_json, uid

from ai_document_plugin_service.dsw.client import NO_EVENTS_UUID, latest_event_uuid
from ai_document_plugin_service.dsw.models import (
    KnowledgeModel,
    ProjectEventPage,
    SetReplyEventList,
    UnknownIntegration,
    UnknownProjectEventList,
    UnknownQuestion,
    ValueQuestion,
)

RESOURCES = Path(__file__).resolve().parents[1] / 'resources'


def _event_page(*events: dict[str, object]) -> ProjectEventPage:
    return ProjectEventPage.model_validate(
        {
            '_embedded': {'projectEvents': list(events)},
            'page': {'size': 1, 'totalElements': len(events), 'totalPages': 1, 'number': 0},
        }
    )


def test_a_knowledge_model_of_an_older_dsw_is_read() -> None:
    km = KnowledgeModel.model_validate(json.loads((RESOURCES / 'dsw_root_km.json.json').read_text(encoding='utf-8')))

    assert km.chapter_uuids
    assert any(isinstance(question, ValueQuestion) for question in km.entities.questions.values())


def test_an_entity_of_a_kind_the_spec_does_not_list_keeps_its_fields() -> None:
    integration = {'integrationType': 'ApiLegacyIntegration', 'uuid': uid('i1'), 'name': 'ORCID', 'annotations': []}
    raw = km_json({})
    raw['entities']['integrations'] = {uid('i1'): {**integration, 'itemUrl': 'https://orcid.org/{{id}}'}}

    km = KnowledgeModel.model_validate(raw)

    read = km.entities.integrations[UUID(uid('i1'))]
    assert isinstance(read, UnknownIntegration)
    assert read.name == 'ORCID'
    assert read.model_dump(mode='json') == {**integration, 'itemUrl': 'https://orcid.org/{{id}}'}


def test_a_question_of_an_unknown_type_still_has_the_fields_all_questions_share() -> None:
    km = KnowledgeModel.model_validate(
        km_json({'entities': {'questions': {'q1': {'questionType': 'FutureQuestion', 'title': 'Later'}}}})
    )

    question = km.entities.questions[UUID(uid('q1'))]
    assert isinstance(question, UnknownQuestion)
    assert (question.question_type, question.title) == ('FutureQuestion', 'Later')


def test_the_latest_event_is_the_first_of_the_page() -> None:
    page = _event_page(
        {
            'type': 'SetReplyEvent',
            'uuid': uid('e1'),
            'path': 'c1.q1',
            'value': {'type': 'StringReply', 'value': 'text'},
            'createdAt': '2026-11-20T10:00:00Z',
        }
    )

    assert isinstance(page.embedded.project_events[0], SetReplyEventList)
    assert latest_event_uuid(page) == UUID(uid('e1'))


def test_an_event_of_an_unknown_type_still_has_its_uuid() -> None:
    page = _event_page({'type': 'FutureEvent', 'uuid': uid('e1'), 'createdAt': '2026-11-20T10:00:00Z'})

    assert isinstance(page.embedded.project_events[0], UnknownProjectEventList)
    assert latest_event_uuid(page) == UUID(uid('e1'))


def test_a_questionnaire_without_events_has_the_no_events_uuid() -> None:
    assert latest_event_uuid(_event_page()) == NO_EVENTS_UUID
