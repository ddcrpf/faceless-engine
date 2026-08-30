// The three read-only statements the review step is built around: where this
// video publishes, what it inherits and from which layer, and how it gets
// approved. None of them is a control, because none of them is a choice the
// draft API can save.

import AccountCircleOutlined from '@mui/icons-material/AccountCircleOutlined'
import CheckCircleOutlined from '@mui/icons-material/CheckCircleOutlined'
import GavelOutlined from '@mui/icons-material/GavelOutlined'
import ScheduleOutlined from '@mui/icons-material/ScheduleOutlined'
import {
  Alert,
  Box,
  Card,
  CardContent,
  Chip,
  List,
  ListItem,
  ListItemText,
  Paper,
  Stack,
  Typography,
} from '@mui/material'
import type { ProductionDraft, Project } from '../../lib/api'
import { INHERITED_SETTINGS, layerLabel, settingAt, streamLabel } from './creatorText'

export function DestinationCard({ project, streamKey }: { project: Project; streamKey: string | null }) {
  const connection = project.connection
  const identity = connection?.account_handle || connection?.account_id
  return (
    <Card component="section" role="region" aria-label="Where this publishes" variant="outlined">
      <CardContent>
        <Stack spacing={1.5}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <AccountCircleOutlined />
            <Typography variant="h6">Where this publishes</Typography>
          </Stack>
          <Typography variant="body1">{identity || 'Account connection required'}</Typography>
          <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
            <Chip size="small" label={streamLabel(streamKey)} />
            {connection?.verified_at ? (
              <Chip
                size="small"
                icon={<CheckCircleOutlined />}
                color="success"
                label="Account verified"
              />
            ) : (
              <Chip
                size="small"
                icon={<ScheduleOutlined />}
                color="warning"
                label="Account not verified"
              />
            )}
          </Box>
        </Stack>
      </CardContent>
    </Card>
  )
}

export function InheritedSettings({ draft }: { draft: ProductionDraft }) {
  const effective = draft.effective
  const settings = effective?.settings
  const rows = INHERITED_SETTINGS.flatMap(entry => {
    const value = settingAt(settings, entry.path)
    if (value === undefined || value === null) return []
    return [{ ...entry, value: entry.describe(value), layer: layerLabel(effective?.sources[entry.path]) }]
  })
  return (
    <Paper
      component="section"
      role="region"
      aria-label="Inherited production settings"
      variant="outlined"
      sx={{ p: 2.5 }}
    >
      <Stack spacing={1}>
        <Typography variant="h6">Settings this video inherits</Typography>
        {effective?.available === false ? (
          <Alert severity="warning">
            This project's production settings need attention before a video can inherit them.
          </Alert>
        ) : null}
        <List dense disablePadding>
          {rows.map(row => (
            <ListItem key={row.path} disableGutters divider>
              <ListItemText primary={row.label} secondary={row.value} />
              {row.layer ? <Chip size="small" variant="outlined" label={row.layer} /> : null}
            </ListItem>
          ))}
        </List>
      </Stack>
    </Paper>
  )
}

export function ApprovalCard({ draft }: { draft: ProductionDraft }) {
  const settings = draft.effective?.settings
  const finalReview = settingAt(settings, 'review.gate3_required') === true
  const factCheckBlocks = settingAt(settings, 'review.fact_check_blocks_approval') === true
  return (
    <Card variant="outlined">
      <CardContent>
        <Stack spacing={1.5}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <GavelOutlined />
            <Typography variant="h6">How this production gets approved</Typography>
          </Stack>
          <Typography variant="body2">
            {finalReview
              ? 'A person approves the finished video before it can be published.'
              : 'The finished video is approved automatically once its checks pass.'}
          </Typography>
          <Typography variant="body2">
            {factCheckBlocks
              ? 'An unresolved factual claim stops approval until a person settles it.'
              : 'Factual findings are reviewed alongside the script.'}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            Automatic approval never skips account checks, source rights, spending limits, or a
            stop that needs a person.
          </Typography>
        </Stack>
      </CardContent>
    </Card>
  )
}
