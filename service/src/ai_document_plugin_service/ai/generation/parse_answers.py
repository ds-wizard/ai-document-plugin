import json
import logging
import re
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


def _extract_first_non_data_url(raw_value: str) -> str | None:
    plain_url_match = RAW_URL_PATTERN.search(_strip_markdown_images(raw_value))
    if plain_url_match is not None:
        return plain_url_match.group(0)

    return raw_value


def _normalize_whitespace(value: str) -> str:
    return ' '.join(value.split())


def _as_non_empty_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped


def _extract_url_from_raw_mapping(raw_value: dict[str, Any]) -> str | None:
    homepage = None
    for key in ('homepage', 'url', 'urlPattern'):
        candidate = _as_non_empty_string(raw_value.get(key))
        if candidate is not None and candidate.startswith(('http://', 'https://')):
            homepage = candidate
            break

    doi = _as_non_empty_string(raw_value.get('doi'))
    if doi is not None:
        stripped_doi = doi
        if homepage is not None:
            return f'{homepage}, DOI: {stripped_doi}'
        if stripped_doi.startswith(('http://', 'https://')):
            return stripped_doi
        return f'DOI: {stripped_doi}'

    if homepage is not None:
        return homepage

    for candidate in raw_value.values():
        if not isinstance(candidate, str):
            continue
        extracted_url = _extract_first_non_data_url(candidate)
        if extracted_url is not None:
            return extracted_url

    return None


def parse_integration_reply_value(answer: dict[str, Any]) -> str:
    value = answer.get('value', {})

    if value.get('type') == 'PlainType':
        return value.get('value', '')
    if value.get('type') == 'IntegrationType':
        nested_raw_value = value.get('raw')
        nested_value = value.get('value', '')
        extracted_url = _extract_first_non_data_url(nested_value)

        raw_json = json.dumps(nested_raw_value, ensure_ascii=False)
        if extracted_url is not None:
            return f'{raw_json} {extracted_url}'
        return raw_json

    logger.warning('Unknown integration answer type: %s', value.get('type'))
    return ''


def _parse_item_select_reply(
    answer: dict[str, Any],
    km: dict[str, Any],
    replies: dict[str, Any] | None,
    question_path: str | None,
) -> str:
    selected_item_uuid = answer.get('value', '')
    if not selected_item_uuid or replies is None or question_path is None:
        return ''

    question_uuid = question_path.rsplit('.', 1)[-1]
    question = get_km_entity(km, 'questions', question_uuid)
    if question is None:
        return ''
    list_question_uuid = question.get('listQuestionUuid')
    if not list_question_uuid:
        return ''

    list_path = find_list_path(
        list_question_uuid,
        selected_item_uuid,
        ((path, payload.get('value')) for path, payload in replies.items()),
    )
    if list_path is None:
        return ''

    return _first_item_value(km, replies, f'{list_path}.{selected_item_uuid}.')


def _first_item_value(km: dict[str, Any], replies: dict[str, Any], item_path_prefix: str) -> str:
    """The first non-empty value or integration reply among the item's replies, used as the item's name."""
    for reply_path, reply_payload in replies.items():
        if not reply_path.startswith(item_path_prefix):
            continue

        reply_question_uuid = reply_path.rsplit('.', 1)[-1]
        reply_question = get_km_entity(km, 'questions', reply_question_uuid)
        if reply_question is None:
            continue

        question_type = reply_question.get('questionType')
        reply_value = reply_payload.get('value', {})

        if question_type == 'ValueQuestion':
            value = reply_value.get('value', '')
        elif question_type == 'IntegrationQuestion':
            value = parse_integration_reply_value(reply_value)
        else:
            continue

        if value:
            return value

    return ''


def _parse_multichoice_reply(answer: dict[str, Any], km: dict[str, Any]) -> str:
    labels = []
    for answer_id in answer['value']:
        entity = get_km_entity(km, 'choices', answer_id)
        if entity is None:
            continue
        labels.append(entity['label'])
    return ', '.join(labels)


def parse_answer(  # ruff: ignore[too-many-return-statements]
    answer: dict[str, Any],
    km: dict[str, Any],
    replies: dict[str, Any] | None = None,
    question_path: str | None = None,
) -> str | None:
    answer_type = answer['type']

    if answer_type == 'AnswerReply':
        entity = get_km_entity(km, 'answers', answer['value'])
        if entity is None:
            return ''
        return entity['label'] + (f' ({entity["advice"]})' if entity['advice'] is not None else '')
    if answer_type == 'MultiChoiceReply':
        return _parse_multichoice_reply(answer, km)
    if answer_type == 'IntegrationReply':
        return parse_integration_reply_value(answer)
    if answer_type == 'ItemListReply':
        return None  # this answer is answered in it's children
    if answer_type == 'StringReply':
        return answer['value']  # this answer is answered in it's children
    if answer_type == 'ItemSelectReply':
        return _parse_item_select_reply(answer, km, replies, question_path)
    if answer_type == 'FileReply':
        logger.info('Skipping unsupported answer type %s', answer_type)
        return ''

    msg = 'Unknown answer type'
    logger.error('Unknown answer type encountered while parsing reply', extra={'answer_type': answer_type})
    raise RuntimeError(msg, answer_type)
