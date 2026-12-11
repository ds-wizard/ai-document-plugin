"""Questionnaire replies as text, for the LLM input and the list of changes alike.

A reply value is what DSW sends as a reply's ``value``: ``{type, value}``, where ``type`` says what it is (see
the DSW document context schema). Replies that refer to other replies (item select, list items) are looked up in
``values``: the reply values of the questionnaire by path.
"""

import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from ai_document_plugin_service.ai.knowledgemodel.list_items import find_list_path

logger = logging.getLogger(__name__)
RAW_URL_PATTERN = re.compile(r'https?://[^\s)]+')


def get_km_entity(km: dict, collection: str, uuid: str) -> dict[str, Any] | None:
    """Resolve an entity reference, warning and skipping dangling references."""
    entity = km.get('entities', {}).get(collection, {}).get(uuid)
    if entity is None:
        logger.warning('Missing knowledge model entity %s in %s; skipping reference', uuid, collection)
    return entity


def _strip_markdown_images(raw_value: str) -> str:
    result: list[str] = []
    i = 0
    length = len(raw_value)

    while i < length:
        if raw_value.startswith('![', i):
            alt_end = raw_value.find(']', i + 2)
            if alt_end == -1 or alt_end + 1 >= length or raw_value[alt_end + 1] != '(':
                result.append(raw_value[i])
                i += 1
                continue

            depth = 1
            j = alt_end + 2
            while j < length and depth > 0:
                if raw_value[j] == '(':
                    depth += 1
                elif raw_value[j] == ')':
                    depth -= 1
                j += 1

            if depth == 0:
                i = j
                continue

        result.append(raw_value[i])
        i += 1

    return ''.join(result)


def _extract_first_non_data_url(raw_value: str) -> str:
    """The first URL outside images, or the value without its images when it has none."""
    without_images = _strip_markdown_images(raw_value)
    plain_url_match = RAW_URL_PATTERN.search(without_images)
    if plain_url_match is not None:
        return plain_url_match.group(0)
    return without_images.strip()


def _parse_integration_reply_value(answer: dict[str, Any]) -> str:
    value = answer.get('value', {})

    if value.get('type') == 'PlainType':
        return value.get('value', '')
    if value.get('type') == 'IntegrationType':
        raw_json = json.dumps(value.get('raw'), ensure_ascii=False)
        extracted_url = _extract_first_non_data_url(value.get('value', ''))
        return f'{raw_json} {extracted_url}' if extracted_url else raw_json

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
    values: Mapping[str, Any],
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
        value = values.get(path)
        if not isinstance(value, dict):
            continue
        text = describe_reply(value, km, values, path, with_advice=with_advice, seen=seen)
        if text and text.strip():
            return text.strip()
    return ''


def _describe_selected_item(
    answer: dict[str, Any],
    km: dict[str, Any],
    values: Mapping[str, Any],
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
    list_path = find_list_path(list_question_uuid, item_uuid, values.items())
    if list_path is None:
        return ''
    return item_title(km, values, list_path, item_uuid, with_advice=with_advice, seen=seen)


def describe_reply(  # ruff: ignore[too-many-return-statements]
    answer: dict[str, Any],
    km: dict[str, Any],
    values: Mapping[str, Any] | None = None,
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
    values = values or {}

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
        return _describe_selected_item(answer, km, values, path, with_advice=with_advice, seen=seen)
    if answer_type == 'FileReply':
        logger.debug('Skipping unsupported answer type %s', answer_type)
        return ''

    msg = 'Unknown answer type'
    logger.error('Unknown answer type encountered while parsing reply', extra={'answer_type': answer_type})
    raise RuntimeError(msg, answer_type)


def parse_answer(
    answer: dict[str, Any],
    km: dict[str, Any],
    replies: dict[str, Any] | None = None,
    question_path: str | None = None,
) -> str | None:
    """A reply value as text for the LLM. ``replies`` are the questionnaire's replies as DSW sends them."""
    values = {path: reply.get('value') for path, reply in (replies or {}).items()}
    return describe_reply(answer, km, values, question_path)
