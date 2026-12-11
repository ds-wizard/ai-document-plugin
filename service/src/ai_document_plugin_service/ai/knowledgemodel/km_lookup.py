"""Looking up knowledge model entities by UUID."""

import logging
from collections.abc import Mapping
from uuid import UUID

from ai_document_plugin_service.dsw.models import KnowledgeModel, Question
from ai_document_plugin_service.dsw.paths import ReplyPath

logger = logging.getLogger(__name__)


def get_km_entity[T](entities: Mapping[UUID, T], collection: str, uuid: UUID) -> T | None:
    """Resolve an entity reference, warning and skipping dangling references."""
    entity = entities.get(uuid)
    if entity is None:
        logger.warning('Missing knowledge model entity %s in %s; skipping reference', uuid, collection)
    return entity


def question_at(km: KnowledgeModel, path: ReplyPath) -> Question | None:
    """The question a reply path ends in, or None when the knowledge model has no such question."""
    return km.entities.questions.get(path.last) if path else None
