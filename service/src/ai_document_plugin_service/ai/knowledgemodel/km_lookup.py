"""Looking up knowledge model entities by the UUIDs found in reply paths."""

import logging
from collections.abc import Mapping
from uuid import UUID

from ai_document_plugin_service.dsw.models import KnowledgeModel, Question

logger = logging.getLogger(__name__)


def parse_uuid(text: str) -> UUID | None:
    """The UUID a path segment names, or None for anything else, e.g. the ``*`` of a list item template."""
    try:
        return UUID(text)
    except ValueError:
        return None


def get_km_entity[T](entities: Mapping[UUID, T], collection: str, uuid: UUID | str) -> T | None:
    """Resolve an entity reference, warning and skipping dangling references."""
    key = uuid if isinstance(uuid, UUID) else parse_uuid(uuid)
    entity = entities.get(key) if key is not None else None
    if entity is None:
        logger.warning('Missing knowledge model entity %s in %s; skipping reference', uuid, collection)
    return entity


def question_at(km: KnowledgeModel, path: str) -> Question | None:
    """The question a reply path ends in, or None when the knowledge model has no such question."""
    uuid = parse_uuid(path.rsplit('.', 1)[-1])
    return km.entities.questions.get(uuid) if uuid is not None else None
