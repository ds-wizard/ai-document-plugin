import logging
from uuid import UUID

from ai_document_plugin_service.api.router_helper import api_router
from ai_document_plugin_service.api.types import (
    LanguageOptionResponse,
    QuestionnaireLanguageResponse,
)
from ai_document_plugin_service.data.languages import get_available_languages
from ai_document_plugin_service.di import (
    AuthenticatedDI,
)
from ai_document_plugin_service.dsw.client import DSWClient

logger = logging.getLogger(__name__)
languages_router = api_router()


@languages_router.get('/language/{questionnaire_uuid}')
async def get_questionnaire_language(questionnaire_uuid: UUID, auth: AuthenticatedDI) -> QuestionnaireLanguageResponse:
    questionnaire = await DSWClient(auth.token, auth.api_url).get_questionnaire_detail(questionnaire_uuid)
    return QuestionnaireLanguageResponse(language=questionnaire.language)


@languages_router.get('/languages')
def list_languages() -> list[LanguageOptionResponse]:
    return [
        LanguageOptionResponse(
            code=language.code,
            name=language.name,
            native_name=language.native_name,
        )
        for language in get_available_languages()
    ]
