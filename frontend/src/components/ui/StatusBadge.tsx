interface StatusBadgeProps {
  state: string
}

interface BadgeStyle {
  label: string
  className: string
}

function getStyle(state: string): BadgeStyle {
  switch (state) {
    case 'topic_proposed':
      return { label: 'Proposed', className: 'bg-surface-container text-on-surface-variant' }
    case 'topic_approved':
      return { label: 'Approved', className: 'bg-tertiary-container/20 text-tertiary' }
    case 'scripting':
    case 'fact_checking':
    case 'script_revising':
      return { label: 'Writing', className: 'bg-secondary-container/20 text-secondary' }
    case 'script_review':
      return {
        label: 'Script Review',
        className: 'bg-artsy-pink-soft text-primary border border-artsy-pink/30',
      }
    case 'voice_review':
      return {
        label: 'Voice Review',
        className: 'bg-artsy-pink-soft text-primary border border-artsy-pink/30',
      }
    case 'render_review':
      return {
        label: 'Render Review',
        className: 'bg-artsy-pink-soft text-primary border border-artsy-pink/30',
      }
    case 'script_approved':
    case 'voicing':
      return { label: 'Voicing', className: 'bg-secondary-container/20 text-secondary' }
    case 'visualizing':
    case 'rendering':
      return { label: 'Producing', className: 'bg-secondary-container/20 text-secondary' }
    case 'scheduled':
    case 'publishing':
      return { label: 'Queued', className: 'bg-tertiary-container/20 text-tertiary' }
    case 'published':
      return { label: 'Published', className: 'bg-tertiary text-on-tertiary' }
    case 'failed':
      return { label: 'Failed', className: 'bg-error-container text-error' }
    case 'killed':
    case 'topic_rejected':
      return { label: 'Killed', className: 'bg-surface-container text-on-surface-variant/50' }
    default:
      return {
        label: state.replace(/_/g, ' '),
        className: 'bg-surface-container text-on-surface-variant',
      }
  }
}

export default function StatusBadge({ state }: StatusBadgeProps) {
  const { label, className } = getStyle(state)
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${className}`}>
      {label}
    </span>
  )
}
