import AccountCircleOutlined from '@mui/icons-material/AccountCircleOutlined'
import AddCircleOutlined from '@mui/icons-material/AddCircleOutlined'
import CheckCircleOutlined from '@mui/icons-material/CheckCircleOutlined'
import ScheduleOutlined from '@mui/icons-material/ScheduleOutlined'
import { Alert, Box, Button, Card, CardContent, Chip, CircularProgress, Divider, FormControlLabel, LinearProgress, List, ListItemButton, ListItemText, Paper, Stack, Switch, Typography } from '@mui/material'
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { PhaseAvailability } from '../components/project/PhaseAvailability'
import { ProjectWorkspaceShell, WorkspaceNavKey } from '../components/project/ProjectWorkspaceShell'
import { api, Project, ProductionDraft, ProjectMember, ProjectStream } from '../lib/api'

type Surface = Exclude<WorkspaceNavKey, 'workspace'>

export default function ProjectSurface({ surface }: { surface: Surface }) {
  const { projectId } = useParams<{ projectId: string }>()
  const [project, setProject] = useState<Project | null>(null)
  const [streams, setStreams] = useState<ProjectStream[] | null>(null)
  const [members, setMembers] = useState<ProjectMember[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [pending, setPending] = useState<string | null>(null)

  function load() {
    if (!projectId) return
    setError(null)
    void Promise.all([api.project(projectId), api.projectStreams(projectId), api.projectMembers(projectId)])
      .then(([nextProject, nextStreams, nextMembers]) => { setProject(nextProject); setStreams(nextStreams); setMembers(nextMembers) })
      .catch(setError)
  }
  useEffect(load, [projectId])
  if (error) return <Box sx={{ p: 6 }}><Alert severity="error">This project could not be loaded.</Alert></Box>
  if (!project || !streams || !members) return <Box sx={{ p: 6, textAlign: 'center' }}><CircularProgress aria-label="Loading project" /></Box>

  async function setEnabled(stream: ProjectStream, enabled: boolean) {
    setPending(stream.id)
    try { const updated = await api.setStreamEnabled(project!.id, stream.key, enabled); setStreams(current => current?.map(item => item.id === updated.id ? updated : item) ?? []) } catch (reason) { setError(reason) } finally { setPending(null) }
  }

  return <ProjectWorkspaceShell project={project} active={surface}>
    {surface === 'overview' ? <Overview project={project} streams={streams} members={members} /> : null}
    {surface === 'settings' ? <Settings streams={streams} pending={pending} onToggle={setEnabled} /> : null}
    {surface === 'analytics' ? <PhaseAvailability phase="Phase 2" capability="Analytics sync" /> : null}
    {surface === 'planner' || surface === 'composer' ? <BriefsPanel projectId={project.id} /> : null}
    {surface === 'references' ? <PhaseAvailability phase="Phase 3" capability="Creative reference library" /> : null}
  </ProjectWorkspaceShell>
}

function Overview({ project, streams, members }: { project: Project; streams: ProjectStream[]; members: ProjectMember[] }) {
  const connection = project.connection
  return <Stack spacing={3}>
    <Typography variant="h2">Project overview</Typography>
    <Card variant="outlined"><CardContent><Stack spacing={2}><Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><AccountCircleOutlined /><Typography variant="h6">Account identity</Typography></Stack><Typography variant="body1">{connection?.account_handle || connection?.account_id || 'Account connection required'}</Typography><Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}><Chip label={project.platform} /><Chip label={connection?.status || 'not connected'} color={connection?.status === 'connected' ? 'success' : 'warning'} />{connection?.verified_at ? <Chip icon={<CheckCircleOutlined />} label="Verified" color="success" /> : <Chip icon={<ScheduleOutlined />} label="Verification pending" color="warning" />}</Box>{connection?.expires_at ? <Typography variant="body2" color="text.secondary">Credential expiry: {connection.expires_at}</Typography> : null}</Stack></CardContent></Card>
    <StreamPanel streams={streams} />
    <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="h6" gutterBottom>Project access</Typography><Stack divider={<Divider flexItem />}>{members.map(member => <Box key={member.user_id} sx={{ py: 1 }}><Typography>{member.display_name || member.email}</Typography><Typography variant="body2" color="text.secondary">Member since {member.joined_at.slice(0, 10)}</Typography></Box>)}</Stack></Paper>
  </Stack>
}

function Settings({ streams, pending, onToggle }: { streams: ProjectStream[]; pending: string | null; onToggle: (stream: ProjectStream, enabled: boolean) => void }) {
  return <Stack spacing={3}><Typography variant="h2">Creative settings</Typography><PhaseAvailability phase="Phase 3" capability="Editing creative profiles here" /><StreamPanel streams={streams} pending={pending} onToggle={onToggle} /></Stack>
}

// Briefs in progress. A brief keeps its own address, so returning to one
// continues it rather than beginning another.
function BriefsPanel({ projectId }: { projectId: string }) {
  const [drafts, setDrafts] = useState<ProductionDraft[] | null>(null)
  useEffect(() => { void api.listDrafts(projectId).then(result => setDrafts(result.drafts)).catch(() => setDrafts([])) }, [projectId])
  return <Stack spacing={3}>
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ justifyContent: 'space-between', alignItems: { sm: 'center' } }}>
      <Typography variant="h2">Videos in preparation</Typography>
      <Button component={Link} to={`/p/${projectId}/create`} variant="contained" startIcon={<AddCircleOutlined />}>Create a video</Button>
    </Stack>
    <Paper variant="outlined" sx={{ p: 2 }}>
      {drafts === null ? <LinearProgress aria-label="Loading briefs" /> : drafts.length === 0
        ? <Typography variant="body2" color="text.secondary">No brief is in preparation. Start one to describe the next video.</Typography>
        : <List disablePadding>{drafts.map(item => <ListItemButton key={item.id} component={Link} to={`/p/${projectId}/drafts/${item.id}`}><ListItemText primary={item.working_title || item.brief?.core_idea || 'Untitled brief'} secondary={`Last saved ${item.updated_at.slice(0, 10)}`} /></ListItemButton>)}</List>}
    </Paper>
  </Stack>
}

function StreamPanel({ streams, pending, onToggle }: { streams: ProjectStream[]; pending?: string | null; onToggle?: (stream: ProjectStream, enabled: boolean) => void }) {
  return <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="h6" gutterBottom>Enabled streams</Typography><Stack divider={<Divider flexItem />}>{streams.map(stream => <Box key={stream.id} sx={{ py: 1, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}><Box><Typography sx={{ textTransform: 'capitalize' }}>{stream.key.replace(/_/g, ' ')}</Typography><Typography variant="body2" color="text.secondary">{!stream.available ? 'This format cannot be produced yet' : stream.enabled ? 'Enabled' : 'Paused'}</Typography></Box>{!stream.available ? <Chip size="small" variant="outlined" label="Not available yet" /> : onToggle ? <FormControlLabel control={<Switch checked={stream.enabled} disabled={pending === stream.id} onChange={event => onToggle(stream, event.target.checked)} />} label={pending === stream.id ? 'Saving' : 'Enabled'} labelPlacement="start" /> : <Chip size="small" label={stream.enabled ? 'Enabled' : 'Paused'} />}</Box>)}</Stack>{pending ? <LinearProgress sx={{ mt: 2 }} /> : null}</Paper>
}
