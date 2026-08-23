import type { ReactNode } from 'react'
import { cn } from '../../lib/utils'

export type SegmentOption<T extends string> = { value: T; label: string; icon?: ReactNode }

export function SegmentedControl<T extends string>({ options, value, onChange, label, size = 'md', className }: { options: SegmentOption<T>[]; value: T; onChange: (value: T) => void; label: string; size?: 'sm' | 'md'; className?: string }) {
  return <div role="group" aria-label={label} className={cn('key-rail inline-flex flex-wrap items-center gap-1 rounded-[3px] p-1', className)}>{options.map(option => { const active = option.value === value; return <button key={option.value} type="button" aria-pressed={active} onClick={() => onChange(option.value)} className={cn('technical inline-flex items-center gap-1.5 rounded-[2px] outline-none focus-visible:ring-2 focus-visible:ring-accent/50', size === 'sm' ? 'px-2.5 py-1 text-[11px]' : 'px-3 py-1.5', active ? 'key-cap-down text-foreground' : 'key-cap text-muted-foreground hover:text-foreground')}>{option.icon ? <span aria-hidden className="flex items-center">{option.icon}</span> : null}{option.label}</button> })}</div>
}

export function SegmentedField<T extends string>({ label, ...rest }: Parameters<typeof SegmentedControl<T>>[0]) {
  return <div><p className="technical text-muted-foreground">{label}</p><div className="mt-3"><SegmentedControl label={label} {...rest} /></div></div>
}
