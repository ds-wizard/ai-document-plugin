"""Questionnaire replies as text, for the LLM input and the list of changes alike.

A reply value is what DSW sends as a reply's ``value`` (see ``ReplyValue``). Replies that refer to other replies
(item select, list items) are looked up in ``replies``: the questionnaire's reply values by path, see ``Replies``.
"""

import logging
from collections.abc import Iterator, Mapping
from typing import override
from uuid import UUID

from markdown_it import MarkdownIt

from ai_document_plugin_service.ai.knowledgemodel.km_lookup import get_km_entity, question_at
from ai_document_plugin_service.ai.knowledgemodel.list_items import find_list_path
from ai_document_plugin_service.dsw.models import (
    AnswerReply,
    FileReply,
    IntegrationReply,
    IntegrationType,
    ItemListReply,
    ItemSelectQuestion,
    ItemSelectReply,
    KnowledgeModel,
    ListQuestion,
    MultiChoiceReply,
    PlainType,
    Reply,
    ReplyValue,
    StringReply,
    UnknownIntegrationReplyType,
)
from ai_document_plugin_service.dsw.paths import ReplyPath

logger = logging.getLogger(__name__)

type Replies = Mapping[ReplyPath, ReplyValue]
"""The questionnaire's reply values by path."""

# DSW still sends integration replies of this older type; the generated models do not list it.
_LEGACY_INTEGRATION_TYPE = 'IntegrationLegacyType'


class _TextMarkdown(MarkdownIt):
    """A Markdown parser for taking the text out of Markdown, never for rendering it.

    markdown-it refuses some link targets, e.g. an SVG logo as a data URL, so they would stay as text. Only the text
    is taken from the parse, so every target is accepted.
    """

    @override
    def validateLink(self, url: str) -> bool:
        return True


_MARKDOWN = _TextMarkdown('commonmark')


class _ReplyValues(Mapping[ReplyPath, ReplyValue]):
    """The values of the replies DSW sends, read as ``Replies`` without copying them."""

    def __init__(self, replies: Mapping[ReplyPath, Reply]) -> None:
        self._replies = replies

    def __getitem__(self, path: ReplyPath) -> ReplyValue:
        return self._replies[path].value

    def __iter__(self) -> Iterator[ReplyPath]:
        return iter(self._replies)

    def __len__(self) -> int:
        return len(self._replies)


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


def _parse_integration_reply_value(answer: IntegrationReply) -> str:
    value = answer.value

    if isinstance(value, PlainType):
        return value.value
    if isinstance(value, IntegrationType) or (
        isinstance(value, UnknownIntegrationReplyType) and value.type == _LEGACY_INTEGRATION_TYPE
    ):
        return _plain_integration_text(value.value)

    logger.warning('Unknown integration answer type: %s', value.type)
    return ''


def _describe_answer(answer: AnswerReply, km: KnowledgeModel, *, with_advice: bool) -> str:
    entity = get_km_entity(km.entities.answers, 'answers', answer.value)
    if entity is None:
        return ''
    return entity.label + (f' ({entity.advice})' if with_advice and entity.advice is not None else '')


def _describe_choices(answer: MultiChoiceReply, km: KnowledgeModel) -> str:
    labels = []
    for choice_uuid in answer.value:
        choice = get_km_entity(km.entities.choices, 'choices', choice_uuid)
        if choice is None:
            continue
        labels.append(choice.label)
    return ', '.join(labels)


def item_title(
    km: KnowledgeModel,
    replies: Replies,
    list_path: ReplyPath,
    item_uuid: UUID,
    *,
    with_advice: bool = True,
    seen: frozenset[ReplyPath] = frozenset(),
) -> str:
    """The title of a list item: its reply to the first template question it answered, in template order.

    Each reply is described by its own type, so an item titled by an item select takes the title of the item it
    selects. ``seen`` holds the items being titled already, so items that select each other end the recursion.
    Empty when the item answered none of them.
    """
    item_path = list_path.child(item_uuid)
    if item_path in seen:
        return ''
    seen |= {item_path}

    list_question = question_at(km, list_path)
    templates = list_question.item_template_question_uuids if isinstance(list_question, ListQuestion) else []
    for template_uuid in templates:
        path = item_path.child(template_uuid)
        value = replies.get(path)
        if value is None:
            continue
        text = describe_reply(value, km, replies, path, with_advice=with_advice, seen=seen)
        if text and text.strip():
            return text.strip()
    return ''


def _describe_selected_item(
    answer: ItemSelectReply,
    km: KnowledgeModel,
    replies: Replies,
    path: ReplyPath | None,
    *,
    with_advice: bool,
    seen: frozenset[ReplyPath],
) -> str:
    """An item select refers to an item of the list its question names; it reads as that item's title."""
    if not path:
        return ''
    question = get_km_entity(km.entities.questions, 'questions', path.last)
    if not isinstance(question, ItemSelectQuestion) or question.list_question_uuid is None:
        return ''
    list_path = find_list_path(question.list_question_uuid, answer.value, replies.items())
    if list_path is None:
        return ''
    return item_title(km, replies, list_path, answer.value, with_advice=with_advice, seen=seen)


def describe_reply(  # ruff: ignore[too-many-return-statements]
    answer: ReplyValue,
    km: KnowledgeModel,
    replies: Replies | None = None,
    path: ReplyPath | None = None,
    *,
    with_advice: bool = True,
    seen: frozenset[ReplyPath] = frozenset(),
) -> str | None:
    """A reply value as text, by its type; None for a list, whose items are replies of their own.

    ``path`` is the reply's own path, needed for an item select. ``with_advice`` adds an answer's advice to its
    label.

    Raises:
        RuntimeError: If the reply type is unknown.
    """
    replies = replies or {}

    if isinstance(answer, AnswerReply):
        return _describe_answer(answer, km, with_advice=with_advice)
    if isinstance(answer, MultiChoiceReply):
        return _describe_choices(answer, km)
    if isinstance(answer, IntegrationReply):
        return _parse_integration_reply_value(answer)
    if isinstance(answer, ItemListReply):
        return None
    if isinstance(answer, StringReply):
        return answer.value
    if isinstance(answer, ItemSelectReply):
        return _describe_selected_item(answer, km, replies, path, with_advice=with_advice, seen=seen)
    if isinstance(answer, FileReply):
        logger.debug('Skipping unsupported answer type %s', answer.type)
        return ''

    msg = 'Unknown answer type'
    logger.error('Unknown answer type encountered while parsing reply', extra={'answer_type': answer.type})
    raise RuntimeError(msg, answer.type)


def parse_answer(
    answer: ReplyValue,
    km: KnowledgeModel,
    replies: Mapping[ReplyPath, Reply] | None = None,
    question_path: ReplyPath | None = None,
) -> str | None:
    """A reply value as text for the LLM."""
    return describe_reply(answer, km, _ReplyValues(replies) if replies is not None else None, question_path)
