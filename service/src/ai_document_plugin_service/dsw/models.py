"""Pydantic models of the DSW API responses this service reads.

The models are written by hand rather than generated from DSW's OpenAPI (Swagger 2.0) spec, because the spec does
not describe these types well: it declares every tagged union (``Question``, ``ReplyValue``, ``IntegrationReplyType``,
``MemberDTO``, the project events, ...) as an object with a single key per variant, e.g.
``{"OptionsQuestion'": {...}}``, and leaves out the tag field. DSW actually sends a flat object with a tag field, e.g.
``{"questionType": "OptionsQuestion", ...}``. A generator would have to correct exactly the types this service reads
most, so we decided to hand-write them.

Only the fields the service reads are declared; DSW sends more, and anything else is ignored, so a field this service
does not use can change without breaking it. A union tag these models do not list (an older or newer DSW) is read as
the union's ``Unknown...`` variant instead of failing the whole response.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Discriminator, Field, JsonValue
from pydantic import Tag as UnionTag
from pydantic.alias_generators import to_camel

from ai_document_plugin_service.dsw.paths import ReplyPath

UNKNOWN_TAG = 'Unknown'


class DswModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, serialize_by_alias=True)


class UnknownDswModel(DswModel):
    """A variant of a union whose tag these models do not list. Keeps every field it was sent."""

    model_config = ConfigDict(extra='allow')


def _discriminator(field: str, alias: str, known: frozenset[str]) -> Discriminator:
    """Choose a union variant by its tag field, and the ``Unknown`` variant for a tag not in ``known``."""

    def tag(value: object) -> str:
        raw = value.get(alias, value.get(field)) if isinstance(value, dict) else getattr(value, field, None)
        return raw if isinstance(raw, str) and raw in known else UNKNOWN_TAG

    return Discriminator(tag)


# --- Knowledge model -------------------------------------------------------------------------------------------------


class Chapter(DswModel):
    title: str
    text: str | None = None
    question_uuids: list[UUID] = Field(default_factory=list)


class Answer(DswModel):
    label: str
    advice: str | None = None
    follow_up_uuids: list[UUID] = Field(default_factory=list)


class Choice(DswModel):
    label: str


class Phase(DswModel):
    title: str


class _QuestionFields(DswModel):
    title: str
    text: str | None = None


class ValueQuestion(_QuestionFields):
    question_type: Literal['ValueQuestion'] = 'ValueQuestion'


class OptionsQuestion(_QuestionFields):
    question_type: Literal['OptionsQuestion'] = 'OptionsQuestion'
    answer_uuids: list[UUID] = Field(default_factory=list)


class MultiChoiceQuestion(_QuestionFields):
    question_type: Literal['MultiChoiceQuestion'] = 'MultiChoiceQuestion'
    choice_uuids: list[UUID] = Field(default_factory=list)


class ListQuestion(_QuestionFields):
    question_type: Literal['ListQuestion'] = 'ListQuestion'
    item_template_question_uuids: list[UUID] = Field(default_factory=list)


class IntegrationQuestion(_QuestionFields):
    question_type: Literal['IntegrationQuestion'] = 'IntegrationQuestion'


class ItemSelectQuestion(_QuestionFields):
    question_type: Literal['ItemSelectQuestion'] = 'ItemSelectQuestion'
    list_question_uuid: UUID | None = None


class FileQuestion(_QuestionFields):
    question_type: Literal['FileQuestion'] = 'FileQuestion'


class UnknownQuestion(UnknownDswModel):
    question_type: str
    title: str = ''
    text: str | None = None


type Question = Annotated[
    Annotated[ValueQuestion, UnionTag('ValueQuestion')]
    | Annotated[OptionsQuestion, UnionTag('OptionsQuestion')]
    | Annotated[MultiChoiceQuestion, UnionTag('MultiChoiceQuestion')]
    | Annotated[ListQuestion, UnionTag('ListQuestion')]
    | Annotated[IntegrationQuestion, UnionTag('IntegrationQuestion')]
    | Annotated[ItemSelectQuestion, UnionTag('ItemSelectQuestion')]
    | Annotated[FileQuestion, UnionTag('FileQuestion')]
    | Annotated[UnknownQuestion, UnionTag(UNKNOWN_TAG)],
    _discriminator(
        'question_type',
        'questionType',
        frozenset(
            {
                'ValueQuestion',
                'OptionsQuestion',
                'MultiChoiceQuestion',
                'ListQuestion',
                'IntegrationQuestion',
                'ItemSelectQuestion',
                'FileQuestion',
            }
        ),
    ),
]


class KnowledgeModelEntities(DswModel):
    answers: dict[UUID, Answer] = Field(default_factory=dict)
    chapters: dict[UUID, Chapter] = Field(default_factory=dict)
    choices: dict[UUID, Choice] = Field(default_factory=dict)
    phases: dict[UUID, Phase] = Field(default_factory=dict)
    questions: dict[UUID, Question] = Field(default_factory=dict)


class KnowledgeModel(DswModel):
    chapter_uuids: list[UUID] = Field(default_factory=list)
    entities: KnowledgeModelEntities = Field(default_factory=KnowledgeModelEntities)


# --- Replies ---------------------------------------------------------------------------------------------------------


class AnswerReply(DswModel):
    type: Literal['AnswerReply'] = 'AnswerReply'
    value: UUID


class FileReply(DswModel):
    type: Literal['FileReply'] = 'FileReply'
    value: UUID


class IntegrationType(DswModel):
    """A reply picked from an integration: the record it was picked from and its rendered text."""

    type: Literal['IntegrationType'] = 'IntegrationType'
    value: str
    raw: JsonValue = None


class PlainType(DswModel):
    """A reply typed into an integration question instead of picked from it."""

    type: Literal['PlainType'] = 'PlainType'
    value: str


class UnknownIntegrationReplyType(UnknownDswModel):
    type: str
    value: str = ''


type IntegrationReplyType = Annotated[
    Annotated[IntegrationType, UnionTag('IntegrationType')]
    | Annotated[PlainType, UnionTag('PlainType')]
    | Annotated[UnknownIntegrationReplyType, UnionTag(UNKNOWN_TAG)],
    _discriminator('type', 'type', frozenset({'IntegrationType', 'PlainType'})),
]


class IntegrationReply(DswModel):
    type: Literal['IntegrationReply'] = 'IntegrationReply'
    value: IntegrationReplyType


class ItemListReply(DswModel):
    type: Literal['ItemListReply'] = 'ItemListReply'
    value: list[UUID]


class ItemSelectReply(DswModel):
    type: Literal['ItemSelectReply'] = 'ItemSelectReply'
    value: UUID


class MultiChoiceReply(DswModel):
    type: Literal['MultiChoiceReply'] = 'MultiChoiceReply'
    value: list[UUID]


class StringReply(DswModel):
    type: Literal['StringReply'] = 'StringReply'
    value: str


class UnknownReplyValue(UnknownDswModel):
    type: str


type ReplyValue = Annotated[
    Annotated[AnswerReply, UnionTag('AnswerReply')]
    | Annotated[FileReply, UnionTag('FileReply')]
    | Annotated[IntegrationReply, UnionTag('IntegrationReply')]
    | Annotated[ItemListReply, UnionTag('ItemListReply')]
    | Annotated[ItemSelectReply, UnionTag('ItemSelectReply')]
    | Annotated[MultiChoiceReply, UnionTag('MultiChoiceReply')]
    | Annotated[StringReply, UnionTag('StringReply')]
    | Annotated[UnknownReplyValue, UnionTag(UNKNOWN_TAG)],
    _discriminator(
        'type',
        'type',
        frozenset(
            {
                'AnswerReply',
                'FileReply',
                'IntegrationReply',
                'ItemListReply',
                'ItemSelectReply',
                'MultiChoiceReply',
                'StringReply',
            }
        ),
    ),
]


class Reply(DswModel):
    value: ReplyValue


# --- GET /projects/{uuid}/questionnaire ------------------------------------------------------------------------------


class UserMemberDTO(DswModel):
    type: Literal['UserMember'] = 'UserMember'
    first_name: str = ''
    last_name: str = ''


class UnknownMemberDTO(UnknownDswModel):
    """Any other member, e.g. a user group."""

    type: str


type MemberDTO = Annotated[
    Annotated[UserMemberDTO, UnionTag('UserMember')] | Annotated[UnknownMemberDTO, UnionTag(UNKNOWN_TAG)],
    _discriminator('type', 'type', frozenset({'UserMember'})),
]


class ProjectPermDTO(DswModel):
    member: MemberDTO
    perms: list[str] = Field(default_factory=list)


class KnowledgeModelPackageSuggestion(DswModel):
    uuid: UUID
    # The package id, e.g. ``dsw:root:2.6.0``.
    id: str = ''
    name: str
    version: str


class ProjectDetailQuestionnaireDTO(DswModel):
    name: str
    language: str | None = None
    phase_uuid: UUID | None = None
    knowledge_model: KnowledgeModel
    knowledge_model_package: KnowledgeModelPackageSuggestion
    permissions: list[ProjectPermDTO] = Field(default_factory=list)
    replies: dict[ReplyPath, Reply] = Field(default_factory=dict)


# --- GET /projects/{uuid}/events -------------------------------------------------------------------------------------


class ProjectEvent(DswModel):
    """Any event of a project; only which one it is matters here."""

    uuid: UUID


class ProjectEventPageEmbedded(DswModel):
    project_events: list[ProjectEvent] = Field(default_factory=list)


class ProjectEventPage(DswModel):
    embedded: ProjectEventPageEmbedded = Field(alias='_embedded', default_factory=ProjectEventPageEmbedded)


# --- GET /projects/{uuid}/versions -----------------------------------------------------------------------------------


class ProjectVersionList(DswModel):
    """A named version of a project.

    Keeps every field DSW sent: the history columns of the cover page definition name the fields they show.
    """

    model_config = ConfigDict(extra='allow')

    name: str | None = None
    description: str | None = None
    updated_at: datetime
