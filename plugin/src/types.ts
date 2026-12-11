export type TemplateScope = 'personal' | 'tenant'

export type TemplateOption = {
    uuid: string
    title: string
    scope: TemplateScope
    hasCoverPage: boolean
}

export type LlmSettings = {
    model: string | null
    apiUrl: string | null
    maxWorkers: number | null
    apiKeySet: boolean
}

export type LlmSettingsUpdate = {
    model: string
    apiUrl: string
    /** Null keeps the API key that is already stored. */
    apiKey: string | null
    maxWorkers: number | null
}

export type PipelineErrorResponse = {
    type: string
    message: string
}

export type ApiTemplateSection = {
    title: string
    content?: string | null
    sections?: ApiTemplateSection[]
}

export type ApiTemplateContent = {
    sections: ApiTemplateSection[]
}

export type TemplateDetail = {
    uuid: string
    title: string
    content: ApiTemplateContent
    scope: TemplateScope
    hasCoverPage: boolean
}

export type CoverPagePreviewLabel = {
    id: string
    text: string
}

export type CoverPagePreviewDefinition = {
    version: string
    metadata: {
        title: CoverPagePreviewLabel
        columns: CoverPagePreviewLabel[]
        fields: Array<{
            id: string
            label: string
            preview: string
        }>
        attribution: string
    }
    history: {
        id: string
        title: CoverPagePreviewLabel
        columns: CoverPagePreviewLabel[]
        preview: string
    }
    assignedSections: Array<{
        id: string
        title: string
        preview: string
        fields: Array<{
            id: string
            label: string
        }>
    }>
}

export type PipelineStatusResponse = {
    runId: string
    status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
    questionnaireUuid: string
    knowledgeModelUuid: string
    userUuid: string
    tenantUuid: string
    templateUuid: string
    templateTitle: string
    error: PipelineErrorResponse | null
    resultFormat: string | null
    resultMarkdown: string | null
    createdAt: string
    progressMessage: string | null
    updatedAt: string
    namedVersion: string | null
    /** Newest DSW questionnaire event when the run read the answers; null for older runs. */
    sourceEventUuid: string | null
}

export type PipelineSummaryItem = {
    runId: string
    templateUuid: string
    status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
    templateTitle: string
    error: PipelineErrorResponse | null
    progressMessage: string | null
    createdAt: string
    updatedAt: string
    namedVersion: string | null
    sourceEventUuid: string | null
}

/** A reply that differs between a generation and the questionnaire now. */
export type QuestionnaireValueChange = {
    kind: 'added' | 'changed' | 'removed'
    oldValue: string | null
    newValue: string | null
}

/** A chapter, question or list item with changes in it, in the questionnaire's order. */
export type QuestionnaireChangeNode = {
    path: string
    kind: 'chapter' | 'question' | 'item'
    title: string | null
    /** The change of this node's own reply, if it changed. */
    change: QuestionnaireValueChange | null
    /** The selected answer of an options question that did not change itself but has changed follow-ups. */
    answer: string | null
    children: QuestionnaireChangeNode[]
    /** Whether the questionnaire has this node now, so it can be linked to. */
    reachable: boolean
}

export type QuestionnaireChangesResponse = {
    /** False for runs that did not store their answers, so there is nothing to compare with. */
    available: boolean
    tree: QuestionnaireChangeNode[]
}

export type ResultRenderMode = 'formatted' | 'raw'
