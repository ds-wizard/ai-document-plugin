"""What changed between the replies stored with a generation and the replies of the questionnaire now."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import NamedTuple
from uuid import UUID

from ai_document_plugin_service.ai.knowledgemodel.km_lookup import question_at
from ai_document_plugin_service.ai.knowledgemodel.questionnaire_snapshot import (
    StoredReply,
    build_snapshot,
    entity_label,
)
from ai_document_plugin_service.ai.knowledgemodel.reachable_replies import child_questions
from ai_document_plugin_service.ai.knowledgemodel.reply_text import Replies, describe_reply, item_title
from ai_document_plugin_service.dsw.models import (
    AnswerReply,
    ItemListReply,
    ItemSelectReply,
    KnowledgeModel,
    ListQuestion,
    MultiChoiceReply,
    ProjectDetailQuestionnaireDTO,
)
from ai_document_plugin_service.dsw.paths import ReplyPath

MAX_ITEM_TITLE_LENGTH = 80
REMOVED_OPTION = '(removed option)'
UNTITLED_ITEM = 'Untitled item'
NO_LONGER_IN_QUESTIONNAIRE = 'No longer in the questionnaire'


class ChangeKind(StrEnum):
    ADDED = 'added'
    CHANGED = 'changed'
    REMOVED = 'removed'


@dataclass(frozen=True)
class ReplyChange:
    path: ReplyPath
    kind: ChangeKind
    old: StoredReply | None
    new: StoredReply | None


class NodeKind(StrEnum):
    CHAPTER = 'chapter'
    QUESTION = 'question'
    ITEM = 'item'


@dataclass(frozen=True)
class ValueChange:
    """A changed reply in words, as shown to the user."""

    kind: ChangeKind
    old_value: str | None
    new_value: str | None


@dataclass(frozen=True)
class ChangeNode:
    """A chapter, question or list item of the questionnaire with changes in it, in the questionnaire's order."""

    # The root path for the group of what the questionnaire no longer has.
    path: ReplyPath
    kind: NodeKind
    title: str | None
    # The change of this node's own reply, e.g. the items of a list when some of them changed too.
    change: ValueChange | None = None
    # For an options question that did not change itself but has changed follow-up questions: the selected answer.
    # When the answer did change, the follow-ups of the old answer are all removed and those of the new one added,
    # so the change says which answer each belongs to.
    answer: str | None = None
    children: tuple['ChangeNode', ...] = ()
    # Whether the questionnaire has this node now. Not, e.g., for the follow-ups of an answer since changed, the
    # questions of a deleted item, or what the knowledge model no longer has.
    reachable: bool = False


def diff_replies(old: Iterable[StoredReply], new: Iterable[StoredReply]) -> list[ReplyChange]:
    """The replies added, changed and removed between two snapshots, ordered by path."""
    old_by_path = {reply.path: reply for reply in old}
    new_by_path = {reply.path: reply for reply in new}

    changes: list[ReplyChange] = []
    for path in sorted(old_by_path.keys() | new_by_path.keys()):
        before = old_by_path.get(path)
        after = new_by_path.get(path)
        if before is None:
            changes.append(ReplyChange(path, ChangeKind.ADDED, None, after))
        elif after is None:
            changes.append(ReplyChange(path, ChangeKind.REMOVED, before, None))
        elif not before.same_value_as(after):
            changes.append(ReplyChange(path, ChangeKind.CHANGED, before, after))
    return changes


def change_tree(stored: Iterable[StoredReply], current_detail: ProjectDetailQuestionnaireDTO) -> list[ChangeNode]:
    """The changes between ``stored`` and the questionnaire detail as DSW returns it now, as a tree.

    What changed is what ``diff_replies`` says. Where each change goes comes from walking the current knowledge
    model, following the stored and the current replies together, so the tree has the questionnaire's order: the
    follow-up questions of both the old and the new answer sit under their question, and the questions of both
    deleted and added items under the list. A change the walk does not reach, e.g. the reply to a question the
    knowledge model no longer has, goes into a last group of its own.

    Labels and titles come from the current knowledge model; answers and choices it no longer knows fall back to
    the label stored with the reply.
    """
    km = current_detail.knowledge_model
    old = {reply.path: reply for reply in stored}
    current = build_snapshot(km, current_detail.replies)
    new = {reply.path: reply for reply in current}
    walk = _Walk(
        km,
        old,
        new,
        {change.path: change for change in diff_replies(old.values(), current)},
        _as_replies(old),
        _as_replies(new),
    )

    tree = [node for chapter_uuid in km.chapter_uuids if (node := walk.chapter(chapter_uuid)) is not None]
    placed = {node.path for node in _all_nodes(tree) if node.change is not None}
    unplaced = tuple(
        ChangeNode(path, NodeKind.QUESTION, _question_title(km, path), change=walk.value_change(change))
        for path, change in walk.changes.items()
        if path not in placed
    )
    if unplaced:
        tree.append(ChangeNode(ReplyPath(), NodeKind.CHAPTER, NO_LONGER_IN_QUESTIONNAIRE, children=unplaced))
    return tree


class _QuestionAt(NamedTuple):
    """A question at one place in the questionnaire."""

    path: ReplyPath
    # Whether the questionnaire has the question there now, see ChangeNode.reachable.
    reachable: bool


@dataclass(frozen=True)
class _Walk:
    km: KnowledgeModel
    old: Mapping[ReplyPath, StoredReply]
    new: Mapping[ReplyPath, StoredReply]
    changes: Mapping[ReplyPath, ReplyChange]
    old_replies: Replies
    new_replies: Replies

    def chapter(self, chapter_uuid: UUID) -> ChangeNode | None:
        chapter = self.km.entities.chapters.get(chapter_uuid)
        if chapter is None:
            return None
        children = self._question_nodes(
            _QuestionAt(ReplyPath.of(chapter_uuid, uuid), reachable=True) for uuid in chapter.question_uuids
        )
        if not children:
            return None
        return ChangeNode(
            ReplyPath.of(chapter_uuid), NodeKind.CHAPTER, chapter.title, children=children, reachable=True
        )

    def _question_nodes(self, questions: Iterable[_QuestionAt]) -> tuple[ChangeNode, ...]:
        nodes = map(self._question, questions)
        return tuple(node for node in nodes if node is not None)

    def _question(self, at: _QuestionAt) -> ChangeNode | None:
        """The question with the changes under it, or None when nothing in it changed."""
        path = at.path
        entities = self.km.entities
        question = entities.questions.get(path.last)
        if question is None:
            return None

        # What is under the question with the old reply and with the new one, e.g. the follow-ups of both answers.
        # Only what the current reply leads to is in the questionnaire now.
        old, new = self.old.get(path), self.new.get(path)
        below_new = child_questions(entities, question, path, new.value if new else None)
        below = child_questions(entities, question, path, old.value if old else None) + below_new
        current_paths = set(below_new)
        children = self._question_nodes(
            _QuestionAt(child_path, reachable=at.reachable and child_path in current_paths)
            for child_path in dict.fromkeys(below)
        )
        if isinstance(question, ListQuestion):
            children = self._items(path, children, reachable=at.reachable)

        change = self.changes.get(path)
        if change is None and not children:
            return None
        return ChangeNode(
            path,
            NodeKind.QUESTION,
            question.title,
            change=self.value_change(change) if change else None,
            answer=None if change else self._answer(new),
            children=children,
            reachable=at.reachable,
        )

    def _items(
        self, list_path: ReplyPath, questions: tuple[ChangeNode, ...], *, reachable: bool
    ) -> tuple[ChangeNode, ...]:
        """The changed questions of a list grouped by the item they belong to."""
        by_item: dict[UUID, list[ChangeNode]] = {}
        for node in questions:
            # The segment after the list's own path is the item.
            by_item.setdefault(node.path.segments[len(list_path)], []).append(node)
        current_items = _item_uuids(self.new[list_path]) if list_path in self.new else set()
        return tuple(
            ChangeNode(
                list_path.child(item_uuid),
                NodeKind.ITEM,
                _item_title(
                    self.km,
                    self.new_replies if item_uuid in current_items else self.old_replies,
                    list_path,
                    item_uuid,
                ),
                children=tuple(nodes),
                reachable=reachable and item_uuid in current_items,
            )
            for item_uuid, nodes in by_item.items()
        )

    def _answer(self, reply: StoredReply | None) -> str | None:
        """The label of the answer an options reply selects."""
        if reply is None or not isinstance(reply.value, AnswerReply):
            return None
        return _answer_label(reply.value, reply.display_text, self.km)

    def value_change(self, change: ReplyChange) -> ValueChange:
        return ValueChange(
            kind=change.kind,
            old_value=_describe_value(change.old, self.km, self.old_replies) if change.old is not None else None,
            new_value=_describe_value(change.new, self.km, self.new_replies) if change.new is not None else None,
        )


def _all_nodes(nodes: Iterable[ChangeNode]) -> Iterator[ChangeNode]:
    for node in nodes:
        yield node
        yield from _all_nodes(node.children)


def _question_title(km: KnowledgeModel, path: ReplyPath) -> str | None:
    question = question_at(km, path)
    return question.title if question is not None else None


def _as_replies(replies: Mapping[ReplyPath, StoredReply]) -> Replies:
    """The values of stored replies by path, as ``reply_text`` reads them."""
    return {path: reply.value for path, reply in replies.items()}


def _short_title(text: str) -> str:
    title = text.strip().splitlines()[0] if text.strip() else ''
    if len(title) > MAX_ITEM_TITLE_LENGTH:
        return title[: MAX_ITEM_TITLE_LENGTH - 1] + '…'
    return title


def _item_title(km: KnowledgeModel, replies: Replies, list_path: ReplyPath, item_uuid: UUID) -> str:
    """An item has no title of its own: it is its reply to the first question of the list's item template."""
    return _short_title(item_title(km, replies, list_path, item_uuid, with_advice=False)) or UNTITLED_ITEM


def _answer_label(value: AnswerReply, display_text: str | None, km: KnowledgeModel) -> str:
    return entity_label(km.entities.answers, value.value) or display_text or REMOVED_OPTION


def _item_uuids(reply: StoredReply) -> set[UUID]:
    """The items of an item-list reply."""
    return set(reply.value.value) if isinstance(reply.value, ItemListReply) else set()


def _describe_value(reply: StoredReply, km: KnowledgeModel, replies: Replies) -> str:
    value = reply.value
    if isinstance(value, AnswerReply):
        return _answer_label(value, reply.display_text, km)
    if isinstance(value, MultiChoiceReply):
        return _describe_choices(value, reply.display_text, km)
    if isinstance(value, ItemListReply):
        return ', '.join(_item_title(km, replies, reply.path, item_uuid) for item_uuid in value.value)
    text = describe_reply(value, km, replies, reply.path, with_advice=False) or ''
    if isinstance(value, ItemSelectReply):
        return _short_title(text) or UNTITLED_ITEM
    return text


def _describe_choices(value: MultiChoiceReply, display_text: str | None, km: KnowledgeModel) -> str:
    labels = [entity_label(km.entities.choices, choice) for choice in value.value]
    if labels and all(labels):
        return ', '.join(label for label in labels if label)
    return display_text or REMOVED_OPTION
