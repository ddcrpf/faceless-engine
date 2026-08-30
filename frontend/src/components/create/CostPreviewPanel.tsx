// What this video is expected to cost, and what could not be priced.
//
// An unpriced stage is not a rounding problem: nothing bounds what it may
// spend, so the estimate cannot authorize a start. Both states are ordinary and
// both are stated in full, with the reason the estimator gave.

import {
  Alert,
  Box,
  Chip,
  Divider,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material'
import type { DraftPreview } from '../../lib/api'
import { budgetSummary, creatorAssumptions, money } from './creatorText'

function Figure({ label, value }: { label: string; value: string }) {
  return (
    <Stack spacing={0.25}>
      <Typography variant="body2" color="text.secondary">
        {label}
      </Typography>
      <Typography variant="h6" sx={{ fontVariantNumeric: 'tabular-nums' }}>
        {value}
      </Typography>
    </Stack>
  )
}

export function CostPreviewPanel({ preview }: { preview: DraftPreview }) {
  const currency = preview.currency
  const assumptions = creatorAssumptions(preview.assumptions)
  const budget = budgetSummary(preview.budget, currency)
  return (
    <Paper
      component="section"
      role="region"
      aria-label="Estimated cost"
      variant="outlined"
      sx={{ p: 2.5 }}
    >
      <Stack spacing={2.5}>
        <Stack spacing={0.5}>
          <Typography variant="h6">What this video should cost</Typography>
          <Typography variant="body2" color="text.secondary">
            An estimate of future spend, not money already charged.
          </Typography>
        </Stack>

        <Stack direction="row" spacing={4} sx={{ flexWrap: 'wrap', rowGap: 2 }}>
          <Figure label="If everything goes well" value={money(preview.low_cents, currency)} />
          <Figure label="Most likely" value={money(preview.likely_cents, currency)} />
          <Figure label="At most" value={money(preview.high_cents, currency)} />
        </Stack>

        {preview.authorizable ? null : (
          <Alert severity="warning">
            Part of this production has no price yet, so there is nothing to authorize against.
            Production cannot start until every paid step can be bounded.
          </Alert>
        )}

        <TableContainer sx={{ overflowX: 'auto' }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Step</TableCell>
                <TableCell>Work</TableCell>
                <TableCell align="right">At most</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {preview.stages.map(stage => (
                <TableRow key={stage.key}>
                  <TableCell>
                    <Stack spacing={0.5}>
                      <Typography variant="body2">{stage.label}</Typography>
                      {stage.priced ? null : (
                        <Typography variant="body2" color="text.secondary">
                          {stage.unpriced_reason}
                        </Typography>
                      )}
                    </Stack>
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2">{`${stage.units} ${stage.unit}`}</Typography>
                  </TableCell>
                  <TableCell align="right">
                    {stage.priced ? (
                      <Typography variant="body2" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                        {money(stage.high_cents, currency)}
                      </Typography>
                    ) : (
                      <Chip size="small" color="warning" label="Not priced" />
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>

        {assumptions.length > 0 ? (
          <Box>
            <Divider sx={{ mb: 2 }} />
            <Typography variant="subtitle2" gutterBottom>
              What this estimate assumes
            </Typography>
            <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
              {assumptions.map(item => (
                <Chip
                  key={item.label}
                  size="small"
                  variant="outlined"
                  label={`${item.label}: ${item.value}`}
                />
              ))}
            </Box>
          </Box>
        ) : null}

        <Box>
          <Divider sx={{ mb: 2 }} />
          <Typography variant="subtitle2" gutterBottom>
            Monthly project budget ({currency})
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {budget ?? 'No budget figure is available for this project.'}
          </Typography>
          {preview.budget?.item_limit_cents !== undefined ? (
            <Typography variant="body2" color="text.secondary">
              {`This project allows at most ${money(preview.budget.item_limit_cents, currency)} on one video.`}
            </Typography>
          ) : null}
          {preview.budget?.blocked ? (
            <Alert severity="warning" sx={{ mt: 1.5 }}>
              {preview.budget.reason ?? 'New paid work cannot start for this project right now.'}
            </Alert>
          ) : null}
        </Box>
      </Stack>
    </Paper>
  )
}
