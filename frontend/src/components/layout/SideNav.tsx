import { NavLink } from 'react-router-dom'

const NAV_ITEMS = [
  { to: '/', icon: 'dashboard', label: 'Dashboard' },
  { to: '/kanban', icon: 'view_kanban', label: 'Kanban' },
  { to: '/approvals', icon: 'fact_check', label: 'Approvals' },
  { to: '/channels', icon: 'live_tv', label: 'Channels' },
  { to: '/analytics', icon: 'bar_chart', label: 'Analytics' },
]

export default function SideNav() {
  return (
    <nav className="hidden md:flex flex-col w-60 shrink-0 h-screen bg-surface border-r border-outline-variant">
      <div className="px-4 py-5 border-b border-outline-variant">
        <p className="font-serif text-lg text-ink leading-tight">Faceless Engine</p>
        <p className="text-xs text-on-surface-variant mt-0.5">Creative OS</p>
      </div>
      <ul className="flex-1 py-2 space-y-0.5">
        {NAV_ITEMS.map(({ to, icon, label }) => (
          <li key={to}>
            <NavLink
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                [
                  'flex items-center gap-3 px-4 py-2 text-sm transition-colors',
                  isActive
                    ? 'bg-surface-container-high border-l-2 border-primary font-medium text-primary'
                    : 'text-on-surface-variant hover:bg-surface-container border-l-2 border-transparent',
                ].join(' ')
              }
            >
              <span className="material-symbols-outlined text-[20px] leading-none">{icon}</span>
              {label}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  )
}
