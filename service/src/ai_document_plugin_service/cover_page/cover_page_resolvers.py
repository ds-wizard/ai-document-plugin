from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from ai_document_plugin_service.cover_page.cover_page_definition import CoverPageDefinition
from ai_document_plugin_service.dsw.models import (
    KnowledgeModel,
    ProjectDetailQuestionnaireDTO,
    ProjectVersionList,
    UserMemberDTO,
)

type ResolvedCoverData = str | list[dict[str, Any]]


@dataclass(frozen=True)
class CoverDataSources:
    questionnaire_detail: ProjectDetailQuestionnaireDTO | None
    knowledge_model: KnowledgeModel
    # Already ordered newest first by DSWClient.
    project_versions: list[ProjectVersionList]
    generated_on: date


type CoverDataResolver = Callable[[CoverDataSources], ResolvedCoverData]


def _project_name(sources: CoverDataSources) -> str:
    if sources.questionnaire_detail is None:
        return ''
    return sources.questionnaire_detail.name


def _knowledge_model(sources: CoverDataSources) -> str:
    if sources.questionnaire_detail is None:
        return ''
    package = sources.questionnaire_detail.knowledge_model_package
    display_name = ', '.join(value for value in (package.name, package.version) if value)
    # The package id, e.g. ``dsw:root:1.2.0``, says exactly which knowledge model it is.
    return f'{display_name} ({package.id})' if package.id else display_name


def _project_phase(sources: CoverDataSources) -> str:
    if sources.questionnaire_detail is None or sources.questionnaire_detail.phase_uuid is None:
        return ''
    phase = sources.knowledge_model.entities.phases.get(sources.questionnaire_detail.phase_uuid)
    return phase.title if phase is not None else ''


def _empty(_sources: CoverDataSources) -> str:
    return ''


def _created_by(sources: CoverDataSources) -> str:
    if sources.questionnaire_detail is None:
        return ''
    names = []
    for permission in sources.questionnaire_detail.permissions:
        member = permission.member
        # Only users have a name; groups are left out.
        if 'EDIT' not in permission.perms or not isinstance(member, UserMemberDTO):
            continue
        name = ' '.join(value.strip() for value in (member.first_name, member.last_name) if value.strip())
        if name:
            names.append(name)
    return ', '.join(names)


def _generated_on(sources: CoverDataSources) -> str:
    return sources.generated_on.strftime('%d.%m.%Y')


def _project_versions(sources: CoverDataSources) -> list[dict[str, Any]]:
    # As DSW sends them: the history columns of the cover page definition name the JSON fields.
    return [version.model_dump(mode='json') for version in sources.project_versions]


COVER_DATA_RESOLVERS: dict[str, CoverDataResolver] = {
    'questionnaire.project_name': _project_name,
    'questionnaire.knowledge_model': _knowledge_model,
    'questionnaire.project_phase': _project_phase,
    'questionnaire.created_by': _created_by,
    'static.empty': _empty,
    'system.generated_on': _generated_on,
    'project.versions': _project_versions,
}


def resolve_cover_data(resolver_id: str, sources: CoverDataSources) -> ResolvedCoverData:
    try:
        resolver = COVER_DATA_RESOLVERS[resolver_id]
    except KeyError as error:
        msg = f"Unknown cover data resolver: '{resolver_id}'"
        raise ValueError(msg) from error
    return resolver(sources)


def validate_cover_data_resolvers(definition: CoverPageDefinition) -> None:
    configured_resolvers = {
        *(field.resolver for field in definition.metadata.fields),
        definition.history.resolver,
    }
    unknown_resolvers = configured_resolvers - COVER_DATA_RESOLVERS.keys()
    if unknown_resolvers:
        names = ', '.join(sorted(unknown_resolvers))
        msg = f'Unknown cover data resolvers: {names}'
        raise ValueError(msg)
