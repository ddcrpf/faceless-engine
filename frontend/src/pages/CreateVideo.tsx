// Create a video from a brief.
//
// Saving, checking, and estimating never spend anything; only Start does. The
// draft keeps its own address so a reload continues the same brief instead of
// beginning a second one, and the start operation key survives an uncertain
// outcome so a retry can never produce a second production.

import { Alert, Box, Button, CircularProgress, Stack, Step, StepButton, Stepper, Typography } from '@mui/material'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { DraftConflictDialog } from '../components/create/DraftConflictDialog'
import { IntentStep } from '../components/create/IntentStep'
import { RecipeStep } from '../components/create/RecipeStep'
import { ReferencesStep } from '../components/create/ReferencesStep'
import { ReviewStartStep } from '../components/create/ReviewStartStep'
import { operationKey } from '../components/create/creatorText'
import { useCreateDraft } from '../components/create/useCreateDraft'
import { useStartProduction } from '../components/create/useStartProduction'
import { ProjectWorkspaceShell } from '../components/project/ProjectWorkspaceShell'
import { api } from '../lib/api'
import type {
  AddReferenceBody,
  DraftOptions,
  DraftPreview,
  DraftReference,
  DraftValidation,
  Project,
  ReferenceUse,
} from '../lib/api'

const STEPS = ['The idea', 'Recipe and language', 'References', 'Review and start'] as const

export default function CreateVideo() {
  const { projectId, draftId } = useParams<{ projectId: string; draftId: string }>()
  const navigate = useNavigate()
  const [step, setStep] = useState(0)
  const [project, setProject] = useState<Project | null>(null)
  const [options, setOptions] = useState<DraftOptions | null>(null)
  const [validation, setValidation] = useState<DraftValidation | null>(null)
  const [preview, setPreview] = useState<DraftPreview | null>(null)
  const [checking, setChecking] = useState(false)
  const [estimating, setEstimating] = useState(false)
  const [references, setReferences] = useState<DraftReference[]>([])
  const [referenceBusy, setReferenceBusy] = useState(false)
  const [referenceError, setReferenceError] = useState<string | null>(null)
  const [previewOutdated, setPreviewOutdated] = useState(false)
  const readiness = useRef<HTMLElement | null>(null)
  const focusAfterCheck = useRef(false)
  const checkedRevision = useRef<number | null>(null)

  const state = useCreateDraft(projectId, draftId)
  const { draft, edits, edit, editBrief, setDraft } = state

  const start = useStartProduction(draft?.id, videoId =>
    navigate(`/p/${projectId}/content/${videoId}`),
  )

  useEffect(() => {
    if (!projectId) return
    void api.project(projectId).then(setProject).catch(() => setProject(null))
    void api.draftOptions(projectId).then(setOptions).catch(() => setOptions(null))
  }, [projectId])

  useEffect(() => {
    if (state.createdId && !draftId) {
      navigate(`/p/${projectId}/drafts/${state.createdId}`, { replace: true })
    }
  }, [state.createdId, draftId, navigate, projectId])

  // The draft revision is part of the estimate's fingerprint, so any saved
  // change makes an earlier estimate describe a video that no longer exists.
  useEffect(() => {
    if (!draft) return
    if (checkedRevision.current === null) {
      checkedRevision.current = draft.revision
      return
    }
    if (checkedRevision.current === draft.revision) return
    checkedRevision.current = draft.revision
    setValidation(null)
    setPreview(current => {
      if (current) setPreviewOutdated(true)
      return null
    })
  }, [draft])

  const check = useCallback(
    (focus: boolean) => {
      if (!draft) return
      focusAfterCheck.current = focus
      setChecking(true)
      void api
        .validateDraft(draft.id)
        .then(setValidation)
        .catch(() => setValidation(null))
        .finally(() => setChecking(false))
    },
    [draft],
  )

  // Checking costs nothing, so entering the last step just does it.
  useEffect(() => {
    if (step === 3 && draft && validation === null && !checking) check(false)
  }, [step, draft, validation, checking, check])

  useEffect(() => {
    if (!checking && focusAfterCheck.current && validation) {
      focusAfterCheck.current = false
      readiness.current?.focus()
    }
  }, [checking, validation])

  const estimate = useCallback(() => {
    if (!draft) return
    setEstimating(true)
    void api
      .previewDraft(draft.id)
      .then(next => {
        setPreview(next)
        setPreviewOutdated(false)
        check(false)
      })
      .catch(() => setPreview(null))
      .finally(() => setEstimating(false))
  }, [draft, check])

  const addReference = useCallback(
    (body: Omit<AddReferenceBody, 'expected_revision'>) => {
      if (!draft) return
      setReferenceBusy(true)
      setReferenceError(null)
      void api
        .addReference(draft.id, { ...body, expected_revision: draft.revision }, operationKey())
        .then(result => {
          setReferences(current => [...current, result.reference])
          setDraft({ ...draft, revision: result.draft_revision })
          setPreview(null)
        })
        .catch(() => setReferenceError('This reference could not be saved. Nothing was changed.'))
        .finally(() => setReferenceBusy(false))
    },
    [draft, setDraft],
  )

  const uploadReference = useCallback(
    (file: File, intendedUse: ReferenceUse) => {
      if (!draft) return
      const form = new FormData()
      form.append('file', file)
      form.append('expected_revision', String(draft.revision))
      form.append('intended_use', intendedUse)
      setReferenceBusy(true)
      setReferenceError(null)
      void api
        .uploadReference(draft.id, form, operationKey())
        .then(result => {
          setReferences(current => [...current, result.reference])
          setDraft({ ...draft, revision: result.draft_revision })
          setPreview(null)
        })
        .catch(() => setReferenceError('This file could not be saved. Nothing was changed.'))
        .finally(() => setReferenceBusy(false))
    },
    [draft, setDraft],
  )

  const removeReference = useCallback(
    (reference: DraftReference) => {
      if (!draft) return
      setReferenceBusy(true)
      void api
        .removeReference(draft.id, reference.id, draft.revision, operationKey())
        .then(result => {
          setReferences(current => current.filter(item => item.id !== reference.id))
          setDraft({ ...draft, revision: result.draft_revision })
          setPreview(null)
        })
        .catch(() => setReferenceError('This reference could not be removed.'))
        .finally(() => setReferenceBusy(false))
    },
    [draft, setDraft],
  )

  if (state.loadError) {
    return (
      <Box sx={{ p: 6 }}>
        <Alert severity="error">This brief could not be opened.</Alert>
      </Box>
    )
  }
  if (!project || !draft || !edits || !options) {
    return (
      <Box sx={{ p: 6, textAlign: 'center' }}>
        <CircularProgress aria-label="Opening this brief" />
      </Box>
    )
  }

  const conflictRevision = state.conflict?.latestRevision ?? start.conflictRevision

  return (
    <ProjectWorkspaceShell project={project} active="composer">
      <Stack spacing={4}>
        <Stack spacing={0.5}>
          <Typography variant="h2">Create a video</Typography>
          <Typography variant="body2" color="text.secondary">
            {state.saving ? 'Saving your changes' : 'Your changes are saved as you work'}
          </Typography>
        </Stack>

        {state.saveError ? <Alert severity="warning">{state.saveError}</Alert> : null}

        <Stepper nonLinear activeStep={step} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
          {STEPS.map((label, index) => (
            <Step key={label} completed={false}>
              {/* The step numeral is decorative; the name is what a screen
                  reader should hear. */}
              <StepButton aria-label={label} onClick={() => setStep(index)}>
                {label}
              </StepButton>
            </Step>
          ))}
        </Stepper>

        {step === 0 ? (
          <IntentStep
            brief={edits.brief}
            workingTitle={edits.working_title}
            onBrief={editBrief}
            onTitle={value => edit({ working_title: value })}
          />
        ) : null}
        {step === 1 ? (
          <RecipeStep
            brief={edits.brief}
            streamKey={edits.stream_key}
            options={options}
            onBrief={editBrief}
            onStream={key => edit({ stream_key: key })}
          />
        ) : null}
        {step === 2 ? (
          <ReferencesStep
            references={references}
            busy={referenceBusy}
            error={referenceError}
            onAdd={addReference}
            onUpload={uploadReference}
            onRemove={removeReference}
          />
        ) : null}
        {step === 3 ? (
          <ReviewStartStep
            ref={readiness}
            project={project}
            draft={draft}
            validation={validation}
            preview={preview}
            previewOutdated={previewOutdated}
            maximumCostCents={edits.max_authorized_cost_cents}
            checking={checking}
            estimating={estimating}
            startPhase={start.phase}
            startMessage={start.message}
            startProblems={start.problems}
            onMaximum={cents => edit({ max_authorized_cost_cents: cents })}
            onCheck={() => check(true)}
            onEstimate={estimate}
            onStart={() =>
              void start.start(draft.revision, edits.max_authorized_cost_cents ?? 0)
            }
          />
        ) : null}

        <Stack direction="row" spacing={1.5}>
          <Button disabled={step === 0} onClick={() => setStep(current => current - 1)}>
            Back
          </Button>
          <Button
            variant="outlined"
            disabled={step === STEPS.length - 1}
            onClick={() => setStep(current => current + 1)}
          >
            Next
          </Button>
        </Stack>

        <DraftConflictDialog
          latestRevision={conflictRevision ?? null}
          onReload={() => {
            start.clearConflict()
            state.reload()
          }}
          onReapply={() => {
            start.clearConflict()
            void state.reapply()
          }}
        />
      </Stack>
    </ProjectWorkspaceShell>
  )
}
