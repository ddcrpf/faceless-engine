import ConstructionOutlined from '@mui/icons-material/ConstructionOutlined'
import { Alert, Stack, Typography } from '@mui/material'

export function PhaseAvailability({ phase, capability }: { phase: string; capability: string }) {
  return (
    <Alert icon={<ConstructionOutlined />} severity="info" variant="outlined">
      <Stack spacing={0.5}>
        <Typography sx={{ fontWeight: 700 }}>Planned in {phase} — {capability}</Typography>
        <Typography variant="body2">This capability will appear here when its product phase is complete.</Typography>
      </Stack>
    </Alert>
  )
}
