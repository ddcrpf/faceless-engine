import { useEffect, useState } from 'react'
import { Alert, Box, CircularProgress } from '@mui/material'
import { useParams } from 'react-router-dom'
import { PhaseAvailability } from '../components/project/PhaseAvailability'
import { ProjectWorkspaceShell } from '../components/project/ProjectWorkspaceShell'
import { api, Project } from '../lib/api'

export default function ProjectContent() {
  const { projectId } = useParams<{ projectId: string }>()
  const [project, setProject] = useState<Project | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => { if (projectId) void api.project(projectId).then(setProject).catch(() => setError(true)) }, [projectId])
  if (error) return <Box sx={{ p: 6 }}><Alert severity="error">This project could not be loaded.</Alert></Box>
  if (!project) return <Box sx={{ p: 6, textAlign: 'center' }}><CircularProgress /></Box>
  return <ProjectWorkspaceShell project={project} active="workspace"><PhaseAvailability phase="Phase 2" capability="Content briefs and creative profiles" /></ProjectWorkspaceShell>
}
