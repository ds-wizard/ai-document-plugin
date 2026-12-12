/** The wizard's page of a project, opened at the question with the given path. */
export function questionUrl(
    projectUuid: string,
    questionPath: string,
    dswUrl: string = window.location.origin,
): string {
    const url = new URL(`/wizard/projects/${encodeURIComponent(projectUuid)}`, dswUrl)
    url.searchParams.set('questionPath', questionPath)
    return url.href
}
