import { ProjectTabComponentProps } from '@ds-wizard/plugin-sdk/elements'
import { Alert } from '@ds-wizard/plugin-sdk/ui/Alert'
import { Button } from '@ds-wizard/plugin-sdk/ui/Button'
import { Inline, Stack } from '@ds-wizard/plugin-sdk/ui/Layout'
import { useCallback, useEffect, useRef, useState } from 'react'
import { toast, Toaster } from 'sonner'

import { getAvailableLanguages, getQuestionnaireLanguage } from '@/client'
import { HistorySidebar } from '@/components/HistorySidebar'
import styles from '@/components/ProjectTab.module.css'
import { ProjectTemplatePanel } from '@/components/ProjectTemplatePanel'
import { RunDetailPanel } from '@/components/RunDetailPanel'
import { buildLanguageOptions, getLanguageOption, type LanguageOption } from '@/data/languages'
import { SettingsData } from '@/data/settings-data'
import { UserSettingsData } from '@/data/user-settings-data'
import { useGenerationHistory } from '@/hooks/useGenerationHistory'
import { useLatestQuestionnaireEvent } from '@/hooks/useLatestQuestionnaireEvent'
import { useTemplates } from '@/hooks/useTemplates'

const DEFAULT_LANGUAGE = 'en'

export default function ProjectTab({
    settings,
    userSettings: _userSettings,
    project,
}: ProjectTabComponentProps<SettingsData, UserSettingsData>) {
    const templates = useTemplates({
        reloadKey: settings.serviceUrl,
        onLoadError: toast.error,
    })
    const history = useGenerationHistory(project)
    const projectUuid = project?.uuid
    const latestEvent = useLatestQuestionnaireEvent(projectUuid)

    const [selectedUuid, setSelectedUuid] = useState('')
    const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
    const [language, setLanguage] = useState('')
    const [languageOptions, setLanguageOptions] = useState<LanguageOption[]>([])
    const [languagesLoading, setLanguagesLoading] = useState(true)
    const userSelectedLanguage = useRef(false)

    const handleLanguageChange = useCallback((nextLanguage: string) => {
        userSelectedLanguage.current = true
        setLanguage(nextLanguage)
    }, [])

    useEffect(() => {
        let cancelled = false
        setLanguagesLoading(true)
        setLanguageOptions([])

        void getAvailableLanguages()
            .then((definitions) => {
                if (cancelled) return
                const options = buildLanguageOptions(definitions)
                if (options.length === 0) {
                    throw new Error('No languages are available from the API.')
                }
                setLanguageOptions(options)
            })
            .catch((error: unknown) => {
                if (!cancelled) {
                    toast.error(
                        error instanceof Error
                            ? error.message
                            : 'Failed to load available languages.',
                    )
                }
            })
            .finally(() => {
                if (!cancelled) setLanguagesLoading(false)
            })

        return () => {
            cancelled = true
        }
    }, [settings.serviceUrl])

    useEffect(() => {
        userSelectedLanguage.current = false
        setLanguage('')

        if (languageOptions.length === 0) return

        const fallbackLanguage = getLanguageOption(languageOptions, DEFAULT_LANGUAGE)?.code ?? ''

        if (!projectUuid) {
            setLanguage(fallbackLanguage)
            return
        }

        let cancelled = false
        void getQuestionnaireLanguage(projectUuid)
            .then((questionnaireLanguage) => {
                if (!cancelled && !userSelectedLanguage.current) {
                    setLanguage(
                        getLanguageOption(languageOptions, questionnaireLanguage ?? '')?.code ??
                            fallbackLanguage,
                    )
                }
            })
            .catch(() => {
                if (!cancelled && !userSelectedLanguage.current) {
                    setLanguage(fallbackLanguage)
                }
            })

        return () => {
            cancelled = true
        }
    }, [projectUuid, languageOptions])

    if (!project) {
        return (
            <Stack>
                <Alert tone="warning">
                    The project is not loaded; the pipeline cannot be started yet.
                </Alert>
                <Toaster richColors closeButton />
            </Stack>
        )
    }

    const hasActiveRun = history.hasActiveRun(selectedUuid)

    const handleRunPipeline = async () => {
        const started = await history.startRun(selectedUuid, language)
        if (started) {
            setSelectedRunId(started.runId)
        }
    }

    function getRunUnavailableReason(): string | null {
        if (templates.isLoading || languagesLoading) {
            return 'Templates and languages are still loading.'
        }
        if (history.isLoading) {
            return 'Generation history is still loading.'
        }
        if (languageOptions.length === 0) {
            return 'No languages are available.'
        }
        if (!selectedUuid) {
            return 'Select a template first.'
        }
        if (hasActiveRun) {
            return 'A generation for this template is already in progress. Please wait until it finishes.'
        }
        if (!getLanguageOption(languageOptions, language)) {
            return 'Select a language first.'
        }
        return null
    }

    const runUnavailableReason = getRunUnavailableReason()

    return (
        // Edge to edge: the history sidebar runs along the tab's edge, the main panel pads itself.
        <div className={styles.layout}>
            <HistorySidebar
                history={history}
                selectedRunId={selectedRunId}
                onSelectNew={() => setSelectedRunId(null)}
                onSelectRun={setSelectedRunId}
                onDeleteRun={async (runId) => {
                    if (await history.deleteRun(runId)) {
                        // Preserve any other tab the user selected while deletion was pending.
                        setSelectedRunId((current) => (current === runId ? null : current))
                    }
                }}
            />

            <div className={styles.main}>
                <div className={styles.content}>
                    {selectedRunId ? (
                        <RunDetailPanel
                            runId={selectedRunId}
                            history={history}
                            latestEvent={latestEvent}
                            projectUuid={project.uuid}
                        />
                    ) : (
                        <Stack loose>
                            <ProjectTemplatePanel
                                templates={templates}
                                selectedUuid={selectedUuid}
                                onSelectedUuidChange={setSelectedUuid}
                                disabled={history.isStarting}
                                language={language}
                                languageOptions={languageOptions}
                                languagesLoading={languagesLoading}
                                onLanguageChange={handleLanguageChange}
                            />

                            <Inline>
                                <Button
                                    variant="primary"
                                    icon="fa-play"
                                    loading={history.isStarting}
                                    disabledReason={
                                        runUnavailableReason && !history.isStarting
                                            ? {
                                                  id: 'ai-doc-run-pipeline-reason',
                                                  reason: runUnavailableReason,
                                              }
                                            : undefined
                                    }
                                    onClick={() => void handleRunPipeline()}
                                >
                                    {history.isStarting ? 'Starting pipeline...' : 'Run pipeline'}
                                </Button>
                            </Inline>
                        </Stack>
                    )}
                </div>
            </div>
            <Toaster richColors closeButton />
        </div>
    )
}
