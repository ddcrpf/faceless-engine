import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import UnavailablePanel from '../components/project/UnavailablePanel'
import { api, Project, ProjectMember, ProjectStream } from '../lib/api'

type Surface = 'overview' | 'planner' | 'composer' | 'analytics' | 'comments' | 'settings' | 'references'

const surfaceDetails: Record<Surface, { eyebrow: string; title: string; description: string }> = {
  overview: { eyebrow: 'Project overview', title: 'Control room', description: 'Account identity, stream permissions, and access for this workspace.' },
  planner: { eyebrow: 'Content system', title: 'Planner', description: 'The schedule, production state, and decisions waiting on a human.' },
  composer: { eyebrow: 'Content system', title: 'Composer', description: 'Turn an idea, reference, or upload into a bounded production brief.' },
  analytics: { eyebrow: 'Performance', title: 'Analytics', description: 'Account and content signals, with source and freshness visible.' },
  comments: { eyebrow: 'Community', title: 'Comments', description: 'A human-reviewed queue for drafted replies; nothing sends automatically.' },
  references: { eyebrow: 'Creative system', title: 'References', description: 'External references and their editable, approval-gated lessons.' },
  settings: { eyebrow: 'Creative system', title: 'Settings', description: 'Creative configuration and the streams this project may produce.' },
}

export default function ProjectSurface({ surface }: { surface: Surface }) {
  const { projectId } = useParams<{ projectId: string }>()
  const [project, setProject] = useState<Project | null>(null)
  const [streams, setStreams] = useState<ProjectStream[]>([])
  const [members, setMembers] = useState<ProjectMember[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!projectId) return
    setError(null)
    Promise.all([api.project(projectId), api.projectStreams(projectId), api.projectMembers(projectId)])
      .then(([nextProject, nextStreams, nextMembers]) => {
        setProject(nextProject)
        setStreams(nextStreams)
        setMembers(nextMembers)
      })
      .catch(err => setError(String(err)))
  }, [projectId])

  if (error) return <div className="p-margin-page text-sm text-error">Could not load this project: {error}</div>
  if (!project) return <div className="p-margin-page text-sm text-on-surface-variant">Loading project workspace…</div>

  const content = surface === 'overview'
    ? <Overview project={project} streams={streams} members={members} />
    : surface === 'settings'
      ? <Settings project={project} streams={streams} onStreamsChange={setStreams} />
      : <UncontractedSurface surface={surface} />

  return <div className="p-margin-page mx-auto max-w-6xl space-y-8 pb-12"><ProjectHeader project={project} surface={surface} />{content}</div>
}

function ProjectHeader({ project, surface }: { project: Project; surface: Surface }) {
  const details = surfaceDetails[surface]
  return <header className="border-b border-outline-variant pb-7">
    <Link to="/" className="font-mono text-[10px] uppercase tracking-[0.14em] text-outline hover:text-primary">All projects</Link>
    <p className="mt-5 font-mono text-[10px] uppercase tracking-[0.14em] text-outline">{details.eyebrow}</p>
    <div className="mt-2 flex flex-wrap items-end justify-between gap-4">
      <div><h1 className="font-display text-5xl text-ink sm:text-6xl">{details.title}</h1><p className="mt-3 text-sm text-on-surface-variant">{details.description}</p></div>
      <div className="text-right"><p className="font-display text-2xl text-ink">{project.display_name}</p><p className="mt-1 text-xs capitalize text-on-surface-variant">{project.platform} · {project.status}</p></div>
    </div>
  </header>
}

function Overview({ project, streams, members }: { project: Project; streams: ProjectStream[]; members: ProjectMember[] }) {
  return <div className="space-y-10">
    <Section title="Account identity"><div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"><Info label="Platform" value={project.platform} /><Info label="Timezone" value={project.timezone} /><Info label="Monthly budget" value={project.monthly_budget_cents == null ? 'Not set' : `$${(project.monthly_budget_cents / 100).toFixed(2)}`} /><Info label="Status" value={project.status} /></div></Section>
    <Section title="Enabled streams" aside="Live project contract"><StreamList projectId={project.id} streams={streams} onChange={() => undefined} readOnly /></Section>
    <Section title="Access" aside="Live project contract">
      {members.length === 0 ? <EmptyMessage>Data not available yet</EmptyMessage> : <ul className="divide-y divide-outline-variant border-y border-outline-variant">{members.map(member => <li key={member.user_id} className="flex flex-wrap items-center justify-between gap-3 py-4 text-sm"><span className="text-ink">{member.display_name ?? member.email}</span><span className="font-mono text-xs text-outline">joined {member.joined_at.slice(0, 10)}</span></li>)}</ul>}
    </Section>
    <section className="grid gap-4 lg:grid-cols-3">
      <UnavailablePanel title="Daily metrics" endpoint="GET /api/projects/:id/analytics" detail="This panel intentionally carries no stand-in figures. It needs project-scoped metrics with a source and collection time." />
      <UnavailablePanel title="Upcoming content" endpoint="GET /api/projects/:id/content" detail="The planner layout is ready, but the project content queue contract has not been implemented." />
      <UnavailablePanel title="Comment backlog" endpoint="GET /api/projects/:id/comments" detail="Comment counts will appear here once the project-scoped inbox is available." />
    </section>
  </div>
}

function Settings({ project, streams, onStreamsChange }: { project: Project; streams: ProjectStream[]; onStreamsChange: (streams: ProjectStream[]) => void }) {
  return <div className="space-y-10">
    <Section title="Enabled streams" aside="Live project contract"><StreamList projectId={project.id} streams={streams} onChange={onStreamsChange} /></Section>
    <section className="grid gap-4 lg:grid-cols-2">
      <UnavailablePanel title="Profile versions" endpoint="GET /api/projects/:id/profile-versions" detail="Creative rules will be versioned here once the profile contract is available." />
      <UnavailablePanel title="Prompt templates" endpoint="GET /api/projects/:id/prompt-templates" detail="Templates are not shown as local drafts: edits must be saved to a real project contract." />
      <UnavailablePanel title="Voice presets" endpoint="GET /api/projects/:id/voice-presets" detail="The current voice configuration is not exposed as project-scoped data yet." />
      <UnavailablePanel title="Visual presets" endpoint="GET /api/projects/:id/visual-presets" detail="The current visual configuration is not exposed as project-scoped data yet." />
    </section>
  </div>
}

function StreamList({ projectId, streams, onChange, readOnly = false }: { projectId: string; streams: ProjectStream[]; onChange: (streams: ProjectStream[]) => void; readOnly?: boolean }) {
  const [pendingKey, setPendingKey] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function toggle(stream: ProjectStream) {
    setPendingKey(stream.key)
    setError(null)
    try {
      const updated = await api.setStreamEnabled(projectId, stream.key, !stream.enabled)
      onChange(streams.map(candidate => candidate.id === updated.id ? updated : candidate))
    } catch (err) {
      setError(String(err))
    } finally {
      setPendingKey(null)
    }
  }

  if (streams.length === 0) return <EmptyMessage>Data not available yet</EmptyMessage>
  return <div className="space-y-3"><ul className="grid gap-3 sm:grid-cols-2">{streams.map(stream => <li key={stream.id} className="flex items-center justify-between gap-4 rounded-xl border border-outline-variant bg-surface-container-lowest px-5 py-4"><div><p className="text-sm capitalize text-ink">{stream.key.replace(/_/g, ' ')}</p><p className="mt-1 font-mono text-[10px] uppercase tracking-wide text-outline">{stream.key}</p></div>{readOnly ? <span className="text-xs text-on-surface-variant">{stream.enabled ? 'Enabled' : 'Disabled'}</span> : <button type="button" onClick={() => void toggle(stream)} disabled={pendingKey === stream.key} className="desk-secondary-action px-3 py-2 text-xs disabled:opacity-50">{pendingKey === stream.key ? 'Saving…' : stream.enabled ? 'Disable' : 'Enable'}</button>}</li>)}</ul>{error && <p className="text-sm text-error">Could not update stream: {error}</p>}</div>
}

function UncontractedSurface({ surface }: { surface: Exclude<Surface, 'overview' | 'settings'> }) {
  const apiBySurface = {
    planner: ['Planned content', 'GET /api/projects/:id/content'],
    composer: ['New content', 'POST /api/projects/:id/content/estimate'],
    analytics: ['Performance console', 'GET /api/projects/:id/analytics'],
    comments: ['Comment queue', 'GET /api/projects/:id/comments'],
    references: ['Reference library', 'GET /api/projects/:id/references'],
  } as const
  const [title, endpoint] = apiBySurface[surface]
  return <div className="space-y-7"><section className="rounded-xl border border-outline-variant bg-surface-container-lowest p-5 sm:p-7"><div className="flex flex-wrap items-center justify-between gap-4 border-b border-outline-variant pb-5"><h2 className="font-display text-3xl text-ink">{title}</h2><button type="button" disabled className="desk-primary-action px-4 py-2 text-sm opacity-50">Action unavailable</button></div><div className="grid gap-3 py-6 sm:grid-cols-2 lg:grid-cols-3">{[1, 2, 3].map(index => <div key={index} className="min-h-28 rounded-lg border border-dashed border-outline-variant bg-surface-container p-4"><p className="font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Project data</p><p className="mt-4 text-sm text-on-surface-variant">Data not available yet</p></div>)}</div></section><UnavailablePanel title={title} endpoint={endpoint} /></div>
}

function Section({ title, aside, children }: { title: string; aside?: string; children: React.ReactNode }) {
  return <section><div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-outline-variant pb-3"><h2 className="font-display text-3xl text-ink">{title}</h2>{aside && <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-outline">{aside}</span>}</div><div className="pt-5">{children}</div></section>
}

function Info({ label, value }: { label: string; value: string }) {
  return <div className="rounded-xl bg-surface-container p-5"><p className="text-xs uppercase tracking-wide text-outline">{label}</p><p className="mt-2 text-sm capitalize text-ink">{value}</p></div>
}

function EmptyMessage({ children }: { children: React.ReactNode }) {
  return <div className="rounded-lg border border-dashed border-outline-variant px-5 py-6 text-sm text-on-surface-variant">{children}</div>
}
