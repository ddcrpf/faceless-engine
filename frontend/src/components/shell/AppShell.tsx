import type { ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'
import { PlatformIcon } from '../brand/PlatformIcon'
import { cn } from '../../lib/utils'
import { OfflineNotice } from './States'

export interface ShellNavItem {
  key: string
  label: string
  icon?: ReactNode
  hint?: string
  active?: boolean
  disabled?: boolean
  onSelect?: () => void
}

export function AppShell({ slate, nav, children, inspector }: { slate: ReactNode; nav?: ShellNavItem[]; children: ReactNode; inspector?: ReactNode }) {
  return <div className="grain min-h-screen bg-background"><OfflineNotice /><div className="hairline-b">{slate}</div><div className="flex min-h-[calc(100vh-7rem)] flex-col lg:flex-row">{nav?.length ? <nav aria-label="Workspace" className="hairline-b shrink-0 overflow-x-auto lg:hairline-r lg:w-60 lg:border-b-0"><ul className="flex lg:flex-col lg:py-4">{nav.map(item => <li key={item.key} className="shrink-0"><button type="button" onClick={item.onSelect} disabled={item.disabled} aria-current={item.active ? 'page' : undefined} className={cn('group flex w-full items-baseline justify-between gap-3 px-5 py-3 text-left text-sm transition-colors duration-200 hover:bg-elevated/60 disabled:cursor-not-allowed disabled:hover:bg-transparent', item.active ? 'bg-elevated/70 text-foreground lg:border-l-2 lg:border-l-accent lg:pl-[1.125rem]' : 'text-muted-foreground', item.disabled && 'text-muted-foreground/45')}><span className="flex items-center gap-2.5 whitespace-nowrap">{item.icon ? <span aria-hidden className={cn('flex shrink-0 items-center', item.active ? 'text-accent' : 'text-muted-foreground/70')}>{item.icon}</span> : null}<span>{item.label}</span></span>{item.hint ? <span className="technical hidden lg:inline">{item.hint}</span> : <ChevronRight aria-hidden size={13} className={cn('hidden shrink-0 transition-opacity lg:block', item.active ? 'text-accent opacity-100' : 'opacity-0 group-hover:opacity-60')} />}</button></li>)}</ul></nav> : null}<main className="min-w-0 flex-1">{children}</main>{inspector ? <aside aria-label="Inspector" className="hairline-t shrink-0 bg-surface/40 lg:w-80 lg:border-t-0 lg:border-l lg:border-l-hairline">{inspector}</aside> : null}</div></div>
}

export function Slate({ projectName, accountHandle, platform, meta, actions }: { projectName: string; accountHandle?: string; platform?: string; meta?: ReactNode; actions?: ReactNode }) {
  return <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-4 px-5 py-4 lg:px-8"><div className="min-w-0"><div className="technical flex items-center gap-1.5 text-muted-foreground">{platform ? <PlatformIcon platform={platform} size={14} /> : null}<span>{platform ? `${platform} project` : 'Faceless Engine'}</span></div><div className="mt-1 flex flex-wrap items-baseline gap-x-3"><span className="display truncate text-2xl text-foreground lg:text-3xl">{projectName}</span>{accountHandle ? <span className="technical text-accent">{accountHandle}</span> : null}</div>{meta ? <div className="mt-2">{meta}</div> : null}</div>{actions ? <div className="flex items-center gap-3">{actions}</div> : null}</div>
}
