import { useEffect, useState } from 'react'
import { ChevronRight, LogOut } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { PlatformIcon, PlatformLabel } from '../components/brand/PlatformIcon'
import { AppShell, Slate } from '../components/shell/AppShell'
import { ActionButton, AwaitingContract, EmptyState, ErrorState, Section, SkeletonRows } from '../components/shell/States'
import { api, CurrentUser, Project } from '../lib/api'

export default function ProjectSwitcher() {
  const navigate = useNavigate()
  const [user, setUser] = useState<CurrentUser | null>(null)
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [error, setError] = useState<unknown>(null)

  function load() {
    setError(null)
    void Promise.all([api.me(), api.listProjects()]).then(([nextUser, nextProjects]) => {
      setUser(nextUser)
      setProjects(nextProjects)
    }).catch(setError)
  }

  useEffect(load, [])

  async function signOut() {
    try { await api.logout() } finally { navigate('/login', { replace: true }) }
  }

  return <AppShell slate={<Slate projectName="Your projects" platform="Private beta" meta={<span className="technical text-muted-foreground">{user ? `Signed in · ${user.email}` : 'Checking session'}</span>} actions={<ActionButton onClick={() => void signOut()} icon={<LogOut size={13} />}>Sign out</ActionButton>} />}>
    <Section title="Memberships" aside={<span className="technical text-muted-foreground">GET /api/projects</span>} className="border-t-0">
      {projects === null && !error ? <SkeletonRows rows={2} /> : error ? <ErrorState error={error} onRetry={load} /> : projects?.length === 0 ? <EmptyState headline="No projects yet." body="A project is created for a single Instagram or YouTube account. Once an owner adds you, it appears here." /> : <ul>{projects?.map(project => <li key={project.id} className="hairline-b"><Link to={`/p/${project.id}`} className="group flex flex-wrap items-baseline justify-between gap-x-8 gap-y-2 py-5 transition-colors hover:bg-elevated/40"><span className="min-w-0"><PlatformLabel platform={project.platform} className="technical text-muted-foreground" /><span className="display mt-1 block truncate text-2xl text-foreground group-hover:text-primary">{project.display_name}</span></span><span className="flex flex-wrap items-center gap-x-6"><span className="technical text-accent">No account linked</span><span className="technical text-muted-foreground">{project.id}</span><ChevronRight aria-hidden size={16} className="text-muted-foreground/50 transition-colors group-hover:text-primary" /></span></Link></li>)}</ul>}
    </Section>
    <Section title="Connection health" aside={<span className="flex items-center gap-2"><PlatformIcon platform="instagram" size={15} /><PlatformIcon platform="youtube" size={15} /><PlatformIcon platform="whatsapp" size={15} /></span>}><AwaitingContract what="Instagram / YouTube / WhatsApp connection state" endpointNote="Needs a contract: connection status + last verified time per account" /></Section>
    <Section title="Action required"><AwaitingContract what="The approval, spend and publish queue" endpointNote="Needs a contract: pending approvals across projects" /></Section>
    <Section title="Active work"><AwaitingContract what="In-progress generation and render jobs" endpointNote="Needs a contract: job state + provider + started time" /></Section>
    <Section title="Month-to-date spend"><AwaitingContract what="Cost ledger totals and remaining budget" endpointNote="Needs a contract: per-project spend, budget cap, period" /></Section>
  </AppShell>
}
