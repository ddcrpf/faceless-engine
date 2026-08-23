import { cn } from '../../lib/utils'

export type SignalKind = 'approval' | 'spend' | 'publish' | 'blocked'

const signals: Record<SignalKind, { label: string; tone: string }> = {
  approval: { label: 'Needs approval', tone: 'text-signal-approval' },
  spend: { label: 'Will spend money', tone: 'text-signal-spend' },
  publish: { label: 'Will publish publicly', tone: 'text-signal-publish' },
  blocked: { label: 'Blocked', tone: 'text-signal-blocked' },
}

export function Signal({ kind, detail, className }: { kind: SignalKind; detail?: string; className?: string }) {
  const signal = signals[kind]
  return <span className={cn('signal-strip inline-flex flex-col', signal.tone, className)}><span className="technical">{signal.label}</span>{detail ? <span className="text-xs normal-case text-muted-foreground">{detail}</span> : null}</span>
}

export function SignalRow({ signals: entries, className }: { signals: { kind: SignalKind; detail?: string }[]; className?: string }) {
  if (entries.length === 0) return null
  return <div className={cn('flex flex-wrap gap-x-8 gap-y-3', className)}>{entries.map(signal => <Signal key={signal.kind} {...signal} />)}</div>
}
