import AddOutlined from '@mui/icons-material/AddOutlined'
import { Alert, AppBar, Box, Button, Card, CardActions, CardContent, Chip, CircularProgress, Container, Stack, Toolbar, Typography } from '@mui/material'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import ChannelWizard from '../components/channels/ChannelWizard'
import { api, Channel } from '../lib/api'

export default function Channels() {
  const [channels, setChannels] = useState<Channel[] | null>(null)
  const [error, setError] = useState(false)
  const [wizardOpen, setWizardOpen] = useState(false)
  const refresh = () => { setError(false); void api.channels().then(setChannels).catch(() => setError(true)) }
  useEffect(refresh, [])
  async function run(action: () => Promise<unknown>) { try { await action(); refresh() } catch { setError(true) } }
  return <Box sx={{ minHeight: '100vh', bgcolor: 'background.default' }}>
    <AppBar position="static" color="transparent" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider' }}><Toolbar><Typography variant="h6" sx={{ flexGrow: 1 }}>Channel settings</Typography><Button component={Link} to="/">Projects</Button></Toolbar></AppBar>
    <Container maxWidth="lg" sx={{ py: 4 }}><Stack spacing={3}>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ justifyContent: 'space-between', alignItems: { sm: 'center' } }}><Box><Typography variant="h2">Publishing channels</Typography><Typography color="text.secondary">Connect an account, complete launch checks, and control its pipeline.</Typography></Box><Button variant="contained" startIcon={<AddOutlined />} onClick={() => setWizardOpen(true)}>Create channel</Button></Stack>
      {error ? <Alert severity="error">Channel data could not be loaded or updated.</Alert> : null}
      {channels === null ? <Box sx={{ py: 8, textAlign: 'center' }}><CircularProgress aria-label="Loading channels" /></Box> : null}
      {channels?.length === 0 ? <Alert severity="info">No channels have been created yet.</Alert> : null}
      {channels?.map(channel => <Card key={channel.id} variant="outlined"><CardContent><Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ justifyContent: 'space-between' }}><Box><Typography variant="h6">{channel.display_name}</Typography><Typography variant="body2" color="text.secondary">{channel.niche_key} · Created {channel.created_at.slice(0, 10)}</Typography></Box><Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}><Chip label={channel.status} color={channel.status === 'ready' ? 'success' : 'default'} />{channel.connected_platforms.map(platform => <Chip key={platform} size="small" label={platform} />)}</Box></Stack></CardContent><CardActions>{channel.status === 'draft' || channel.status === 'paused' ? <Button onClick={() => setWizardOpen(true)}>Connection setup</Button> : null}{channel.status === 'ready' ? <Button onClick={() => void run(() => api.pauseChannel(channel.id))}>Pause</Button> : null}{channel.status === 'paused' ? <Button onClick={() => void run(() => api.resumeChannel(channel.id))}>Resume</Button> : null}{channel.status !== 'archived' ? <Button color="error" onClick={() => void run(() => api.archiveChannel(channel.id))}>Archive</Button> : null}</CardActions></Card>)}
    </Stack>{wizardOpen ? <ChannelWizard onClose={() => setWizardOpen(false)} onActivated={() => { setWizardOpen(false); refresh() }} /> : null}</Container>
  </Box>
}
