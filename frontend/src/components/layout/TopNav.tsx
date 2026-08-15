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
    <header className="flex items-center justify-between px-6 py-3 bg-surface/80 backdrop-blur border-b border-outline-variant">
      <span className="font-medium text-on-surface text-sm">{title}</span>
      <div className="flex items-center gap-3">
        {actions}
        <button
          onClick={handleLogout}
          className="text-xs text-on-surface-variant hover:text-on-surface transition-colors px-2 py-1 rounded hover:bg-surface-container"
        >
          Logout
        </button>
      </div>
    </header>
  )
}
