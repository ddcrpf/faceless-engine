import { useEffect, useState, type ReactNode } from 'react'
import { CircleDashed, Inbox, KeyRound, RefreshCw, SearchX, ShieldOff, TriangleAlert, WifiOff } from 'lucide-react'
import { ApiError } from '../../lib/api'
import { cn } from '../../lib/utils'

export function Section({ title, icon, aside, children, className }: {
  title: string
  icon?: ReactNode
  aside?: ReactNode
  children: ReactNode
  className?: string
}) {
  return <section className={cn('hairline-t px-5 py-8 lg:px-8 lg:py-10', className)}>
    <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2"><h2 className="technical flex items-center gap-2 text-muted-foreground">{icon}<span>{title}</span></h2>{aside}</div>
    <div className="mt-6">{children}</div>
  </section>
}

export function SkeletonRows({ rows = 3 }: { rows?: number }) {
  return <div className="space-y-3" aria-busy="true" aria-live="polite">{Array.from({ length: rows }).map((_, index) => <div key={index} className="hairline-b pb-4"><div className="h-3 w-24 animate-pulse bg-elevated" /><div className="mt-3 h-5 w-2/3 animate-pulse bg-elevated/70" /></div>)}<span className="sr-only">Loading</span></div>
}

export function EmptyState({ headline, body, action }: { headline: string; body: string; action?: ReactNode }) {
  return <div className="max-w-xl py-6"><Inbox aria-hidden size={18} className="text-muted-foreground/60" /><p className="display mt-3 text-2xl text-foreground lg:text-3xl">{headline}</p><p className="mt-3 text-sm text-muted-foreground">{body}</p>{action ? <div className="mt-6">{action}</div> : null}</div>
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const apiError = error instanceof ApiError ? error : null
  const framed = (title: string, body: string, icon: ReactNode, withRetry = false) => <div className="signal-strip border-l-signal-blocked py-1"><p className="technical flex items-center gap-2 text-signal-blocked"><span aria-hidden>{icon}</span><span>{title}</span></p><p className="mt-2 max-w-lg text-sm text-muted-foreground">{body}</p>{withRetry && onRetry ? <button type="button" onClick={onRetry} className="mt-4"><span className="technical key-cap inline-flex items-center gap-2 rounded-[3px] px-3 py-1.5 text-foreground"><RefreshCw aria-hidden size={13} />Retry</span></button> : null}</div>
  if (apiError?.status === 403) return framed('Permission denied', 'Your account is not a member of this project. Ask an existing owner to send an invitation.', <ShieldOff size={13} />)
  if (apiError?.status === 401) return framed('Session ended', 'Your session is no longer valid. Sign in again to continue; nothing was submitted.', <KeyRound size={13} />)
  if (apiError?.status === 404) return framed('Not found', 'This record does not exist, or it was removed. Nothing is shown rather than a stale value.', <SearchX size={13} />)
  if (!apiError) return framed('No connection', 'The server could not be reached. Values stay hidden until the request succeeds.', <WifiOff size={13} />, true)
  return framed(`Request failed · ${apiError.status}`, apiError.message, <TriangleAlert size={13} />, Boolean(onRetry))
}

export function AwaitingContract({ what, endpointNote }: { what: string; endpointNote?: string }) {
  return <div className="hairline-t hairline-b py-5"><p className="technical flex items-center gap-2 text-muted-foreground"><CircleDashed aria-hidden size={13} /><span>Not available from API</span></p><p className="mt-2 max-w-lg text-sm text-muted-foreground">{what} has no Phase-1 backend contract yet, so no value is shown here.</p>{endpointNote ? <p className="technical mt-3 text-accent">{endpointNote}</p> : null}</div>
}

export function ActionButton({ children, icon, onClick, variant = 'ghost', type = 'button', disabled, className }: {
  children: ReactNode
  icon?: ReactNode
  onClick?: () => void
  variant?: 'primary' | 'ghost'
  type?: 'button' | 'submit'
  disabled?: boolean
  className?: string
}) {
  return <button type={type} onClick={onClick} disabled={disabled} className={cn('technical key-cap inline-flex items-center gap-2 rounded-[3px] px-4 py-2 outline-none focus-visible:ring-2 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-50', variant === 'primary' ? 'key-cap-primary hover:brightness-110' : 'text-foreground', className)}>{icon ? <span aria-hidden className="flex items-center">{icon}</span> : null}{children}</button>
}

function useIsOnline() {
  const [online, setOnline] = useState(true)
  useEffect(() => { setOnline(navigator.onLine); const up = () => setOnline(true); const down = () => setOnline(false); window.addEventListener('online', up); window.addEventListener('offline', down); return () => { window.removeEventListener('online', up); window.removeEventListener('offline', down) } }, [])
  return online
}

export function OfflineNotice() {
  const online = useIsOnline()
  if (online) return null
  return <div role="status" className="border-b border-signal-blocked/40 bg-signal-blocked/10 px-5 py-2"><span className="technical inline-flex items-center gap-1.5 text-signal-blocked"><WifiOff aria-hidden size={13} />Offline</span><span className="ml-3 text-xs text-muted-foreground">This device has no connection. Nothing is sent and no value on screen is being refreshed.</span></div>
}
