import { Alert, Box, Divider, Paper, Stack, Typography } from '@mui/material'
import type { InternalExperimentAuthorization } from '../../lib/api'
import { money } from './creatorText'

const inr = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
})

export function ExperimentBudgetPanel({
  experiment,
  unavailable,
}: {
  experiment: InternalExperimentAuthorization | null
  unavailable: boolean
}) {
  return (
    <Paper
      component="section"
      role="region"
      aria-label="Internal validation experiment"
      variant="outlined"
      sx={{ p: 2.5 }}
    >
      <Stack spacing={2}>
        <Stack spacing={0.5}>
          <Typography variant="h6">Internal validation experiment</Typography>
          <Typography variant="body2" color="text.secondary">
            A one-time authorization for our owned-channel trial. It is separate from the
            project's monthly operating budget and does not reset monthly.
          </Typography>
        </Stack>

        {unavailable ? (
          <Alert severity="warning">
            The experiment authorization could not be loaded. Starting remains governed by the
            server's spending checks.
          </Alert>
        ) : experiment === null ? (
          <Typography variant="body2" color="text.secondary">
            Loading the experiment authorization.
          </Typography>
        ) : !experiment.applies ? (
          <Alert severity="info">This brief is not part of the internal validation experiment.</Alert>
        ) : (
          <>
            <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
              <Stack spacing={0.25}>
                <Typography variant="body2" color="text.secondary">
                  Remaining
                </Typography>
                <Typography variant="h6" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                  {`${inr.format(experiment.experiment_remaining_inr ?? 0)} remaining`}
                </Typography>
              </Stack>
              <Stack spacing={0.25}>
                <Typography variant="body2" color="text.secondary">
                  Total authorization
                </Typography>
                <Typography variant="h6" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                  {inr.format(experiment.total_authorization_inr)}
                </Typography>
              </Stack>
            </Box>
            <Typography variant="body2">
              {`${inr.format(experiment.single_video_pause_inr)} single-video pause before another paid step.`}
            </Typography>
            <Divider />
            <Typography variant="body2" color="text.secondary">
              {`Provider charges stay in USD: ${money(experiment.experiment_spent_usd_cents ?? 0, 'USD')} spent and ${money(experiment.experiment_remaining_usd_cents ?? 0, 'USD')} remaining under the conversion basis dated ${experiment.conversion_basis.as_of}.`}
            </Typography>
          </>
        )}
      </Stack>
    </Paper>
  )
}
