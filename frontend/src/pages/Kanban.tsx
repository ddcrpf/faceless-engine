import ViewKanbanOutlined from '@mui/icons-material/ViewKanbanOutlined'
import { Alert, AppBar, Box, Card, CardContent, CircularProgress, Container, Stack, Toolbar, Typography } from '@mui/material'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, PipelineShape, VideoSummary } from '../lib/api'

export default function Kanban() {
  const [videos, setVideos] = useState<VideoSummary[] | null>(null)
  const [shape, setShape] = useState<PipelineShape | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => { void Promise.all([api.videos(), api.pipelineShape()]).then(([nextVideos, nextShape]) => { setVideos(nextVideos); setShape(nextShape) }).catch(() => setError(true)) }, [])
  return <Box sx={{ minHeight: '100vh', bgcolor: 'background.default' }}>
    <AppBar position="static" color="transparent" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider' }}><Toolbar><Typography variant="h6" sx={{ flexGrow: 1 }}>Pipeline board</Typography><Typography component={Link} to="/" color="primary">Projects</Typography></Toolbar></AppBar>
    <Container maxWidth={false} sx={{ py: 4 }}><Stack spacing={3}><Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><ViewKanbanOutlined color="primary" /><Typography color="text.secondary">Live pipeline state across your accessible projects</Typography></Stack>{error ? <Alert severity="error">The pipeline board could not be loaded.</Alert> : null}{!videos || !shape ? <Box sx={{ py: 8, textAlign: 'center' }}><CircularProgress aria-label="Loading pipeline board" /></Box> : <Box sx={{ display: 'flex', gap: 2, overflowX: 'auto', pb: 2 }}>{shape.phases.map(phase => { const phaseVideos = videos.filter(video => phase.states.includes(video.state)); return <Card key={phase.key} variant="outlined" sx={{ minWidth: 260, flex: '0 0 260px' }}><CardContent><Typography variant="h6">{phase.label}</Typography><Typography variant="body2" color="text.secondary">{phaseVideos.length} items</Typography><Stack spacing={1} sx={{ mt: 2 }}>{phaseVideos.map(video => <Card key={video.id} variant="outlined"><CardContent sx={{ p: 1.5 }}><Typography sx={{ fontWeight: 600 }}>{video.title}</Typography><Typography variant="body2" color="text.secondary">{video.channel_name} · {video.state}</Typography></CardContent></Card>)}</Stack></CardContent></Card> })}</Box>}</Stack></Container>
  </Box>
}
