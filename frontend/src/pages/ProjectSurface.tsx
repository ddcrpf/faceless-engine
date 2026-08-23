import { useEffect, useState } from 'react'
import { MessageSquare, RadioTower, Sparkles } from 'lucide-react'
import { useParams } from 'react-router-dom'
import { PlatformIcon, PlatformLabel } from '../components/brand/PlatformIcon'
import { StreamSwitch } from '../components/controls/StreamSwitch'
import { ContractInspector, ProjectWorkspaceShell } from '../components/project/ProjectWorkspaceShell'
import { SignalRow } from '../components/signals/Signal'
import { ActionButton, AwaitingContract, EmptyState, ErrorState, Section, SkeletonRows } from '../components/shell/States'
import { api, Project, ProjectMember, ProjectStream } from '../lib/api'

type Surface = 'overview' | 'planner' | 'composer' | 'analytics' | 'comments' | 'settings' | 'references'

export default function ProjectSurface({ surface }: { surface: Surface }) {
  const { projectId } = useParams<{ projectId: string }>()
  const [project, setProject] = useState<Project | null>(null)
  const [streams, setStreams] = useState<ProjectStream[] | null>(null)
  const [members, setMembers] = useState<ProjectMember[] | null>(null)
  const [error, setError] = useState<unknown>(null)

  function load() {
    if (!projectId) return
    setError(null)
    void Promise.all([api.project(projectId), api.projectStreams(projectId), api.projectMembers(projectId)])
      .then(([nextProject, nextStreams, nextMembers]) => { setProject(nextProject); setStreams(nextStreams); setMembers(nextMembers) })
      .catch(setError)
  }

  useEffect(load, [projectId])
  if (error) return <div className="grain min-h-screen bg-background px-5 py-16 lg:px-8"><ErrorState error={error} onRetry={load} /></div>
  if (!project || !streams || !members) return <div className="grain min-h-screen bg-background px-5 py-16 lg:px-8"><SkeletonRows rows={4} /></div>

  const contracts = ['GET /api/projects/{id}', 'GET /api/projects/{id}/streams', 'GET /api/projects/{id}/members']
  return <ProjectWorkspaceShell project={project} active={surface} inspector={<ContractInspector contracts={contracts} />}>
    {surface === 'overview' ? <Overview project={project} streams={streams} members={members} /> : null}
    {surface === 'settings' ? <Settings project={project} streams={streams} onStreamsChange={setStreams} /> : null}
    {surface === 'planner' ? <Planner /> : null}
    {surface === 'composer' ? <Composer /> : null}
    {surface === 'analytics' ? <Analytics /> : null}
    {surface === 'comments' ? <Comments /> : null}
    {surface === 'references' ? <References /> : null}
  </ProjectWorkspaceShell>
}

function Overview({ project, streams, members }: { project: Project; streams: ProjectStream[]; members: ProjectMember[] }) {
  return <>
    <Section title="Account identity" className="border-t-0"><div className="grid gap-6 sm:grid-cols-3"><Field label="Platform"><PlatformLabel platform={project.platform} size={18} className="mt-2 text-base capitalize text-foreground" /></Field><Field label="Timezone">{project.timezone}</Field><Field label="Created">{project.created_at.slice(0, 10)}</Field></div></Section>
    <Section title="Enabled streams"><StreamRows streams={streams} /></Section>
    <Section title="Access">{members.length ? <ul>{members.map(member => <li key={member.user_id} className="hairline-b flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 py-4"><span className="text-sm text-foreground">{member.display_name ?? member.email}</span><span className="technical text-muted-foreground">joined {member.joined_at.slice(0, 10)}</span></li>)}</ul> : <EmptyState headline="No members listed." body="Project membership is available from the API, but this project has no member records." />}</Section>
    <Section title="Waiting on you" aside={<span className="technical text-muted-foreground">Signal treatments, no live queue yet</span>}><SignalRow signals={[{ kind: 'approval', detail: 'Review approvals in Human gates' }, { kind: 'spend', detail: 'Estimates require a project contract' }, { kind: 'publish', detail: 'Publishing surfaces after a render decision' }, { kind: 'blocked', detail: 'Blockers appear with job state' }]} /></Section>
    <Section title="Daily metrics"><AwaitingContract what="Account and content metrics with source and freshness" endpointNote="Needs a contract: metric value, source, collected_at" /></Section>
    <Section title="Upcoming content & active production"><AwaitingContract what="The planner queue and running production jobs" endpointNote="Needs a contract: content items, states, scheduled time" /></Section>
    <Section title="Comment backlog & budget"><AwaitingContract what="Unanswered comments and remaining budget for the period" endpointNote="Needs a contract: comment queue counts, budget cap, spend to date" /></Section>
  </>
}

function Settings({ project, streams, onStreamsChange }: { project: Project; streams: ProjectStream[]; onStreamsChange: (value: ProjectStream[]) => void }) {
  const [pendingKey, setPendingKey] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  async function setEnabled(stream: ProjectStream, enabled: boolean) {
    setPendingKey(stream.key); setError(null)
    try { const updated = await api.setStreamEnabled(project.id, stream.key, enabled); onStreamsChange(streams.map(item => item.id === updated.id ? updated : item)) } catch (nextError) { setError(nextError) } finally { setPendingKey(null) }
  }
  return <>
    <Section title="Profile versions" className="border-t-0"><AwaitingContract what="Profile versions that capture creative rules at a point in time" endpointNote="Needs a contract: GET /api/projects/:id/profile-versions" /></Section>
    <Section title="Prompt templates"><AwaitingContract what="Editable prompt templates, provider and model selection" endpointNote="Needs a contract: GET /api/projects/:id/prompt-templates" /></Section>
    <Section title="Voice presets"><AwaitingContract what="Voice options and the default choice" endpointNote="Needs a contract: GET /api/projects/:id/voice-presets" /></Section>
    <Section title="Visual presets"><AwaitingContract what="Visual options and the default choice" endpointNote="Needs a contract: GET /api/projects/:id/visual-presets" /></Section>
    <Section title="Enabled streams"><StreamRows streams={streams} pendingKey={pendingKey} onToggle={setEnabled} />{error ? <div className="mt-6"><ErrorState error={error} /></div> : null}</Section>
    <Section title="Budget & automation"><AwaitingContract what="The project budget, spend to date and automation policy" endpointNote="Needs a contract: GET and PATCH /api/projects/:id/settings" /></Section>
  </>
}

function Planner() {
  return <><Section title="Planned content" className="border-t-0" aside={<ActionButton variant="primary" disabled>New content</ActionButton>}><AwaitingContract what="The calendar and list of content planned for this project" endpointNote="Needs a contract: GET /api/projects/:id/content" /></Section><Section title="Planner filters"><div className="grid gap-6 sm:grid-cols-2"><ContractField label="Stream" /><ContractField label="Status" /></div></Section></>
}

function Composer() {
  return <><Section title="Source" className="border-t-0"><div className="flex flex-wrap gap-2">{['Idea', 'Reference', 'Upload'].map(option => <button key={option} type="button" disabled className="key-cap rounded-[3px] px-4 py-3 text-left opacity-60"><span className="technical block text-muted-foreground">Requires content contract</span><span className="mt-1 block text-base text-foreground">{option}</span></button>)}</div><div className="mt-6"><AwaitingContract what="A source idea, reference, or upload for a new production brief" endpointNote="Needs a contract: POST /api/projects/:id/content" /></div></Section><Section title="Brief"><div className="grid gap-6 lg:grid-cols-2"><ContractField label="Working title" /><ContractField label="Stream" /><div className="lg:col-span-2"><ContractField label="Angle and beats" multiline /></div></div></Section><Section title="Presets"><AwaitingContract what="Creative, voice and visual presets used to estimate a brief" endpointNote="Needs a contract: GET /api/projects/:id/presets" /></Section><Section title="Before anything runs"><SignalRow signals={[{ kind: 'spend', detail: 'Run a real estimate before paid work' }, { kind: 'approval', detail: 'You approve each stage; nothing auto-runs' }, { kind: 'publish', detail: 'The connected account remains visible around publication' }]} /></Section></>
}

function Analytics() {
  return <><Section title="Performance console" icon={<RadioTower size={13} />} className="border-t-0"><div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{['Reach', 'Views', 'Engagement', 'Retention', 'Follower change', 'Connection'].map(label => <div key={label} className="instrument-bay rounded-[3px] p-3"><p className="technical text-[10px] text-muted-foreground">{label}</p><div className="readout-glass mt-2.5 rounded-[2px] px-2.5 py-3"><p className="technical text-muted-foreground">No reading</p></div></div>)}</div><div className="mt-8"><AwaitingContract what="Project-scoped analytics, source attribution and freshness" endpointNote="Needs a contract: GET /api/projects/:id/analytics" /></div></Section></>
}

function Comments() {
  return <Section title="Comment queue" icon={<MessageSquare size={13} />} className="border-t-0"><AwaitingContract what="Comments with context, drafted replies and a human decision" endpointNote="Needs a contract: GET /api/projects/:id/comments" /></Section>
}

function References() {
  return <><Section title="WhatsApp references" icon={<PlatformIcon platform="whatsapp" size={15} />} className="border-t-0"><AwaitingContract what="References, their source media and extracted lessons" endpointNote="Needs a contract: GET /api/projects/:id/references" /></Section><Section title="Apply to profile" icon={<Sparkles size={13} />}><div className="signal-strip border-l-signal-approval py-1"><p className="technical text-signal-approval">Needs approval</p><p className="mt-2 max-w-lg text-sm text-muted-foreground">Applying lessons updates the project profile version. This is public-facing and requires explicit approval.</p><p className="technical mt-3 text-muted-foreground">Disabled — apply has no backend contract</p></div></Section></>
}

function StreamRows({ streams, pendingKey, onToggle }: { streams: ProjectStream[]; pendingKey?: string | null; onToggle?: (stream: ProjectStream, enabled: boolean) => void }) {
  if (!streams.length) return <EmptyState headline="No streams available." body="This platform has no configurable streams yet." />
  return <ul className="grid gap-4 sm:grid-cols-2">{streams.map(stream => <li key={stream.key} className="signal-strip flex items-center justify-between gap-4 py-2" style={{ borderLeftColor: stream.enabled ? 'var(--signal-publish)' : 'var(--hairline)' }}><div className="min-w-0"><p className="flex items-center gap-2 text-base text-foreground"><PlatformIcon platform={stream.key.split('_')[0] ?? ''} size={15} /><span>{stream.key.replace(/_/g, ' ')}</span></p><p className="technical mt-1 text-muted-foreground">{stream.key}</p></div>{onToggle ? <StreamSwitch label={`${stream.key} stream`} checked={stream.enabled} pending={pendingKey === stream.key} onChange={enabled => onToggle(stream, enabled)} /> : <span className="technical text-muted-foreground">{stream.enabled ? 'On' : 'Off'}</span>}</li>)}</ul>
}

function ContractField({ label, multiline = false }: { label: string; multiline?: boolean }) {
  return <label className="block"><span className="technical text-muted-foreground">{label}</span>{multiline ? <textarea disabled rows={4} placeholder="Not available from API" className="field-well mt-3 w-full resize-y px-4 py-3 text-base text-foreground placeholder:text-muted-foreground/60" /> : <input disabled placeholder="Not available from API" className="field-well mt-3 w-full px-4 py-3 text-base text-foreground placeholder:text-muted-foreground/60" />}</label>
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <div><p className="technical text-muted-foreground">{label}</p><div className="mt-2 text-base text-foreground">{children}</div></div>
}
