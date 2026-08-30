import { Stack, TextField, Typography } from '@mui/material'
import type { DraftBrief } from '../../lib/api'

function lines(value: string): string[] | null {
  const parts = value.split('\n').map(item => item.trim()).filter(Boolean)
  return parts.length > 0 ? parts : null
}

export function IntentStep({
  brief,
  workingTitle,
  onBrief,
  onTitle,
}: {
  brief: DraftBrief
  workingTitle: string | null
  onBrief: (change: Partial<DraftBrief>) => void
  onTitle: (value: string) => void
}) {
  return (
    <Stack spacing={3}>
      <Stack spacing={0.5}>
        <Typography variant="h5">What is this video about?</Typography>
        <Typography variant="body2" color="text.secondary">
          The idea is the only thing needed to keep a draft. Everything else can wait.
        </Typography>
      </Stack>
      <TextField
        label="Core idea"
        value={brief.core_idea ?? ''}
        onChange={event => onBrief({ core_idea: event.target.value })}
        multiline
        minRows={3}
        fullWidth
        helperText="The subject, question, claim, or story this video should cover."
      />
      <TextField
        label="Working title"
        value={workingTitle ?? ''}
        onChange={event => onTitle(event.target.value)}
        fullWidth
      />
      <TextField
        label="What the viewer should take away"
        value={brief.audience_outcome ?? ''}
        onChange={event => onBrief({ audience_outcome: event.target.value })}
        multiline
        minRows={2}
        fullWidth
      />
      <TextField
        label="Angle"
        value={brief.angle ?? ''}
        onChange={event => onBrief({ angle: event.target.value })}
        fullWidth
        helperText="The point of view this video takes."
      />
      <TextField
        label="Points that must appear"
        value={(brief.key_points ?? []).join('\n')}
        onChange={event => onBrief({ key_points: lines(event.target.value) })}
        multiline
        minRows={2}
        fullWidth
        helperText="One per line."
      />
      <TextField
        label="Things to avoid"
        value={(brief.exclusions ?? []).join('\n')}
        onChange={event => onBrief({ exclusions: lines(event.target.value) })}
        multiline
        minRows={2}
        fullWidth
        helperText="One per line."
      />
      <TextField
        label="Notes for the writer"
        value={brief.creator_notes ?? ''}
        onChange={event => onBrief({ creator_notes: event.target.value })}
        multiline
        minRows={2}
        fullWidth
      />
      <TextField
        label="Existing script"
        value={brief.existing_script ?? ''}
        onChange={event => onBrief({ existing_script: event.target.value })}
        multiline
        minRows={3}
        fullWidth
        helperText="Optional source material for the writing step. It is not published as written."
      />
    </Stack>
  )
}
