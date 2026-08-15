import StatusBadge from './StatusBadge'
import PlatformIcon from './PlatformIcon'

interface KanbanCardProps {
  id: string
  title: string
  channelName: string
  state: string
  formKey: string
  platformAccounts: Record<string, string> | null
  updatedAt: string
  channelColor: string
  onClick?: () => void
}

export default function KanbanCard({
  title,
  channelName,
  state,
  formKey,
  platformAccounts,
  channelColor,
  onClick,
}: KanbanCardProps) {
  const platforms = platformAccounts ? Object.keys(platformAccounts) : []

  return (
    <div
      className="border-l-4 bg-surface rounded-r-lg p-3 mb-2 pencil-border hover:bg-surface-container-low transition-colors cursor-pointer"
      style={{ borderLeftColor: channelColor }}
      onClick={onClick}
    >
      <p className="text-sm font-medium text-ink line-clamp-2">{title}</p>
      <p className="text-xs text-on-surface-variant mt-1">{channelName}</p>
      <div className="flex items-center gap-1.5 mt-2 flex-wrap">
        <StatusBadge state={state} />
        <span className="text-xs font-mono text-on-surface-variant/60">{formKey}</span>
        {platforms.map(platform => (
          <PlatformIcon key={platform} platform={platform} size={14} />
        ))}
      </div>
    </div>
  )
}
