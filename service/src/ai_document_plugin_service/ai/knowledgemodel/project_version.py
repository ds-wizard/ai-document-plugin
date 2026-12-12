"""Shared project-version selection for generation labels and History of Changes."""

from ai_document_plugin_service.dsw.models import ProjectVersionList


def resolve_named_version(versions: list[ProjectVersionList]) -> str | None:
    """Select the first named version from a newest-first list supplied by DSWClient."""
    for version in versions:
        if version.name and version.name.strip():
            return version.name
    return None
