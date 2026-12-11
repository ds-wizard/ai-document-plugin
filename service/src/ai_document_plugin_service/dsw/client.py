import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import httpx
from pydantic import TypeAdapter

from ai_document_plugin_service.ai.common.logging_payloads import summarize_payload
from ai_document_plugin_service.dsw.models import ProjectDetailQuestionnaireDTO, ProjectEventPage, ProjectVersionList

logger = logging.getLogger(__name__)


# Stands for "event 0" of a questionnaire without any events.
NO_EVENTS_UUID = UUID(int=0)

# The questionnaire detail carries the whole knowledge model, which DSW can take several seconds to build.
DSW_REQUEST_TIMEOUT_SECONDS = 15

_PROJECT_VERSIONS = TypeAdapter(list[ProjectVersionList])


def latest_event_uuid(page: ProjectEventPage) -> UUID:
    """The newest event of a ``/projects/{uuid}/events?size=1&sort=createdAt,desc`` page.

    A questionnaire without events gives ``NO_EVENTS_UUID``.
    """
    if not page.embedded.project_events:
        return NO_EVENTS_UUID
    return page.embedded.project_events[0].uuid


class DSWClient:
    def __init__(self, token: str, api_url: str) -> None:
        self.token = token
        self.api_url = api_url.rstrip('/')

    async def get_questionnaire_detail(self, questionnaire_uuid: UUID) -> ProjectDetailQuestionnaireDTO:
        payload = await self._get(
            f'/projects/{questionnaire_uuid}/questionnaire',
            'questionnaire detail',
            {'questionnaire_uuid': str(questionnaire_uuid)},
        )
        logger.debug(
            'DSW questionnaire detail payload',
            extra={'questionnaire_uuid': str(questionnaire_uuid), 'dsw.response.body': summarize_payload(payload)},
        )
        return ProjectDetailQuestionnaireDTO.model_validate(payload)

    async def get_latest_event_uuid(self, project_uuid: UUID) -> UUID:
        # One event, newest first. DSW applies no default order, so the sort is required.
        payload = await self._get(
            f'/projects/{project_uuid}/events',
            'latest questionnaire event',
            {'project_uuid': str(project_uuid)},
            params={'size': 1, 'sort': 'createdAt,desc'},
        )
        return latest_event_uuid(ProjectEventPage.model_validate(payload))

    async def get_project_versions(self, project_uuid: UUID) -> list[ProjectVersionList]:
        """The versions of a project, newest first, as all consumers expect them."""
        payload = await self._get(
            f'/projects/{project_uuid}/versions', 'project versions', {'project_uuid': str(project_uuid)}
        )
        return sorted(_PROJECT_VERSIONS.validate_python(payload), key=lambda version: version.updated_at, reverse=True)

    async def _get(
        self,
        path: str,
        what: str,
        log_extra: Mapping[str, str],
        params: Mapping[str, str | int] | None = None,
    ) -> Any:  # ruff: ignore[any-type] - the JSON body, validated by the caller
        url = f'{self.api_url}{path}'
        extra = {'url.full': url, **log_extra}
        logger.info('Fetching %s from DSW', what, extra=extra)

        headers: dict[str, str] = {}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'

        try:
            async with httpx.AsyncClient(timeout=DSW_REQUEST_TIMEOUT_SECONDS) as client:
                response = await client.get(url, headers=headers, params=params)
            response.raise_for_status()
        except httpx.HTTPError:
            logger.exception('Failed to fetch %s from DSW', what, extra=extra)
            raise

        logger.info('Fetched %s from DSW', what, extra={**extra, 'http.response.status_code': response.status_code})
        return response.json()
