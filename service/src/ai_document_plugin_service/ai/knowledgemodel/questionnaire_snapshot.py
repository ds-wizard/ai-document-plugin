"""The replies of a questionnaire in the form they are stored with a generation.

Only replies that apply to the questionnaire as it stands are kept (see ``reachable_replies``), each with its whole
value, so that anything in a reply that can reach the document is compared. Replies that are empty, and replies of
types that never reach a document (files), are left out, so that an empty reply and a missing one are the same
thing when two snapshots are compared.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import JsonValue, TypeAdapter

from ai_document_plugin_service.ai.knowledgemodel.reachable_replies import reachable_replies
from ai_document_plugin_service.dsw.models import (
    Answer,
    AnswerReply,
    Choice,
    FileReply,
    IntegrationReply,
    IntegrationType,
    ItemListReply,
    KnowledgeModel,
    KnowledgeModelEntities,
    MultiChoiceReply,
    PlainType,
    Reply,
    ReplyValue,
    StringReply,
    UnknownIntegrationReplyType,
    UnknownReplyValue,
)
from ai_document_plugin_service.dsw.paths import ReplyPath

_REPLY_VALUE = TypeAdapter[ReplyValue](ReplyValue)


@dataclass(frozen=True)
class StoredReply:
    """One reply."""

    path: ReplyPath
    value: ReplyValue
    # What the value was called when it was stored, for answers and choices whose label can no longer be looked
    # up later, e.g. after the knowledge model changed. Not part of the value.
    display_text: str | None = None

    @property
    def reply_type(self) -> str:
        return self.value.type

    def same_value_as(self, other: 'StoredReply') -> bool:
        return self.value == other.value

    def value_json(self) -> dict[str, Any]:
        """The value as DSW sends it (``{type, value}``), as it is stored."""
        return _REPLY_VALUE.dump_python(self.value, mode='json')

    @classmethod
    def from_json(cls, path: str, value: JsonValue, display_text: str | None) -> 'StoredReply':
        """A reply as it is stored: the path in its text form and the value as DSW sends it."""
        return cls(ReplyPath.parse(path), _REPLY_VALUE.validate_python(value), display_text)


def build_snapshot(km: KnowledgeModel, replies: Mapping[ReplyPath, Reply]) -> list[StoredReply]:
    """The reachable replies of a questionnaire, ordered by path."""
    return [
        StoredReply(path, reply.value, _display_text(reply.value, km.entities))
        for path, reply in sorted(reachable_replies(km, replies).items())
        if not isinstance(reply.value, FileReply) and not _is_empty(reply.value)
    ]


def _is_empty(value: ReplyValue) -> bool:  # ruff: ignore[too-many-return-statements]
    match value:
        case StringReply(value=text):
            return not text.strip()
        case MultiChoiceReply(value=uuids) | ItemListReply(value=uuids):
            return not uuids
        case IntegrationReply(value=PlainType(value=text)):
            return not text.strip()
        case IntegrationReply(value=IntegrationType(value=text, raw=raw)):
            # Empty when it has neither text nor a record.
            return not text.strip() and not raw
        case IntegrationReply(value=UnknownIntegrationReplyType(value=text)):
            return not text.strip()
        case UnknownReplyValue():
            raw = (value.model_extra or {}).get('value')
            return raw is None or (isinstance(raw, str) and not raw.strip()) or raw in ([], {})
        case _:
            return False


def _display_text(value: ReplyValue, entities: KnowledgeModelEntities) -> str | None:
    if isinstance(value, AnswerReply):
        return entity_label(entities.answers, value.value)
    if isinstance(value, MultiChoiceReply):
        labels = [entity_label(entities.choices, choice) for choice in value.value]
        return ', '.join(label for label in labels if label) or None
    return None


def entity_label(entities: Mapping[UUID, Answer] | Mapping[UUID, Choice], uuid: UUID) -> str | None:
    """The label of an answer or choice in the knowledge model, or None when it has none (any more)."""
    entity = entities.get(uuid)
    return entity.label if entity is not None else None
