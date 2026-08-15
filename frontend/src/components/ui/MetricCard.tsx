type Tone = 'positive' | 'attention' | 'neutral'

const TONE_COLORS: Record<Tone, string> = {
  positive: 'text-tertiary-container',
  attention: 'text-artsy-pink',
  neutral: 'text-outline',
}

interface Trend {
  icon: string
  text: string
  tone: Tone
}

interface MetricCardProps {
  label: string
  value: string | number
  icon?: string
  trend?: Trend
  /** Tints the value itself, as System Health does in the design. */
  valueTone?: Tone
}

export default function MetricCard({ label, value, icon, trend, valueTone }: MetricCardProps) {
  return (
    <div className="bg-linen p-6 rounded-lg border border-outline-variant/30 relative overflow-hidden group">
      {icon && (
        <div className="absolute top-0 right-0 p-4 opacity-10 group-hover:opacity-20 transition-opacity">
          <span className="material-symbols-outlined text-[48px]">{icon}</span>
        </div>
      )}
      <p className="font-label-caps text-label-caps text-outline mb-1">{label}</p>
      <p
        className={`font-headline-lg text-headline-lg ${
          valueTone ? TONE_COLORS[valueTone] : 'text-ink'
        }`}
      >
        {value}
      </p>
      {trend && (
        <div className={`mt-4 flex items-center gap-2 ${TONE_COLORS[trend.tone]}`}>
          <span className="material-symbols-outlined text-[16px]">{trend.icon}</span>
          <span className="font-body-md text-body-md">{trend.text}</span>
        </div>
      )}
    </div>
  )
}
