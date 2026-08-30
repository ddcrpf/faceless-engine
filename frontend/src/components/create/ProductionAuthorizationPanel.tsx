import PaidOutlined from '@mui/icons-material/PaidOutlined'
import { Alert, Button, Paper, Stack, TextField, Typography } from '@mui/material'
import { useEffect, useState } from 'react'
import { ApiError, api } from '../../lib/api'
import type { ProductionDetail } from '../../lib/api'
import { money } from './creatorText'

export function ProductionAuthorizationPanel({
  production,
  onChanged,
}: {
  production: ProductionDetail
  onChanged: () => Promise<void>
}) {
  const maximum = production.authorization.maximum_cents
  const [next, setNext] = useState(maximum === null ? '' : (maximum / 100).toFixed(2))
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [warning, setWarning] = useState<string | null>(null)

  useEffect(() => {
    setNext(maximum === null ? '' : (maximum / 100).toFixed(2))
  }, [maximum])

  if (!production.authorization.held) return null

  async function authorize() {
    const cents = Math.round(Number(next) * 100)
    if (!Number.isFinite(cents) || cents <= (maximum ?? 0)) {
      setWarning('Enter an amount higher than the current maximum.')
      return
    }
    setBusy(true)
    setMessage(null)
    setWarning(null)
    try {
      const result = await api.adjustProductionAuthorization(production.video_id, {
        current_maximum_cents: maximum,
        new_maximum_cents: cents,
      })
      await onChanged()
      setMessage('The new maximum is recorded and this production can try the paid step again.')
      if (result.above_project_item_limit) {
        setWarning(
          `The project's separate per-video limit is still ${money(result.project_item_limit_cents, 'USD')}.`,
        )
      }
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) {
        await onChanged()
        setWarning('The maximum changed elsewhere. The latest value is shown; review it again.')
      } else {
        setWarning('The authorization could not be changed. Nothing was released.')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <Paper component="section" variant="outlined" sx={{ p: 2.5 }}>
      <Stack spacing={1.5}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
          <PaidOutlined />
          <Typography variant="h6">Spending approval needed</Typography>
        </Stack>
        <Typography variant="body2" color="text.secondary">
          {production.authorization.hold_kind === 'single_video_pause'
            ? 'This video crossed the single-video anomaly pause. Raising the maximum here also releases that pause up to the new figure.'
            : 'This video reached the maximum captured when production started.'}
        </Typography>
        <TextField
          label="New maximum for this video (USD)"
          type="number"
          value={next}
          onChange={event => setNext(event.target.value)}
          slotProps={{ htmlInput: { min: '0', step: '0.01' } }}
          sx={{ maxWidth: 300 }}
        />
        {warning ? <Alert severity="warning">{warning}</Alert> : null}
        {message ? <Alert severity="success">{message}</Alert> : null}
        <Button
          variant="contained"
          onClick={() => void authorize()}
          disabled={busy}
          sx={{ alignSelf: 'flex-start' }}
        >
          Authorize more and continue
        </Button>
      </Stack>
    </Paper>
  )
}
