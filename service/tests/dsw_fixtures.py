"""Typed DSW payloads for tests, written as sparse dicts with short names instead of UUIDs.

A name such as ``'c1'`` becomes the UUID holding its bytes (``uid``), so sorting paths of names and of UUIDs gives
the same order and a UUID can be turned back into its name (``name``). A string that already is a UUID is kept.
Fields the models require but a test does not care about get empty defaults.
"""

from typing import Any
from uuid import UUID

from pydantic import TypeAdapter

from ai_document_plugin_service.dsw.models import (
    KnowledgeModel,
    ProjectDetailQuestionnaireDTO,
    ProjectPermDTO,
    ProjectVersionList,
    Reply,
    ReplyValue,
)
from ai_document_plugin_service.dsw.paths import QuestionPath, ReplyPath

UUID_BYTES = 16
CREATED_AT = '2026-11-20T10:00:00Z'

_REPLY_VALUE = TypeAdapter[ReplyValue](ReplyValue)

_ENTITY_DEFAULTS: dict[str, dict[str, Any]] = {
    'chapters': {'annotations': [], 'questionUuids': [], 'title': ''},
    'questions': {'annotations': [], 'tagUuids': [], 'expertUuids': [], 'referenceUuids': [], 'title': ''},
    'answers': {'annotations': [], 'followUpUuids': [], 'metricMeasures': [], 'label': ''},
    'choices': {'annotations': [], 'label': ''},
    'phases': {'annotations': [], 'title': ''},
}
_QUESTION_DEFAULTS: dict[str, dict[str, Any]] = {
    'OptionsQuestion': {'answerUuids': []},
    'ListQuestion': {'itemTemplateQuestionUuids': []},
    'MultiChoiceQuestion': {'choiceUuids': []},
    'IntegrationQuestion': {'integrationUuid': 'integration', 'variables': {}},
    'ValueQuestion': {'valueType': 'StringQuestionValueType', 'validations': []},
}
_ENTITY_COLLECTIONS = (
    'answers',
    'chapters',
    'choices',
    'experts',
    'integrations',
    'metrics',
    'phases',
    'questions',
    'references',
    'resourceCollections',
    'resourcePages',
    'tags',
)
_ID_FIELDS = {'listQuestionUuid', 'integrationUuid'}
_ID_LIST_FIELDS = {'questionUuids', 'followUpUuids', 'itemTemplateQuestionUuids', 'answerUuids', 'choiceUuids'}
# Reply types whose value is one UUID or a list of them.
_ID_REPLIES = {'AnswerReply', 'ItemSelectReply', 'FileReply'}
_ID_LIST_REPLIES = {'MultiChoiceReply', 'ItemListReply'}


def uid(name: str) -> str:
    """The UUID standing for a name, as text.

    Raises:
        ValueError: If the name does not fit into a UUID.
    """
    try:
        return str(UUID(name))
    except ValueError:
        encoded = name.encode()
        if len(encoded) > UUID_BYTES:
            msg = f'Test name too long for a UUID: {name}'
            raise ValueError(msg) from None
        return str(UUID(bytes=encoded.ljust(UUID_BYTES, b'\0')))


def name(uuid: UUID | str) -> str:
    """The name a UUID stands for, or the UUID itself when it stands for none."""
    raw = UUID(str(uuid)).bytes.rstrip(b'\0')
    try:
        text = raw.decode()
    except UnicodeDecodeError:
        return str(uuid)
    return text if text and text.isprintable() and uid(text) == str(uuid) else str(uuid)


def p(path: str) -> ReplyPath:
    """A reply path written with names."""
    return ReplyPath(tuple(UUID(uid(segment)) for segment in path.split('.'))) if path else ReplyPath()


def qp(path: str) -> QuestionPath:
    """A question path written with names; ``*`` stays."""
    return QuestionPath.parse('.'.join(segment if segment == '*' else uid(segment) for segment in path.split('.')))


def names(path: ReplyPath | QuestionPath | str) -> str:
    """A path as a path of names."""
    text = str(path)
    return '.'.join(segment if segment in {'*', ''} else name(segment) for segment in text.split('.'))


def km_json(sparse: dict[str, Any]) -> dict[str, Any]:
    """A knowledge model as DSW sends it, from a sparse one."""
    entities = sparse.get('entities', {})
    return {
        'uuid': uid('km'),
        'annotations': [],
        'integrationUuids': [],
        'metricUuids': [],
        'phaseUuids': [],
        'resourceCollectionUuids': [],
        'tagUuids': [],
        **{key: value for key, value in sparse.items() if key not in {'entities', 'chapterUuids'}},
        'chapterUuids': [uid(chapter) for chapter in sparse.get('chapterUuids', [])],
        'entities': {
            collection: {
                uid(key): _entity(collection, key, entity) for key, entity in entities.get(collection, {}).items()
            }
            for collection in _ENTITY_COLLECTIONS
        },
    }


def km_model(sparse: dict[str, Any]) -> KnowledgeModel:
    return KnowledgeModel.model_validate(km_json(sparse))


def _entity(collection: str, key: str, entity: dict[str, Any]) -> dict[str, Any]:
    defaults = dict(_ENTITY_DEFAULTS.get(collection, {}))
    if collection == 'questions':
        defaults.update(_QUESTION_DEFAULTS.get(entity.get('questionType', ''), {}))
    result = {**defaults, **entity, 'uuid': uid(key)}
    for field, value in result.items():
        if field in _ID_FIELDS and isinstance(value, str):
            result[field] = uid(value)
        elif field in _ID_LIST_FIELDS:
            result[field] = [uid(item) for item in value]
    return result


def value_json(value: dict[str, Any]) -> dict[str, Any]:
    """A reply value as DSW sends it, from one written with names."""
    reply_type, raw = value.get('type'), value.get('value')
    if reply_type in _ID_REPLIES and isinstance(raw, str):
        return {**value, 'value': uid(raw)}
    if reply_type in _ID_LIST_REPLIES and isinstance(raw, list):
        return {**value, 'value': [uid(item) for item in raw]}
    return value


def reply_value(reply_type: str, value: object) -> ReplyValue:
    return _REPLY_VALUE.validate_python(value_json({'type': reply_type, 'value': value}))


def replies_json(sparse: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Replies as DSW sends them, keyed by paths of UUIDs, from replies keyed by paths of names."""
    return {
        str(p(path)): {'createdAt': CREATED_AT, **reply, 'value': value_json(reply['value'])}
        for path, reply in sparse.items()
    }


def replies_model(sparse: dict[str, dict[str, Any]]) -> dict[ReplyPath, Reply]:
    return {ReplyPath.parse(path): Reply.model_validate(reply) for path, reply in replies_json(sparse).items()}


def reply(reply_type: str, value: object) -> dict[str, Any]:
    """One reply, to be keyed by a path of names in ``replies_model``."""
    return {'value': {'type': reply_type, 'value': value}, 'createdAt': CREATED_AT, 'createdBy': None}


def questionnaire_detail(
    km: dict[str, Any] | None = None,
    replies: dict[str, dict[str, Any]] | None = None,
    **fields: Any,
) -> ProjectDetailQuestionnaireDTO:
    """A questionnaire detail from a sparse knowledge model, replies keyed by paths of names and other fields."""
    package = {
        'uuid': uid('package'),
        'id': 'org:km:1.0.0',
        'name': 'Knowledge Model',
        'version': '1.0.0',
        'description': '',
    }
    return ProjectDetailQuestionnaireDTO.model_validate(
        {
            'uuid': uid('project'),
            'name': 'Project',
            'visibility': 'PrivateProjectVisibility',
            'sharing': 'RestrictedProjectSharing',
            'knowledgeModelPackage': package,
            'selectedQuestionTagUuids': [],
            'isTemplate': False,
            'labels': {},
            'permissions': [],
            'files': [],
            'unresolvedCommentCounts': {},
            'resolvedCommentCounts': {},
            'fileCount': 0,
            **fields,
            'knowledgeModel': km_json(km or {}),
            'replies': replies_json(replies or {}),
        }
    )


def project_version(version_name: str, updated_at: str, description: str | None = None) -> ProjectVersionList:
    return ProjectVersionList.model_validate(
        {
            'uuid': uid(version_name[-UUID_BYTES:]),
            'name': version_name,
            'description': description,
            'eventUuid': uid('event'),
            'createdAt': updated_at,
            'updatedAt': updated_at,
        }
    )


def user_permission(first_name: str, last_name: str, perms: list[str]) -> dict[str, Any]:
    member = {
        'type': 'UserMember',
        'uuid': uid(first_name[:UUID_BYTES]),
        'firstName': first_name,
        'lastName': last_name,
        'gravatarHash': '',
    }
    return ProjectPermDTO.model_validate(
        {
            'projectUuid': uid('project'),
            'member': member,
            'perms': perms,
        }
    ).model_dump(mode='json')


def group_permission(group_name: str, perms: list[str]) -> dict[str, Any]:
    member = {'type': 'UserGroupMember', 'uuid': uid(group_name[:UUID_BYTES]), 'name': group_name, 'private': False}
    return {'projectUuid': uid('project'), 'member': member, 'perms': perms}
