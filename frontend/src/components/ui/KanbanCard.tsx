import StatusBadge from './StatusBadge'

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

const PLATFORM_COLORS: Record<string, string> = {
  youtube: '#FF0000',
  instagram: '#C13584',
  tiktok: '#010101',
}

const PLATFORM_LABELS: Record<string, string> = {
  youtube: 'YT',
  instagram: 'IG',
  tiktok: 'TT',
}

function platformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform.slice(0, 2).toUpperCase()
}

function platformColor(platform: string): string {
  return PLATFORM_COLORS[platform] ?? '#666'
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
          <span
            key={platform}
            className="text-[10px] font-bold px-1 py-0.5 rounded"
            style={{ background: platformColor(platform), color: '#fff' }}
          >
            {platformLabel(platform)}
          </span>
        ))}
      </div>
    </div>
  )
}
