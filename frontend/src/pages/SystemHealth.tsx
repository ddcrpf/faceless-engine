import CheckCircleOutlined from '@mui/icons-material/CheckCircleOutlined'
import ErrorOutlined from '@mui/icons-material/ErrorOutlined'
import HistoryOutlined from '@mui/icons-material/HistoryOutlined'
import StorageOutlined from '@mui/icons-material/StorageOutlined'
import { Alert, Box, Card, CardContent, CircularProgress, Container, Stack, Typography } from '@mui/material'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, SystemHealth } from '../lib/api'

export default function SystemHealthPage() {
  const [health, setHealth] = useState<SystemHealth | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => { void api.systemHealth().then(setHealth).catch(() => setError(true)) }, [])
  if (error) return <Container sx={{ py: 6 }}><Alert severity="error">System health is unavailable. Please try again shortly.</Alert></Container>
  if (!health) return <Box sx={{ py: 10, textAlign: 'center' }}><CircularProgress aria-label="Loading system health" /></Box>
  const healthy = health.status === 'healthy'
  return <Container maxWidth="md" sx={{ py: 6 }}><Stack spacing={3}><Typography component={Link} to="/" color="primary">All projects</Typography><Typography variant="h2">System health</Typography><Alert severity={healthy ? 'success' : health.status === 'degraded' ? 'warning' : 'error'} icon={healthy ? <CheckCircleOutlined /> : <ErrorOutlined />}>{healthy ? 'All checked services are healthy.' : `System is ${health.status}.`}</Alert><Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}><StatusCard icon={<StorageOutlined />} label="Database" status={health.database.status} /><StatusCard icon={<CheckCircleOutlined />} label="Authenticated API" status={health.api.status} /></Stack><Card variant="outlined"><CardContent><Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><HistoryOutlined /><Typography variant="h6">Latest visible worker activity</Typography></Stack>{health.latest_worker_activity ? <Typography sx={{ mt: 1 }}>{health.latest_worker_activity.worker} · {health.latest_worker_activity.state || 'working'} · {health.latest_worker_activity.ok ? 'completed' : 'needs attention'}</Typography> : <Typography color="text.secondary" sx={{ mt: 1 }}>No worker activity is visible for your projects yet.</Typography>}</CardContent></Card><Typography variant="body2" color="text.secondary">Checked {new Date(health.checked_at).toLocaleString()}</Typography></Stack></Container>
}

function StatusCard({ icon, label, status }: { icon: React.ReactNode; label: string; status: string }) { return <Card variant="outlined" sx={{ flex: 1 }}><CardContent><Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>{icon}<Typography>{label}</Typography></Stack><Typography color={status === 'healthy' ? 'success.main' : 'warning.main'} sx={{ mt: 1, textTransform: 'capitalize' }}>{status}</Typography></CardContent></Card> }
