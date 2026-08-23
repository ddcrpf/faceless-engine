import { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { ProjectWorkspaceShell } from '../components/project/ProjectWorkspaceShell'
import { AwaitingContract, ErrorState, Section, SkeletonRows } from '../components/shell/States'
import { api, Project } from '../lib/api'

export default function ProjectContent() {
  const { projectId, itemId } = useParams<{ projectId: string; itemId: string }>()
  const [project, setProject] = useState<Project | null>(null)
  const [error, setError] = useState<unknown>(null)
  function load() { if (projectId) void api.project(projectId).then(setProject).catch(setError) }
  useEffect(load, [projectId])
  if (error) return <div className="grain min-h-screen bg-background px-5 py-16 lg:px-8"><ErrorState error={error} onRetry={load} /></div>
  if (!project) return <div className="grain min-h-screen bg-background px-5 py-16 lg:px-8"><SkeletonRows rows={4} /></div>
  return <ProjectWorkspaceShell project={project} active="workspace"><Section title="Content" className="border-t-0" aside={<span className="technical text-muted-foreground">{itemId}</span>}><h1 className="display max-w-3xl text-3xl text-foreground lg:text-4xl">Content workspace</h1><p className="mt-4 max-w-2xl text-sm text-muted-foreground">The review monitor, script, visuals and voice appear here once project-scoped content is available.</p></Section><Section title="Review"><div className="grain hairline-t hairline-b relative aspect-[9/16] max-h-[70vh] w-full max-w-sm bg-elevated/50"><div className="absolute inset-0 flex items-end p-5"><span className="technical text-muted-foreground">No rendered media from API</span></div></div><div className="mt-6"><AwaitingContract what="The content item, review assets and approvals" endpointNote="Needs a contract: GET /api/projects/:id/content/:itemId" /></div></Section><Section title="Publishing copy"><AwaitingContract what="Caption, hashtags and publishing decision for this content item" endpointNote="Needs a contract: GET /api/projects/:id/content/:itemId/publishing" /></Section></ProjectWorkspaceShell>
}
