import logging

import pytest

from ai_document_plugin_service.ai.generation.parse_answers import parse_answer
from ai_document_plugin_service.ai.knowledgemodel.parser_component import ParserComponent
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
        chapters = ParserComponent().run({'knowledgeModel': km, 'replies': {}})['data']

    assert any(uuid in record.message and collection in record.message for record in caplog.records)
    assert all(record.levelno == logging.WARNING for record in caplog.records)
    assert [chapter.uuid for chapter in chapters] == (
        ['chapter'] if collection == 'chapters' else ['missing-chapter', 'chapter']
    )
    chapter = chapters[-1]
    assert isinstance(chapter, Chapter)
    questions = {question.uuid: question for question in chapter.questions}
    assert isinstance(questions['options'], OptionsQuestion)
    assert isinstance(questions['multi'], MultiChoiceQuestion)
    assert list(questions) == (['options', 'multi'] if uuid == 'list' else ['list', 'options', 'multi'])
    assert [answer.uuid for answer in questions['options'].answers] == (
        ['answer'] if collection == 'answers' else ['missing-answer', 'answer']
    )
    assert [choice.uuid for choice in questions['multi'].choices] == (
        ['choice'] if collection == 'choices' else ['missing-choice', 'choice']
    )
    expected_children = ['value'] if uuid == 'missing-question' else ['missing-question', 'value']
    assert [question.uuid for question in questions['options'].answers[-1].followup_questions] == expected_children
    if 'list' in questions:
        assert isinstance(questions['list'], ListQuestion)
        assert isinstance(questions['list'].questions[0], ListQuestion)
        assert [question.uuid for question in questions['list'].questions[0].questions] == expected_children


@pytest.mark.parametrize('reply_type', ['AnswerReply', 'MultiChoiceReply'])
def test_missing_reply_entities_are_skipped_in_parser_and_generation(km, caplog, reply_type):
    parser = ParserComponent()
    parser.km = km
    if reply_type == 'AnswerReply':
        del km['entities']['answers']['missing-answer']
        value = 'missing-answer'
        expected = ''
        method = parser.get_option_reply
    else:
        del km['entities']['choices']['missing-choice']
        value = ['missing-choice', 'choice']
        expected = 'Choice'
        method = parser.get_multichoice_reply
    answer = {'type': reply_type, 'value': value}
    with caplog.at_level(logging.WARNING):
        parsed = method({'path': {'value': answer}}, 'path')
        generated = parse_answer(answer, km)
    assert parsed == (['Choice'] if reply_type == 'MultiChoiceReply' else '')
    assert generated == expected
    assert all('missing-' in record.message for record in caplog.records)
    assert len(caplog.records) == 2


def test_item_select_skips_missing_question_and_uses_next_value(km, caplog):
    parser = ParserComponent()
    parser.km = km
    km['entities']['questions']['select'] = {'questionType': 'ItemSelectQuestion', 'listQuestionUuid': 'list'}
    answer = {'type': 'ItemSelectReply', 'value': 'item'}
    replies = {
        'chapter.select': {'value': answer},
        'chapter.list.item.reply.absent': {'value': {'type': 'StringReply', 'value': 'Ignore'}},
        'chapter.list.item.reply.value': {'value': {'type': 'StringReply', 'value': 'Keep'}},
    }
    with caplog.at_level(logging.WARNING):
        assert parser.get_item_select_question_reply(replies, 'chapter.select') == 'Keep'
        assert parse_answer(answer, km, replies, 'chapter.select') == 'Keep'
    assert len(caplog.records) == 2
    assert all('absent' in record.message for record in caplog.records)


def test_item_select_with_missing_own_question(km, caplog):
    with caplog.at_level(logging.WARNING):
        assert parse_answer({'type': 'ItemSelectReply', 'value': 'item'}, km, {}, 'chapter.absent') == ''
    assert 'absent' in caplog.text


def test_unanswered_options_do_not_warn(km, caplog):
    parser = ParserComponent()
    parser.km = km
    with caplog.at_level(logging.WARNING):
        assert parser.get_option_reply({}, 'path') == ''
        assert parser.get_multichoice_reply({}, 'path') == []
    assert not caplog.records
