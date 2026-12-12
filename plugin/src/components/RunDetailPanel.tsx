import { Alert } from '@ds-wizard/plugin-sdk/ui/Alert'
import { AsyncBlock } from '@ds-wizard/plugin-sdk/ui/AsyncBlock'
import { Badge } from '@ds-wizard/plugin-sdk/ui/Badge'
import { Button, IconButton, SubmitButton } from '@ds-wizard/plugin-sdk/ui/Button'
import { Inline, Stack } from '@ds-wizard/plugin-sdk/ui/Layout'
import { Muted, Title } from '@ds-wizard/plugin-sdk/ui/Text'
import { useEffect, useState } from 'react'

import { PipelineResultPanel } from '@/components/PipelineResultPanel'
import { QuestionnaireChangeNote } from '@/components/QuestionnaireChangeNote'
import styles from '@/components/RunDetailPanel.module.css'
import {
    getRunTimeLabel,
    getRunTitle,
    getRunVersionLabel,
    RunRecord,
    type UseGenerationHistoryResult,
} from '@/hooks/useGenerationHistory'
import type { LatestQuestionnaireEvent } from '@/hooks/useLatestQuestionnaireEvent'
import type { PipelineStatusResponse } from '@/types.ts'

type RunDetailPanelProps = {
    projectUuid: string
    runId: string
    history: UseGenerationHistoryResult
    latestEvent: LatestQuestionnaireEvent
}

function RunNameEditor({
    name,
    onRename,
}: {
    name: string
    onRename: (name: string) => Promise<boolean>
}) {
    const [isEditing, setIsEditing] = useState(false)
    const [draft, setDraft] = useState(name)
    const [isSaving, setIsSaving] = useState(false)

    if (isEditing) {
        return (
            <form
                className={styles.titleRow}
                onSubmit={async (event) => {
                    event.preventDefault()
                    if (!draft.trim() || isSaving) return
                    setIsSaving(true)
                    try {
                        if (await onRename(draft)) setIsEditing(false)
                    } finally {
                        setIsSaving(false)
                    }
                }}
                onKeyDown={(event) => {
                    if (event.key === 'Escape' && !isSaving) {
                        event.preventDefault()
                        setIsEditing(false)
                    }
                }}
            >
                <input
                    className={`ui-input ${styles.nameInput}`}
                    aria-label="Run name"
                    value={draft}
                    disabled={isSaving}
                    onChange={(event) => setDraft(event.target.value)}
                    autoFocus
                />
                <SubmitButton
                    variant="primary"
                    size="small"
                    loading={isSaving}
                    disabled={!draft.trim() || isSaving}
                >
                    {isSaving ? 'Saving...' : 'Apply'}
                </SubmitButton>
                <Button size="small" disabled={isSaving} onClick={() => setIsEditing(false)}>
                    Cancel
                </Button>
            </form>
        )
    }

    return (
        <div className={styles.titleRow}>
            <Title className={styles.name}>{name}</Title>
            <IconButton
                icon="fa-pen"
                label="Rename run"
                quiet
                tooltip
                onClick={() => {
                    setDraft(name)
                    setIsEditing(true)
                }}
            />
        </div>
    )
}

function RunDetailPanelBody({
    run,
    applyStatus,
    projectUuid,
}: {
    run: RunRecord
    applyStatus: (status: PipelineStatusResponse) => void
    projectUuid: string
}) {
    if (run.status === 'queued' || run.status === 'running') {
        return (
            <AsyncBlock
                loading
                loadingLabel={
                    run.progressMessage ||
                    (run.status === 'queued' ? 'Waiting in the queue...' : 'Generating document...')
                }
            />
        )
    }

    if (run.status === 'cancelled') {
        return <Alert tone="info">Pipeline cancelled.</Alert>
    }

    if (run.status === 'failed') {
        return <Alert tone="danger">{run.error?.message || 'Pipeline generation failed.'}</Alert>
    }

    if (!run.hasDetail) {
        return <AsyncBlock loading loadingLabel="Loading generated document..." />
    }

    return (
        <PipelineResultPanel
            projectUuid={projectUuid}
            resultMarkdown={run.resultMarkdown}
            resultRunId={run.runId}
            downloadBaseName={run.templateTitle}
            onSaved={applyStatus}
        />
    )
}

export function RunDetailPanel({ runId, history, latestEvent, projectUuid }: RunDetailPanelProps) {
    const run = history.getRun(runId)
    const { ensureDetailLoaded, applyStatus } = history

    useEffect(() => {
        if (run?.status === 'succeeded' && !run.hasDetail) {
            ensureDetailLoaded(runId)
        }
    }, [runId, run?.status, run?.hasDetail, ensureDetailLoaded])

    if (!run) {
        return <AsyncBlock loading loadingLabel="Loading generation..." />
    }

    return (
        <Stack loose>
            <Stack>
                <RunNameEditor
                    key={runId}
                    name={getRunTitle(run)}
                    onRename={(name) => history.renameRun(runId, name)}
                />
                <Inline>
                    <Badge>{getRunVersionLabel(run)}</Badge>
                    <Muted>{getRunTimeLabel(run)}</Muted>
                </Inline>
                <QuestionnaireChangeNote
                    run={run}
                    latestEvent={latestEvent}
                    projectUuid={projectUuid}
                />
            </Stack>
            <RunDetailPanelBody run={run} applyStatus={applyStatus} projectUuid={projectUuid} />
        </Stack>
    )
}
