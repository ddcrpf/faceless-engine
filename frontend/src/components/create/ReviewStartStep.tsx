// The last screen before money is spent.
//
// It states the account the video will publish to, everything still standing
// between the brief and a start (grouped by the correction that clears it), the
// cost this production is expected to reach, where each inherited setting came
// from, and the maximum the creator authorizes. Nothing here offers to raise a
// limit the product cannot actually raise.

import {
  Alert,
  Box,
  Button,
  Divider,
  LinearProgress,
  Paper,
  Stack,
  TextField,
  Typography,
} from '@mui/material'
import { forwardRef } from 'react'
import type {
  BriefProblem,
  DraftPreview,
  DraftValidation,
  Project,
  ProductionDraft,
  InternalExperimentAuthorization,
} from '../../lib/api'
import { CostPreviewPanel } from './CostPreviewPanel'
import { ApprovalCard, DestinationCard, InheritedSettings } from './ReviewPanels'
import { money } from './creatorText'
import { ExperimentBudgetPanel } from './ExperimentBudgetPanel'

function grouped(problems: BriefProblem[]): [string, BriefProblem[]][] {
  const groups = new Map<string, BriefProblem[]>()
  for (const problem of problems) {
    const bucket = groups.get(problem.recovery) ?? []
    bucket.push(problem)
    groups.set(problem.recovery, bucket)
  }
  return [...groups.entries()]
}

export interface ReviewStartStepProps {
  project: Project
  draft: ProductionDraft
  validation: DraftValidation | null
  preview: DraftPreview | null
  previewOutdated: boolean
  maximumCostCents: number | null
  saving: boolean
  checking: boolean
  estimating: boolean
  startPhase: 'idle' | 'starting' | 'checking' | 'started'
  startMessage: string | null
  startProblems: BriefProblem[]
  experiment: InternalExperimentAuthorization | null
  experimentUnavailable: boolean
  onMaximum: (cents: number | null) => void
  onCheck: () => void
  onEstimate: () => void
  onStart: () => void
}

export const ReviewStartStep = forwardRef<HTMLElement, ReviewStartStepProps>(
  function ReviewStartStep(props, ref) {
    const {
      project,
      draft,
      validation,
      preview,
      previewOutdated,
      maximumCostCents,
      saving,
      checking,
      estimating,
      startPhase,
      startMessage,
      startProblems,
      experiment,
      experimentUnavailable,
      onMaximum,
      onCheck,
      onEstimate,
      onStart,
    } = props

    const currency = preview?.currency ?? 'USD'
    const problems = startProblems.length > 0 ? startProblems : (validation?.problems ?? [])
    const ready =
      validation?.startable === true &&
      preview?.authorizable === true &&
      maximumCostCents !== null &&
      !saving &&
      startPhase === 'idle'

    return (
      <Stack spacing={3}>
        <Stack spacing={0.5}>
          <Typography variant="h5">Review and start</Typography>
          <Typography variant="body2" color="text.secondary">
            Starting is the point where this video begins to spend money.
          </Typography>
        </Stack>

        <DestinationCard project={project} streamKey={draft.stream_key} />

        <Paper
          component="section"
          role="region"
          aria-label="Readiness"
          tabIndex={-1}
          ref={ref}
          variant="outlined"
          sx={{ p: 2.5, outlineOffset: 2 }}
        >
          <Stack spacing={2}>
            <Stack
              direction={{ xs: 'column', sm: 'row' }}
              spacing={1.5}
              sx={{ alignItems: { sm: 'center' }, justifyContent: 'space-between' }}
            >
              <Typography variant="h6">
                {validation?.startable ? 'Ready to start' : 'Still to prepare'}
              </Typography>
              <Button variant="outlined" onClick={onCheck} disabled={checking || saving}>
                Check this brief
              </Button>
            </Stack>
            {checking ? <LinearProgress aria-label="Checking the brief" /> : null}
            {problems.length === 0 ? (
              <Typography variant="body2" color="text.secondary">
                {validation
                  ? 'Nothing is standing in the way of this production.'
                  : 'This brief has not been checked yet.'}
              </Typography>
            ) : (
              <Stack spacing={2} divider={<Divider flexItem />}>
                {grouped(problems).map(([recovery, items]) => (
                  <Stack key={recovery} spacing={0.5}>
                    <Typography variant="subtitle2" component="h3">
                      {recovery}
                    </Typography>
                    {items.map(item => (
                      <Typography key={item.code} variant="body2" color="text.secondary">
                        {item.message}
                      </Typography>
                    ))}
                  </Stack>
                ))}
              </Stack>
            )}
          </Stack>
        </Paper>

        <Stack spacing={1.5}>
          <Button variant="outlined" onClick={onEstimate} disabled={estimating || saving} sx={{ alignSelf: 'flex-start' }}>
            Estimate the cost
          </Button>
          {estimating ? <LinearProgress aria-label="Estimating the cost" /> : null}
          {previewOutdated && !preview ? (
            <Alert severity="info">
              Your later changes have moved past the last estimate. Estimate again before
              starting.
            </Alert>
          ) : null}
          {preview ? <CostPreviewPanel preview={preview} /> : null}
        </Stack>

        <ExperimentBudgetPanel
          experiment={experiment}
          unavailable={experimentUnavailable}
        />

        <InheritedSettings draft={draft} />
        <ApprovalCard draft={draft} />

        <Paper variant="outlined" sx={{ p: 2.5 }}>
          <Stack spacing={1.5}>
            <Typography variant="h6">What this video may spend</Typography>
            <Typography variant="body2" color="text.secondary">
              Production stops and asks for a person if it would go past this figure.
            </Typography>
            <TextField
              label={`Maximum for this video (${currency})`}
              type="number"
              value={maximumCostCents === null ? '' : (maximumCostCents / 100).toFixed(2)}
              onChange={event =>
                onMaximum(
                  event.target.value === '' ? null : Math.round(Number(event.target.value) * 100),
                )
              }
              slotProps={{ htmlInput: { step: '0.01', min: '0' } }}
              sx={{ maxWidth: 280 }}
            />
            {preview && maximumCostCents !== null && preview.high_cents > maximumCostCents ? (
              <Alert severity="warning">
                {`This production could reach ${money(preview.high_cents, currency)}, which is more than the ${money(maximumCostCents, currency)} authorized here.`}
              </Alert>
            ) : null}
          </Stack>
        </Paper>

        {startMessage ? <Alert severity="info">{startMessage}</Alert> : null}

        <Box>
          <Button
            variant="contained"
            size="large"
            onClick={onStart}
            disabled={!ready}
          >
            Start production
          </Button>
          {startPhase === 'checking' || startPhase === 'starting' ? (
            <LinearProgress sx={{ mt: 2 }} aria-label="Starting this production" />
          ) : null}
        </Box>
      </Stack>
    )
  },
)
