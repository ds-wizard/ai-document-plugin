import json
from pathlib import Path
from uuid import UUID

from dsw_fixtures import km_json, uid

from ai_document_plugin_service.dsw.client import NO_EVENTS_UUID, latest_event_uuid
from ai_document_plugin_service.dsw.models import (
    IntegrationReply,
    IntegrationType,
    KnowledgeModel,
    ProjectEventPage,
    ProjectVersionList,
    Reply,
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


def test_fields_the_service_does_not_read_are_ignored() -> None:
    raw = km_json({'entities': {'questions': {'q1': {'questionType': 'ValueQuestion', 'title': 'Name'}}}})
    raw['entities']['integrations'] = {uid('i1'): {'integrationType': 'FutureIntegration', 'weird': None}}
    raw['entities']['questions'][uid('q1')]['valueType'] = None

    km = KnowledgeModel.model_validate(raw)

    assert km.entities.questions[UUID(uid('q1'))] == ValueQuestion(title='Name')


def test_a_question_of_an_unknown_type_still_has_the_fields_all_questions_share() -> None:
    km = KnowledgeModel.model_validate(
        km_json({'entities': {'questions': {'q1': {'questionType': 'FutureQuestion', 'title': 'Later'}}}})
    )

    question = km.entities.questions[UUID(uid('q1'))]
    assert isinstance(question, UnknownQuestion)
    assert (question.question_type, question.title) == ('FutureQuestion', 'Later')


def test_the_latest_event_is_the_first_of_the_page_whatever_it_holds() -> None:
    page = _event_page(
        {
            'type': 'SetReplyEvent',
            'uuid': uid('e1'),
            'path': 'c1.q1',
            'value': {'type': 'IntegrationReply', 'value': {'type': 'IntegrationType', 'value': 'Zenodo'}},
            'createdBy': {'firstName': 'Ann'},
        },
        {'type': 'FutureEvent', 'uuid': uid('e2')},
    )

    assert latest_event_uuid(page) == UUID(uid('e1'))


def test_an_integration_reply_without_its_record_is_read() -> None:
    reply = Reply.model_validate(
        {'value': {'type': 'IntegrationReply', 'value': {'type': 'IntegrationType', 'value': 'Zenodo'}}}
    )

    assert reply.value == IntegrationReply(value=IntegrationType(value='Zenodo'))


def test_a_version_keeps_every_field_dsw_sent_for_the_cover_page_history() -> None:
    version = ProjectVersionList.model_validate(
        {'name': None, 'description': 'First', 'updatedAt': '2026-11-20T10:00:00Z', 'eventUuid': uid('e1')}
    )

    assert version.name is None
    assert version.model_dump(mode='json') == {
        'name': None,
        'description': 'First',
        'updatedAt': '2026-11-20T10:00:00Z',
        'eventUuid': uid('e1'),
    }


def test_a_questionnaire_without_events_has_the_no_events_uuid() -> None:
    assert latest_event_uuid(_event_page()) == NO_EVENTS_UUID
