import FactCheckOutlined from '@mui/icons-material/FactCheckOutlined'
import RefreshOutlined from '@mui/icons-material/RefreshOutlined'
import { Alert, AppBar, Box, Button, Card, CardActions, CardContent, Chip, CircularProgress, Container, Stack, Toolbar, Typography } from '@mui/material'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Gate1Video, Gate2Video, Gate25Video, Gate3Video } from '../lib/api'

type ReviewItem = { id: string; title: string; detail: string; gate: string; approveAction: string }

function itemsFromQueues(topic: Gate1Video[], script: Gate2Video[], voice: Gate25Video[], render: Gate3Video[]): ReviewItem[] {
  return [
    ...topic.map(item => ({ id: item.id, title: item.title, detail: item.angle, gate: 'Topic review', approveAction: 'approve' })),
    ...script.map(item => ({ id: item.id, title: item.title, detail: item.form_key, gate: 'Script review', approveAction: 'approve' })),
    ...voice.map(item => ({ id: item.id, title: item.title, detail: item.form_key, gate: 'Voice review', approveAction: 'approve' })),
    ...render.map(item => ({ id: item.id, title: item.title, detail: item.form_key, gate: 'Render review', approveAction: 'approve' })),
  ]
}

export default function Approvals() {
  const [items, setItems] = useState<ReviewItem[] | null>(null)
  const [error, setError] = useState(false)
  const [pending, setPending] = useState<string | null>(null)
  const load = useCallback(() => {
    setError(false)
    void Promise.all([api.gate1(), api.gate2(), api.gate25(), api.gate3()])
      .then(([topic, script, voice, render]) => setItems(itemsFromQueues(topic, script.videos, voice, render)))
      .catch(() => setError(true))
  }, [])
  useEffect(load, [load])
  async function approve(item: ReviewItem) {
    setPending(item.id)
    try { await api.gateAction(item.id, { action: item.approveAction }); load() } finally { setPending(null) }
  }
  return <Box sx={{ minHeight: '100vh', bgcolor: 'background.default' }}><AppBar position="static" color="transparent" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider' }}><Toolbar><Typography variant="h6" sx={{ flexGrow: 1 }}>Global review queue</Typography><Button component={Link} to="/">Projects</Button></Toolbar></AppBar><Container maxWidth="lg" sx={{ py: 4 }}><Stack spacing={3}><Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><FactCheckOutlined color="primary" /><Typography color="text.secondary">Human gates across projects you can access</Typography><Button startIcon={<RefreshOutlined />} onClick={load}>Refresh</Button></Stack>{error ? <Alert severity="error">The review queue could not be loaded.</Alert> : null}{items === null ? <Box sx={{ py: 8, textAlign: 'center' }}><CircularProgress aria-label="Loading review queue" /></Box> : null}{items?.length === 0 ? <Alert severity="success">Nothing requires review right now.</Alert> : null}{items?.map(item => <Card key={item.id} variant="outlined"><CardContent><Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ justifyContent: 'space-between' }}><Box><Chip size="small" label={item.gate} color="primary" /><Typography variant="h6" sx={{ mt: 1 }}>{item.title}</Typography><Typography color="text.secondary">{item.detail}</Typography></Box></Stack></CardContent><CardActions><Button variant="contained" disabled={pending === item.id} onClick={() => void approve(item)}>Approve</Button></CardActions></Card>)}</Stack></Container></Box>
}
