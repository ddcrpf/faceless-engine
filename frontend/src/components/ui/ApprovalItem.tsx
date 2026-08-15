interface ApprovalItemProps {
  id: string
  title: string
  subtitle: string
  gateLabel: string
  gateIcon: string
  waitingSince: string
  isSelected: boolean
  hasBlocking: boolean
  onClick: () => void
}

function formatWaiting(isoDate: string): string {
  const diff = Date.now() - new Date(isoDate).getTime()
  const totalMins = Math.floor(diff / 60_000)
  const h = Math.floor(totalMins / 60)
  const m = totalMins % 60
  if (h === 0) return `${m}m ago`
  return `${h}h ${m}m ago`
}

function gateColorClass(gateLabel: string): string {
  switch (gateLabel) {
    case 'Script': return 'text-primary'
    case 'Voice':  return 'text-secondary'
    case 'Video':  return 'text-tertiary'
    default:       return 'text-outline'
  }
}

export default function ApprovalItem({
  title,
  subtitle,
  gateLabel,
  gateIcon,
  waitingSince,
  isSelected,
  hasBlocking,
  onClick,
}: ApprovalItemProps) {
  const colorClass = gateColorClass(gateLabel)

  const rowClass = [
    'w-full text-left px-4 py-3 border-b border-outline-variant cursor-pointer transition-colors',
    isSelected
      ? 'bg-surface border-l-2 border-l-primary'
      : 'hover:bg-surface/50',
  ].join(' ')

  return (
    <button type="button" className={rowClass} onClick={onClick}>
      <div className="flex items-start justify-between gap-2 mb-1">
        <div className={`flex items-center gap-1 text-xs font-medium uppercase tracking-wide ${colorClass}`}>
          <span className="material-symbols-outlined text-base leading-none">{gateIcon}</span>
          <span>{gateLabel}</span>
        </div>
        {hasBlocking && (
          <span className="text-xs text-error font-medium border border-error/30 bg-error-container px-1.5 py-0.5 rounded">
            High Priority
          </span>
        )}
      </div>
      <p className="text-base font-medium text-ink leading-tight line-clamp-2 mb-1">{title}</p>
      <p className="text-sm text-outline truncate mb-1">{subtitle}</p>
      <p className="text-xs text-on-surface-variant">{formatWaiting(waitingSince)}</p>
    </button>
  )
}
