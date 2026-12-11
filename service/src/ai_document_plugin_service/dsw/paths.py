"""Paths into a questionnaire, as sequences of UUIDs.

DSW names a reply by the path of entities that lead to it, joined by dots: a chapter, then questions, and between
them the answer that opens a follow-up question or the item of a list question, e.g. ``chapter.list.item.question``.
These types hold the segments as UUIDs, so the text form is only read where a path comes in (the DSW API, the
database, the language model) and written where one goes out.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Self
from uuid import UUID

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema

SEPARATOR = '.'


def _parse_uuid(segment: str, text: str) -> UUID:
    try:
        return UUID(segment)
    except ValueError:
        msg = f'Not a path of UUIDs: {text!r}'
        raise ValueError(msg) from None


def _text_schema[T](cls: type[T], parse: Callable[[str], T]) -> core_schema.CoreSchema:
    """Read from its text form, or taken as is; written as its text form."""
    from_text = core_schema.no_info_after_validator_function(parse, core_schema.str_schema())
    return core_schema.json_or_python_schema(
        json_schema=from_text,
        python_schema=core_schema.union_schema([core_schema.is_instance_schema(cls), from_text]),
        serialization=core_schema.to_string_ser_schema(),
    )


@dataclass(frozen=True, order=True, slots=True)
class ReplyPath:
    """Where a reply is in a questionnaire. Every segment is a UUID; the root has none."""

    segments: tuple[UUID, ...] = ()

    @classmethod
    def of(cls, *segments: UUID) -> Self:
        return cls(segments)

    @classmethod
    def parse(cls, text: str) -> Self:
        """The path DSW writes as UUIDs joined by dots. A segment that is not a UUID raises ``ValueError``."""
        if not text:
            return cls()
        return cls(tuple(_parse_uuid(segment, text) for segment in text.split(SEPARATOR)))

    def __str__(self) -> str:
        return SEPARATOR.join(map(str, self.segments))

    def __len__(self) -> int:
        return len(self.segments)

    def child(self, *segments: UUID) -> 'ReplyPath':
        return ReplyPath(self.segments + segments)

    @property
    def last(self) -> UUID:
        """The last segment: for the path of a reply, the question it answers."""
        return self.segments[-1]

    @property
    def parent(self) -> 'ReplyPath':
        return ReplyPath(self.segments[:-1])

    def is_within(self, ancestor: 'ReplyPath') -> bool:
        """Whether the path lies below ``ancestor``."""
        return len(self) > len(ancestor) and self.segments[: len(ancestor)] == ancestor.segments

    @classmethod
    def __get_pydantic_core_schema__(  # ruff: ignore[bad-dunder-method-name]
        cls, source: object, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return _text_schema(cls, cls.parse)


class Wildcard(Enum):
    """Stands for every item of a list question in a ``QuestionPath``."""

    ANY_ITEM = '*'

    def __str__(self) -> str:
        return self.value


ANY_ITEM = Wildcard.ANY_ITEM

type QuestionSegment = UUID | Wildcard


@dataclass(frozen=True, order=True, slots=True)
class QuestionPath:
    """Where a question is in the knowledge model: a reply path with ``*`` in place of each list item.

    One question path stands for the reply paths of the question in every item, e.g. ``chapter.list.*.question``
    for ``chapter.list.item1.question`` and ``chapter.list.item2.question``.
    """

    segments: tuple[QuestionSegment, ...] = ()

    @classmethod
    def of(cls, *segments: QuestionSegment) -> Self:
        return cls(segments)

    @classmethod
    def parse(cls, text: str) -> Self:
        """The path written as UUIDs and ``*`` joined by dots. A segment that is neither raises ``ValueError``."""
        if not text:
            return cls()
        return cls(
            tuple(
                ANY_ITEM if segment == ANY_ITEM.value else _parse_uuid(segment, text)
                for segment in text.split(SEPARATOR)
            )
        )

    def __str__(self) -> str:
        return SEPARATOR.join(map(str, self.segments))

    def __len__(self) -> int:
        return len(self.segments)

    def child(self, *segments: QuestionSegment) -> 'QuestionPath':
        return QuestionPath(self.segments + segments)

    @property
    def last(self) -> QuestionSegment:
        return self.segments[-1]

    @property
    def has_wildcard(self) -> bool:
        return ANY_ITEM in self.segments

    def fill(self, items: Sequence[UUID]) -> 'QuestionPath':
        """The path with its first wildcards replaced by ``items``, in order."""
        remaining = iter(items)
        return QuestionPath(
            tuple(next(remaining, ANY_ITEM) if segment is ANY_ITEM else segment for segment in self.segments)
        )

    def reply_path(self) -> ReplyPath:
        """The one reply path a path without wildcards stands for.

        Raises:
            ValueError: If the path has a wildcard.
        """
        uuids = tuple(segment for segment in self.segments if isinstance(segment, UUID))
        if len(uuids) != len(self.segments):
            msg = f'Question path {self} has a wildcard'
            raise ValueError(msg)
        return ReplyPath(uuids)

    def first_wildcard_items(self, paths: Iterable[ReplyPath]) -> list[UUID]:
        """For each of ``paths`` this path stands for, the item in place of its first wildcard."""
        first = self.segments.index(ANY_ITEM)
        return [
            path.segments[first]
            for path in paths
            if len(path) == len(self)
            and all(
                segment is ANY_ITEM or segment == actual
                for segment, actual in zip(self.segments, path.segments, strict=True)
            )
        ]

    @classmethod
    def __get_pydantic_core_schema__(  # ruff: ignore[bad-dunder-method-name]
        cls, source: object, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return _text_schema(cls, cls.parse)
