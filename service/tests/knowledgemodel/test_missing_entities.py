import logging

import pytest
from dsw_fixtures import km_model, name, p, replies_model, reply, uid
from dsw_fixtures import reply_value as dsw_reply_value

from ai_document_plugin_service.ai.knowledgemodel.parser_component import ParserComponent
from ai_document_plugin_service.ai.knowledgemodel.reply_text import parse_answer
from ai_document_plugin_service.ai.knowledgemodel.types import (
    Chapter,
    ListQuestion,
    MultiChoiceQuestion,
    OptionsQuestion,
)


@pytest.fixture
def km():
    return {
        'chapterUuids': ['missing-chapter', 'chapter'],
        'entities': {
            'chapters': {
                'missing-chapter': {'uuid': 'missing-chapter', 'title': 'First'},
                'chapter': {'uuid': 'chapter', 'title': 'Chapter', 'questionUuids': ['list', 'options', 'multi']},
            },
            'questions': {
                'list': {'title': 'List', 'questionType': 'ListQuestion', 'itemTemplateQuestionUuids': ['nested']},
                'nested': {
                    'title': 'Nested list',
                    'questionType': 'ListQuestion',
                    'itemTemplateQuestionUuids': ['missing-question', 'value'],
                },
                'missing-question': {'title': 'Missing', 'questionType': 'ValueQuestion'},
                'value': {'title': 'Value', 'questionType': 'ValueQuestion'},
                'options': {
                    'title': 'Options',
                    'questionType': 'OptionsQuestion',
                    'answerUuids': ['missing-answer', 'answer'],
                },
                'multi': {
                    'title': 'Multi',
                    'questionType': 'MultiChoiceQuestion',
                    'choiceUuids': ['missing-choice', 'choice'],
                },
            },
            'answers': {
                'missing-answer': {'label': 'Missing', 'advice': None},
                'answer': {'label': 'Answer', 'advice': None, 'followUpUuids': ['missing-question', 'value']},
            },
            'choices': {'missing-choice': {'label': 'Missing'}, 'choice': {'label': 'Choice'}},
        },
    }


@pytest.mark.parametrize(
    ('collection', 'uuid'),
    [
        ('chapters', 'missing-chapter'),
        ('questions', 'list'),
        ('questions', 'missing-question'),
        ('answers', 'missing-answer'),
        ('choices', 'missing-choice'),
    ],
)
def test_parser_skips_missing_entities_and_preserves_siblings(km, caplog, collection, uuid):
    del km['entities'][collection][uuid]
    with caplog.at_level(logging.WARNING):
        chapters = ParserComponent().run(km_model(km))['data']

    assert any(uid(uuid) in record.message and collection in record.message for record in caplog.records)
    assert all(record.levelno == logging.WARNING for record in caplog.records)
    assert [name(chapter.uuid) for chapter in chapters] == (
        ['chapter'] if collection == 'chapters' else ['missing-chapter', 'chapter']
    )
    chapter = chapters[-1]
    assert isinstance(chapter, Chapter)
    questions = {name(question.uuid): question for question in chapter.questions}
    assert isinstance(questions['options'], OptionsQuestion)
    assert isinstance(questions['multi'], MultiChoiceQuestion)
    assert list(questions) == (['options', 'multi'] if uuid == 'list' else ['list', 'options', 'multi'])
    assert [name(answer.uuid) for answer in questions['options'].answers] == (
        ['answer'] if collection == 'answers' else ['missing-answer', 'answer']
    )
    assert [name(choice.uuid) for choice in questions['multi'].choices] == (
        ['choice'] if collection == 'choices' else ['missing-choice', 'choice']
    )
    expected_children = ['value'] if uuid == 'missing-question' else ['missing-question', 'value']
    assert [name(question.uuid) for question in questions['options'].answers[-1].followup_questions] == (
        expected_children
    )
    if 'list' in questions:
        assert isinstance(questions['list'], ListQuestion)
        assert isinstance(questions['list'].questions[0], ListQuestion)
        assert [name(question.uuid) for question in questions['list'].questions[0].questions] == expected_children


@pytest.mark.parametrize(
    ('reply_type', 'collection', 'deleted_uuid', 'reply_value', 'expected'),
    [
        pytest.param('AnswerReply', 'answers', 'missing-answer', 'missing-answer', '', id='options'),
        pytest.param(
            'MultiChoiceReply', 'choices', 'missing-choice', ['missing-choice', 'choice'], 'Choice', id='multichoice'
        ),
    ],
)
def test_missing_reply_entities_are_skipped(km, caplog, reply_type, collection, deleted_uuid, reply_value, expected):
    del km['entities'][collection][deleted_uuid]
    with caplog.at_level(logging.WARNING):
        assert parse_answer(dsw_reply_value(reply_type, reply_value), km_model(km)) == expected
    assert len(caplog.records) == 1
    assert uid(deleted_uuid) in caplog.records[0].message


def test_item_select_uses_the_first_answered_template_question(km, caplog):
    km['entities']['questions']['select'] = {'questionType': 'ItemSelectQuestion', 'listQuestionUuid': 'list'}
    km['entities']['questions']['list']['itemTemplateQuestionUuids'] = ['missing-question', 'value']
    replies = replies_model(
        {
            'chapter.select': reply('ItemSelectReply', 'item'),
            'chapter.list': reply('ItemListReply', ['item']),
            'chapter.list.item.other': reply('StringReply', 'Ignore'),
            'chapter.list.item.value': reply('StringReply', 'Keep'),
        }
    )
    answer = replies[p('chapter.select')].value
    with caplog.at_level(logging.WARNING):
        assert parse_answer(answer, km_model(km), replies, p('chapter.select')) == 'Keep'
    assert not caplog.records


def test_item_select_with_missing_own_question(km, caplog):
    with caplog.at_level(logging.WARNING):
        answer = dsw_reply_value('ItemSelectReply', 'item')
        assert parse_answer(answer, km_model(km), {}, p('chapter.absent')) == ''
    assert uid('absent') in caplog.text
