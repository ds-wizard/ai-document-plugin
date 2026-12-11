"""Questionnaire replies as text, for the LLM input and the list of changes alike.

A reply value is what DSW sends as a reply's ``value``: ``{type, value}``, where ``type`` says what it is (see
the DSW document context schema). Replies that refer to other replies (item select, list items) are looked up in
``replies``: the questionnaire's replies by path, see ``Replies``.
"""

import logging
from collections.abc import Mapping
from typing import Any, override

from markdown_it import MarkdownIt

from ai_document_plugin_service.ai.knowledgemodel.list_items import find_list_path

logger = logging.getLogger(__name__)

type Replies = Mapping[str, Mapping[str, Any]]
"""The questionnaire's replies by path, as DSW sends them: ``{path: {'value': {type, value}, ...}}``."""


class _TextMarkdown(MarkdownIt):
    """A Markdown parser for taking the text out of Markdown, never for rendering it.

    markdown-it refuses some link targets, e.g. an SVG logo as a data URL, so they would stay as text. Only the text
    is taken from the parse, so every target is accepted.
    """

    @override
    def validateLink(self, url: str) -> bool:
        return True


_MARKDOWN = _TextMarkdown('commonmark')


def get_km_entity(km: dict, collection: str, uuid: str) -> dict[str, Any] | None:
    """Resolve an entity reference, warning and skipping dangling references."""
    entity = km.get('entities', {}).get(collection, {}).get(uuid)
    if entity is None:
        logger.warning('Missing knowledge model entity %s in %s; skipping reference', uuid, collection)
    return entity


def _plain_integration_text(rendered: str) -> str:
    """The text a rendered integration reply shows, without its Markdown.

    The value is the knowledge model's answer template rendered for the selected item, as Markdown. It is parsed
    as such: links and emphasis keep their text, images (e.g. a logo as a data URL) and raw HTML are dropped.
    """
    parts: list[str] = []
    for block in _MARKDOWN.parse(rendered):
        if block.type != 'inline':
            continue
        for token in block.children or []:
            if token.type in {'text', 'code_inline'}:
                parts.append(token.content)
            elif token.type in {'softbreak', 'hardbreak'}:
                parts.append(' ')
        parts.append(' ')
    return ' '.join(''.join(parts).split())


def _parse_integration_reply_value(answer: dict[str, Any]) -> str:
    value = answer.get('value', {})

    if value.get('type') == 'PlainType':
        return value.get('value', '')
    if value.get('type') in {'IntegrationType', 'IntegrationLegacyType'}:
        return _plain_integration_text(value.get('value') or '')

    logger.warning('Unknown integration answer type: %s', value.get('type'))
    return ''


def _describe_answer(answer: dict[str, Any], km: dict[str, Any], *, with_advice: bool) -> str:
    entity = get_km_entity(km, 'answers', answer['value'])
    if entity is None:
        return ''
    advice = entity.get('advice')
    return entity['label'] + (f' ({advice})' if with_advice and advice is not None else '')


def _describe_choices(answer: dict[str, Any], km: dict[str, Any]) -> str:
    labels = []
    for choice_uuid in answer['value']:
        entity = get_km_entity(km, 'choices', choice_uuid)
        if entity is None:
            continue
        labels.append(entity['label'])
    return ', '.join(labels)


def item_title(
    km: dict[str, Any],
    replies: Replies,
    list_path: str,
    item_uuid: str,
    *,
    with_advice: bool = True,
    seen: frozenset[str] = frozenset(),
) -> str:
    """The title of a list item: its reply to the first template question it answered, in template order.

    Each reply is described by its own type, so an item titled by an item select takes the title of the item it
    selects. ``seen`` holds the items being titled already, so items that select each other end the recursion.
    Empty when the item answered none of them.
    """
    item_path = f'{list_path}.{item_uuid}'
    if item_path in seen:
        return ''
    seen |= {item_path}

    list_question = km.get('entities', {}).get('questions', {}).get(list_path.rsplit('.', 1)[-1], {})
    for template_uuid in list_question.get('itemTemplateQuestionUuids', []):
        path = f'{item_path}.{template_uuid}'
        value = (replies.get(path) or {}).get('value')
        if not isinstance(value, dict):
            continue
        text = describe_reply(value, km, replies, path, with_advice=with_advice, seen=seen)
        if text and text.strip():
            return text.strip()
    return ''


def _describe_selected_item(
    answer: dict[str, Any],
    km: dict[str, Any],
    replies: Replies,
    path: str | None,
    *,
    with_advice: bool,
    seen: frozenset[str],
) -> str:
    """An item select refers to an item of the list its question names; it reads as that item's title."""
    item_uuid = answer.get('value')
    if not item_uuid or path is None:
        return ''
    question = get_km_entity(km, 'questions', path.rsplit('.', 1)[-1])
    list_question_uuid = question.get('listQuestionUuid') if question is not None else None
    if not list_question_uuid:
        return ''
    values = ((reply_path, reply.get('value')) for reply_path, reply in replies.items())
    list_path = find_list_path(list_question_uuid, item_uuid, values)
    if list_path is None:
        return ''
    return item_title(km, replies, list_path, item_uuid, with_advice=with_advice, seen=seen)


def describe_reply(  # ruff: ignore[too-many-return-statements]
    answer: dict[str, Any],
    km: dict[str, Any],
    replies: Replies | None = None,
    path: str | None = None,
    *,
    with_advice: bool = True,
    seen: frozenset[str] = frozenset(),
) -> str | None:
    """A reply value as text, by its type; None for a list, whose items are replies of their own.

    ``path`` is the reply's own path, needed for an item select. ``with_advice`` adds an answer's advice to its
    label.

    Raises:
        RuntimeError: If the reply type is unknown.
    """
    answer_type = answer['type']
    replies = replies or {}

    if answer_type == 'AnswerReply':
        return _describe_answer(answer, km, with_advice=with_advice)
    if answer_type == 'MultiChoiceReply':
        return _describe_choices(answer, km)
    if answer_type == 'IntegrationReply':
        return _parse_integration_reply_value(answer)
    if answer_type == 'ItemListReply':
        return None
    if answer_type == 'StringReply':
        return answer['value']
    if answer_type == 'ItemSelectReply':
        return _describe_selected_item(answer, km, replies, path, with_advice=with_advice, seen=seen)
    if answer_type == 'FileReply':
        logger.debug('Skipping unsupported answer type %s', answer_type)
        return ''

    msg = 'Unknown answer type'
    logger.error('Unknown answer type encountered while parsing reply', extra={'answer_type': answer_type})
    raise RuntimeError(msg, answer_type)


def parse_answer(
    answer: dict[str, Any],
    km: dict[str, Any],
    replies: Replies | None = None,
    question_path: str | None = None,
) -> str | None:
    """A reply value as text for the LLM."""
    return describe_reply(answer, km, replies, question_path)
