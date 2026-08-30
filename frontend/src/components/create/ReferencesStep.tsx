// References and the rights intent recorded with them.
//
// The API has no route that lists a draft's references, so this shows what was
// added here and says so plainly rather than implying the brief has none.

import DeleteOutlined from '@mui/icons-material/DeleteOutlined'
import UploadFileOutlined from '@mui/icons-material/UploadFileOutlined'
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  IconButton,
  LinearProgress,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from '@mui/material'
import { useRef, useState } from 'react'
import type { AddReferenceBody, DraftReference, ReferenceUse } from '../../lib/api'
import { REFERENCE_USES } from './creatorText'

const RIGHTS_FOR_USE: Record<string, AddReferenceBody['rights_status']> = {
  creator_owned: 'creator_declared',
  licensed: 'licensed',
  public_domain: 'public_domain',
  inspiration_only: 'public_domain',
}

export function ReferencesStep({
  references,
  busy,
  error,
  onAdd,
  onUpload,
  onRemove,
}: {
  references: DraftReference[]
  busy: boolean
  error: string | null
  onAdd: (body: Omit<AddReferenceBody, 'expected_revision'>) => void
  onUpload: (file: File, intendedUse: ReferenceUse) => void
  onRemove: (reference: DraftReference) => void
}) {
  const [value, setValue] = useState('')
  const [use, setUse] = useState<ReferenceUse>('inspiration_only')
  const [attribution, setAttribution] = useState('')
  const picker = useRef<HTMLInputElement | null>(null)
  const chosen = REFERENCE_USES.find(entry => entry.key === use)

  function submit() {
    const trimmed = value.trim()
    if (!trimmed) return
    onAdd({
      source_kind: /^https?:\/\//i.test(trimmed) ? 'url' : 'description',
      source_value: trimmed,
      intended_use: use,
      rights_status: RIGHTS_FOR_USE[use] ?? null,
      attribution: attribution.trim() || null,
    })
    setValue('')
    setAttribution('')
  }

  return (
    <Stack spacing={3}>
      <Stack spacing={0.5}>
        <Typography variant="h5">Source material</Typography>
        <Typography variant="body2" color="text.secondary">
          Record where material came from and how this video may use it. Rights are decided here,
          not during production.
        </Typography>
      </Stack>

      {error ? <Alert severity="warning">{error}</Alert> : null}

      <TextField
        label="Link or description"
        value={value}
        onChange={event => setValue(event.target.value)}
        fullWidth
        multiline
        minRows={2}
        helperText="A web address, or a description of material you already hold."
      />
      <TextField
        select
        label="How this video may use it"
        value={use}
        onChange={event => setUse(event.target.value as ReferenceUse)}
        fullWidth
        helperText={chosen?.help}
      >
        {REFERENCE_USES.map(entry => (
          <MenuItem key={entry.key} value={entry.key}>
            {entry.label}
          </MenuItem>
        ))}
      </TextField>
      <TextField
        label="Attribution"
        value={attribution}
        onChange={event => setAttribution(event.target.value)}
        fullWidth
        helperText="Required where the licence or source asks for credit."
      />

      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5}>
        <Button variant="contained" onClick={submit} disabled={busy || !value.trim()}>
          Add reference
        </Button>
        <Button
          variant="outlined"
          startIcon={<UploadFileOutlined />}
          onClick={() => picker.current?.click()}
          disabled={busy}
        >
          Upload a file
        </Button>
        <input
          ref={picker}
          type="file"
          hidden
          aria-label="Upload a reference file"
          onChange={event => {
            const file = event.target.files?.[0]
            if (file) onUpload(file, use)
            event.target.value = ''
          }}
        />
      </Stack>
      {busy ? <LinearProgress aria-label="Saving the reference" /> : null}

      <Box>
        <Typography variant="subtitle1" gutterBottom>
          Added in this session
        </Typography>
        {references.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            Nothing added here yet. References saved earlier are kept with the brief, and they are
            still checked before this video starts.
          </Typography>
        ) : (
          <Stack spacing={1.5}>
            {references.map(reference => (
              <Card key={reference.id} variant="outlined">
                <CardContent>
                  <Stack
                    direction="row"
                    spacing={2}
                    sx={{ alignItems: 'flex-start', justifyContent: 'space-between' }}
                  >
                    <Stack spacing={1}>
                      <Typography sx={{ overflowWrap: 'anywhere' }}>
                        {reference.display_name || reference.source.value}
                      </Typography>
                      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
                        <Chip
                          size="small"
                          label={
                            REFERENCE_USES.find(entry => entry.key === reference.intended_use)
                              ?.label ?? 'Recorded'
                          }
                        />
                        {reference.rights_review_required ? (
                          <Chip size="small" color="warning" label="Needs a rights decision" />
                        ) : null}
                        {reference.may_publish ? (
                          <Chip size="small" color="success" label="May appear in the video" />
                        ) : (
                          <Chip size="small" variant="outlined" label="Not published" />
                        )}
                      </Box>
                    </Stack>
                    <IconButton
                      aria-label={`Remove ${reference.display_name || reference.source.value || 'this reference'}`}
                      onClick={() => onRemove(reference)}
                      disabled={busy}
                    >
                      <DeleteOutlined />
                    </IconButton>
                  </Stack>
                </CardContent>
              </Card>
            ))}
          </Stack>
        )}
      </Box>
    </Stack>
  )
}
