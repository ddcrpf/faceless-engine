import ChevronRight from '@mui/icons-material/ChevronRight'
import Logout from '@mui/icons-material/Logout'
import MonitorHeart from '@mui/icons-material/MonitorHeart'
import PersonOutlined from '@mui/icons-material/PersonOutlined'
import { Alert, AppBar, Box, Button, Card, CardActionArea, CardContent, Chip, CircularProgress, Container, IconButton, Stack, Toolbar, Typography } from '@mui/material'
import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, CurrentUser, Project } from '../lib/api'

function ConnectionChip({ project }: { project: Project }) {
  const connection = project.connection
  if (!connection) return <Chip size="small" label="Account connection required" color="warning" />
  const identity = connection.account_handle || connection.account_id || 'Account identity pending'
  return <Chip size="small" label={`${identity} · ${connection.status}`} color={connection.status === 'connected' ? 'success' : 'warning'} />
}

export default function ProjectSwitcher() {
  const navigate = useNavigate()
  const [user, setUser] = useState<CurrentUser | null>(null)
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [error, setError] = useState<unknown>(null)

  function load() {
    setError(null)
    void Promise.all([api.me(), api.listProjects()])
      .then(([nextUser, nextProjects]) => { setUser(nextUser); setProjects(nextProjects) })
      .catch(setError)
  }

  useEffect(load, [])

  async function signOut() {
    try { await api.logout() } finally { navigate('/login', { replace: true }) }
  }

  return <Box sx={{ minHeight: '100vh', bgcolor: 'background.default' }}>
    <AppBar position="static" color="transparent" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider' }}>
      <Toolbar>
        <Typography variant="h5" component="h1" sx={{ flexGrow: 1 }}>Faceless Engine</Typography>
        <IconButton component={Link} to="/system-health" aria-label="System health"><MonitorHeart /></IconButton>
        <Button startIcon={<Logout />} onClick={() => void signOut()}>Sign out</Button>
      </Toolbar>
    </AppBar>
    <Container maxWidth="md" sx={{ py: { xs: 4, md: 7 } }}>
      <Stack spacing={3}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><PersonOutlined color="action" /><Typography color="text.secondary">{user ? `Signed in as ${user.email}` : 'Checking your session'}</Typography></Stack>
        <Typography variant="h2">Memberships</Typography>
        {projects === null && !error ? <Box sx={{ py: 6, textAlign: 'center' }}><CircularProgress aria-label="Loading projects" /></Box> : null}
        {error ? <Alert severity="error" action={<Button color="inherit" size="small" onClick={load}>Retry</Button>}>Projects could not be loaded.</Alert> : null}
        {projects?.length === 0 ? <Alert severity="info">No projects are available to this account yet.</Alert> : null}
        {projects?.map(project => <Card key={project.id} variant="outlined"><CardActionArea component={Link} to={`/p/${project.id}`}><CardContent><Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ justifyContent: 'space-between', alignItems: { sm: 'center' } }}><Box><Typography variant="overline" color="text.secondary">{project.platform}</Typography><Typography variant="h5">{project.display_name}</Typography></Box><Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><ConnectionChip project={project} /><ChevronRight color="action" /></Stack></Stack></CardContent></CardActionArea></Card>)}
      </Stack>
    </Container>
  </Box>
}
