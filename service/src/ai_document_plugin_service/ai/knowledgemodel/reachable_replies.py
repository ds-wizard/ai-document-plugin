"""
Filter questionnaire replies down to those that apply to the questionnaire as it stands.

DSW keeps replies that no longer apply: after an options question is switched to another answer, the replies to
the follow-up questions of the previous answer stay in the data. This walks the knowledge model from the
chapters and keeps only the replies on a path that the other replies lead to.
"""

from collections.abc import Mapping
from uuid import UUID

from ai_document_plugin_service.dsw.models import (
    AnswerReply,
    ItemListReply,
    KnowledgeModel,
    KnowledgeModelEntities,
    ListQuestion,
    OptionsQuestion,
    Question,
    Reply,
    ReplyValue,
)


def reachable_replies(km: KnowledgeModel, replies: Mapping[str, Reply]) -> dict[str, Reply]:
    """Return the replies that apply to the questionnaire, keyed by their path and otherwise untouched.

    A reply is kept when its question exists in the knowledge model and every option answer and list item on its
    path is the one currently selected. An item-select reply whose item has since been deleted is kept as it is;
    it is a reply of a reachable question.

    The replies keep the order of ``replies``: document generation takes the order of list items from it.
    """
    entities = km.entities
    reachable: set[str] = set()

    stack: list[tuple[UUID, str]] = []
    for chapter_uuid in km.chapter_uuids:
        chapter = entities.chapters.get(chapter_uuid)
        if chapter is not None:
            stack.extend((question_uuid, f'{chapter_uuid}.{question_uuid}') for question_uuid in chapter.question_uuids)

    while stack:
        question_uuid, path = stack.pop()
        question = entities.questions.get(question_uuid)
        if question is None:
            continue
        reply = replies.get(path)
        if reply is not None:
            reachable.add(path)
        stack.extend(child_questions(entities, question, path, reply.value if reply is not None else None))

    return {path: reply for path, reply in replies.items() if path in reachable}


def child_questions(
    entities: KnowledgeModelEntities,
    question: Question,
    path: str,
    value: ReplyValue | None,
) -> list[tuple[UUID, str]]:
    """The questions below a question as ``(question uuid, path)``, given the value of the reply to it.

    ``value`` is None when there is no reply.
    """
    if isinstance(question, OptionsQuestion) and isinstance(value, AnswerReply):
        answer = entities.answers.get(value.value)
        follow_ups = answer.follow_up_uuids if answer is not None else []
        return [(follow_up, f'{path}.{value.value}.{follow_up}') for follow_up in follow_ups]

    if isinstance(question, ListQuestion) and isinstance(value, ItemListReply):
        return [
            (template_question, f'{path}.{item_uuid}.{template_question}')
            for item_uuid in value.value
            for template_question in question.item_template_question_uuids
        ]

    return []
