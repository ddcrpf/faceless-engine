import { NavLink } from 'react-router-dom'

const NAV_ITEMS = [
  { to: '/', icon: 'dashboard', label: 'Production overview' },
  { to: '/kanban', icon: 'view_kanban', label: 'Pipeline board' },
  { to: '/approvals', icon: 'fact_check', label: 'Review queue' },
  { to: '/channels', icon: 'live_tv', label: 'Channel settings' },
  { to: '/analytics', icon: 'bar_chart', label: 'Analytics' },
]

export default function SideNav() {
  return (
    <nav className="desk-rail hidden h-screen w-64 shrink-0 flex-col md:flex">
      <div className="border-b border-outline-variant px-5 py-6">
        <p className="font-display text-2xl leading-none text-ink">Faceless Engine</p>
        <p className="mt-2 font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Private beta · production</p>
      </div>
      <ul className="flex-1 space-y-1 px-3 py-5">
        {NAV_ITEMS.map(({ to, icon, label }) => (
          <li key={to}>
            <NavLink
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                [
                  'desk-nav-link flex items-center gap-3 px-3 py-2.5 text-sm transition-colors',
                  isActive
                    ? 'desk-nav-link-active font-medium text-primary'
                    : 'text-on-surface-variant',
                ].join(' ')
              }
            >
              <span className="material-symbols-outlined text-[20px] leading-none">{icon}</span>
              {label}
            </NavLink>
          </li>
        ))}
      </ul>
      <div className="border-t border-outline-variant px-5 py-4 font-mono text-[10px] uppercase tracking-[0.12em] text-outline">
        Human gates armed
      </div>
    </nav>
  )
}
