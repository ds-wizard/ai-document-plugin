from typing import Any
from uuid import UUID

from dsw_fixtures import km_model, names, p, replies_model, reply_value
from dsw_fixtures import reply as dsw_reply

from ai_document_plugin_service.ai.knowledgemodel.questionnaire_snapshot import StoredReply, build_snapshot


def u(number: int) -> str:
    return str(UUID(int=number))


YES, NO = u(1), u(2)
CSV, JSON = u(3), u(4)
ITEM_1, ITEM_2 = u(5), u(6)

KM = km_model(
    {
        'chapterUuids': ['c1'],
        'entities': {
            'chapters': {'c1': {'title': 'Data', 'questionUuids': ['opt', 'multi', 'items', 'plain', 'integ', 'file']}},
            'questions': {
                'opt': {'questionType': 'OptionsQuestion', 'title': 'Reuse?'},
                'why': {'questionType': 'ValueQuestion', 'title': 'Why'},
                'multi': {'questionType': 'MultiChoiceQuestion', 'title': 'Formats'},
                'items': {'questionType': 'ListQuestion', 'title': 'Datasets', 'itemTemplateQuestionUuids': ['name']},
                'name': {'questionType': 'ValueQuestion', 'title': 'Name'},
                'plain': {'questionType': 'ValueQuestion', 'title': 'Notes'},
                'integ': {'questionType': 'IntegrationQuestion', 'title': 'Repository'},
                'file': {'questionType': 'FileQuestion', 'title': 'Attachment'},
            },
            'answers': {
                YES: {'label': 'Yes', 'followUpUuids': ['why']},
                NO: {'label': 'No', 'followUpUuids': []},
            },
            'choices': {CSV: {'label': 'CSV'}, JSON: {'label': 'JSON'}},
        },
    }
)


def reply(reply_type: str, value: Any) -> dict[str, Any]:
    return dsw_reply(reply_type, value)


def snapshot_of(replies: dict[str, dict[str, Any]]) -> list[StoredReply]:
    return build_snapshot(KM, replies_model(replies))


def stored(path: str, reply_type: str, value: object, display_text: str | None = None) -> StoredReply:
    return StoredReply(p(path), reply_value(reply_type, value), display_text)


def test_stores_the_value_as_dsw_sends_it_without_who_made_it_and_when() -> None:
    snapshot = snapshot_of({'c1.plain': reply('StringReply', 'Some notes')})

    assert snapshot == [stored('c1.plain', 'StringReply', 'Some notes')]
    assert snapshot[0].value_json() == {'type': 'StringReply', 'value': 'Some notes'}


def test_stores_integration_replies_with_the_raw_payload() -> None:
    value = {'type': 'IntegrationType', 'value': 'Zenodo', 'raw': {'id': 1}}

    assert snapshot_of({'c1.integ': reply('IntegrationReply', value)}) == [
        stored('c1.integ', 'IntegrationReply', value),
    ]


def test_stores_the_selected_answer_with_its_label() -> None:
    assert snapshot_of({'c1.opt': reply('AnswerReply', YES)}) == [
        stored('c1.opt', 'AnswerReply', YES, display_text='Yes'),
    ]


def test_stores_selected_choices_with_their_labels() -> None:
    assert snapshot_of({'c1.multi': reply('MultiChoiceReply', [JSON, CSV])}) == [
        stored('c1.multi', 'MultiChoiceReply', [JSON, CSV], display_text='JSON, CSV'),
    ]


def test_stores_list_items_in_order() -> None:
    snapshot = snapshot_of({'c1.items': reply('ItemListReply', [ITEM_2, ITEM_1])})

    assert snapshot == [stored('c1.items', 'ItemListReply', [ITEM_2, ITEM_1])]


def test_stores_replies_of_types_it_does_not_know() -> None:
    snapshot = snapshot_of({'c1.plain': reply('FutureReply', {'anything': 1})})

    assert snapshot == [stored('c1.plain', 'FutureReply', {'anything': 1})]
    assert snapshot[0].value_json() == {'type': 'FutureReply', 'value': {'anything': 1}}


def test_leaves_out_empty_replies() -> None:
    replies = {
        'c1.plain': reply('StringReply', '   '),
        'c1.multi': reply('MultiChoiceReply', []),
        'c1.items': reply('ItemListReply', []),
        'c1.integ': reply('IntegrationReply', {'type': 'PlainType', 'value': ''}),
    }

    assert snapshot_of(replies) == []


def test_leaves_out_file_replies() -> None:
    assert snapshot_of({'c1.file': reply('FileReply', u(9))}) == []


def test_leaves_out_unreachable_replies() -> None:
    replies = {
        'c1.opt': reply('AnswerReply', NO),
        f'c1.opt.{YES}.why': reply('StringReply', 'left over from an earlier answer'),
        f'c1.items.{ITEM_1}.name': reply('StringReply', 'item of a list without items'),
    }

    assert [names(reply.path) for reply in snapshot_of(replies)] == ['c1.opt']


def test_a_stored_value_reads_back_equal_to_the_value_it_was_stored_from() -> None:
    [snapshot] = snapshot_of({'c1.integ': reply('IntegrationReply', {'type': 'PlainType', 'value': 'Zenodo'})})

    assert StoredReply.from_json(str(snapshot.path), snapshot.value_json(), None).same_value_as(snapshot)


def test_orders_the_snapshot_by_path() -> None:
    replies = {'c1.plain': reply('StringReply', 'b'), 'c1.opt': reply('AnswerReply', NO)}

    assert [names(reply.path) for reply in snapshot_of(replies)] == ['c1.opt', 'c1.plain']
