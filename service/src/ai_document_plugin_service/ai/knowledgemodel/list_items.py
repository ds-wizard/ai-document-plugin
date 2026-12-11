"""Finding the list an item-select reply points to."""

from collections.abc import Iterable
from uuid import UUID

from ai_document_plugin_service.dsw.models import ItemListReply, ReplyValue
from ai_document_plugin_service.dsw.paths import ReplyPath


def find_list_path(
    list_question_uuid: UUID,
    item_uuid: UUID,
    replies: Iterable[tuple[ReplyPath, ReplyValue | None]],
) -> ReplyPath | None:
    """The path of the reply to the list question that holds the item, or None when no list reply holds it.

    ``replies`` yields ``(path, value)``. The list question can be anywhere in the knowledge model, not only next
    to the item-select question, so its reply is found by the list question's UUID as the last segment of its
    path and the item among its items.
    """
    for path, value in replies:
        if path and path.last == list_question_uuid and isinstance(value, ItemListReply) and item_uuid in value.value:
            return path
    return None
