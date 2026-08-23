import { NavLink, useParams } from 'react-router-dom'

export default function SideNav() {
  const { projectId } = useParams<{ projectId?: string }>()
  const projectPrefix = projectId ? `/p/${projectId}` : null
  const workspaceItems = projectPrefix ? [
    { to: projectPrefix, icon: 'space_dashboard', label: 'Overview', end: true },
    { to: `${projectPrefix}/planner`, icon: 'calendar_month', label: 'Planner' },
    { to: `${projectPrefix}/composer`, icon: 'edit_note', label: 'Composer' },
    { to: `${projectPrefix}/analytics`, icon: 'query_stats', label: 'Analytics' },
    { to: `${projectPrefix}/comments`, icon: 'forum', label: 'Comments' },
    { to: `${projectPrefix}/references`, icon: 'collections_bookmark', label: 'References' },
    { to: `${projectPrefix}/settings`, icon: 'tune', label: 'Settings' },
  ] : []
  const operationsItems = [
    { to: '/', icon: 'folder_open', label: 'Projects', end: true },
    { to: '/approvals', icon: 'fact_check', label: 'Review queue' },
    { to: '/kanban', icon: 'view_kanban', label: 'Pipeline board' },
    { to: '/channels', icon: 'live_tv', label: 'Channel settings' },
  ]

  return <nav className="desk-rail hidden h-screen w-64 shrink-0 flex-col md:flex">
    <div className="border-b border-outline-variant px-5 py-6">
      <p className="font-display text-2xl leading-none text-ink">Faceless Engine</p>
      <p className="mt-2 font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Private beta · production</p>
    </div>
    <ul className="flex-1 space-y-1 px-3 py-5">
      {workspaceItems.length > 0 && <li className="px-3 pb-2 pt-1 font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Workspace</li>}
      {workspaceItems.map(({ to, icon, label, end }) => <NavItem key={to} to={to} icon={icon} label={label} end={end} />)}
      {workspaceItems.length > 0 && <li className="px-3 pb-2 pt-5 font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Operations</li>}
      {operationsItems.map(({ to, icon, label, end }) => <NavItem key={to} to={to} icon={icon} label={label} end={end} />)}
    </ul>
    <div className="border-t border-outline-variant px-5 py-4 font-mono text-[10px] uppercase tracking-[0.12em] text-outline">Human gates armed</div>
  </nav>
}

function NavItem({ to, icon, label, end = false }: { to: string; icon: string; label: string; end?: boolean }) {
  return <li><NavLink to={to} end={end} className={({ isActive }) => ['desk-nav-link flex items-center gap-3 px-3 py-2.5 text-sm transition-colors', isActive ? 'desk-nav-link-active font-medium text-primary' : 'text-on-surface-variant'].join(' ')}><span className="material-symbols-outlined text-[20px] leading-none">{icon}</span>{label}</NavLink></li>
}
