interface MetricCardProps {
  label: string
  value: string | number
  icon?: string
  trend?: string
  highlight?: boolean
}

export default function MetricCard({ label, value, icon, trend, highlight }: MetricCardProps) {
  const isPositiveTrend = trend?.startsWith('+')
  const isNegativeTrend = trend?.startsWith('-')

  return (
    <div
      className={[
        'relative rounded-lg border p-4',
        highlight
          ? 'bg-creative-lavender-soft border-creative-lavender/20'
          : 'bg-surface-container-low pencil-border',
      ].join(' ')}
    >
      {icon && (
        <span className="material-symbols-outlined absolute top-3 right-3 text-xl text-on-surface-variant">
          {icon}
        </span>
      )}
      <p className="text-xs uppercase tracking-wide text-on-surface-variant mt-1">{label}</p>
      <p className="text-3xl font-semibold text-ink font-serif mt-1">{value}</p>
      {trend && (
        <p
          className={[
            'text-sm mt-1',
            isPositiveTrend ? 'text-tertiary' : isNegativeTrend ? 'text-error' : 'text-on-surface-variant',
          ].join(' ')}
        >
          {trend}
        </p>
      )}
    </div>
  )
}
