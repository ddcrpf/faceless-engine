import { useNavigate } from 'react-router-dom'
import { api } from '../../lib/api'

interface TopNavProps {
  title: string
  actions?: React.ReactNode
}

export default function TopNav({ title, actions }: TopNavProps) {
  const navigate = useNavigate()

  async function handleLogout() {
    await api.logout()
    navigate('/login')
  }

  return (
    <header className="desk-slate flex items-center justify-between px-5 py-4 sm:px-8">
      <div>
        <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Faceless Engine · Production desk</p>
        <span className="mt-1 block font-display text-2xl leading-none text-ink">{title}</span>
      </div>
      <div className="flex items-center gap-3">
        {actions}
        <button
          onClick={handleLogout}
          className="desk-secondary-action px-3 py-2 text-xs"
        >
          Logout
        </button>
      </div>
    </header>
  )
}
