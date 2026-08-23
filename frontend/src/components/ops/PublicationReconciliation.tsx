import { useCallback, useEffect, useState } from 'react'
import { api } from '../../lib/api'
import type { PublicationReconciliationItem } from '../../lib/api'

const CONFIRMATION = 'AUTHORIZE POSSIBLE DUPLICATE'

function safeReason(reason: string | null, platform: string): string {
  return (reason ?? `${platform}.outcome_unknown`).replace(/_/g, ' ').replace(`${platform}.`, '')
}

function age(startedAt: string | null): string {
  if (!startedAt) return 'Start time unavailable'
  const hours = Math.max(0, Math.floor((Date.now() - new Date(startedAt).getTime()) / 3_600_000))
  return hours < 24 ? `${hours}h old` : `${Math.floor(hours / 24)}d old`
}

function ActionPanel({ item, onComplete }: {
  item: PublicationReconciliationItem
  onComplete: () => Promise<void>
}) {
  const [mode, setMode] = useState<'verify' | 'risk' | 'abandon' | null>(null)
  const [videoId, setVideoId] = useState('')
  const [accountId, setAccountId] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function act(action: () => Promise<unknown>) {
    setSubmitting(true)
    setError(null)
    try {
      await action()
      await onComplete()
    } catch (caught) {
      setError(String(caught))
      await onComplete()
    } finally {
      setSubmitting(false)
    }
  }

  const neutralButton = 'rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2 text-xs font-semibold text-ink hover:border-primary/40 disabled:opacity-50'
  const riskButton = 'rounded-lg border border-error/25 bg-error-container/35 px-3 py-2 text-xs font-semibold text-on-error-container hover:bg-error-container/55 disabled:opacity-50'
  const field = 'w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2 text-sm text-ink focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/15'

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <button className={neutralButton} disabled={submitting} onClick={() => act(
          () => api.reconcilePublication(item.id),
        )}>Check {item.platform === 'youtube' ? 'YouTube' : 'Instagram'} again</button>
        <button className={neutralButton} disabled={submitting} onClick={() => setMode('verify')}>
          Verify external video
        </button>
        <button className={riskButton} disabled={submitting} onClick={() => setMode('risk')}>
          Authorize risk retry
        </button>
        <button className={riskButton} disabled={submitting} onClick={() => setMode('abandon')}>
          Abandon
        </button>
      </div>

      {mode === 'verify' && (
        <div className="grid gap-2 rounded-lg bg-surface-container-low p-3 sm:grid-cols-[1fr_auto]">
          <label className="text-xs font-semibold text-on-surface-variant">
            {item.platform === 'youtube' ? 'YouTube video ID' : 'Instagram media ID'}
            <input className={`${field} mt-1`} value={videoId} onChange={event => setVideoId(event.target.value)} />
          </label>
          <button className={`${neutralButton} self-end`} disabled={!videoId.trim() || submitting} onClick={() => act(
            () => api.resolvePublicationFound(item.id, videoId.trim()),
          )}>Verify exact marker</button>
        </div>
      )}

      {mode === 'risk' && (
        <div className="space-y-3 rounded-lg border border-error/20 bg-error-container/20 p-4">
          <p className="text-xs leading-5 text-on-error-container">
            The platform cannot prove the first upload is absent. Retrying may create a duplicate post.
          </p>
          <label className="block text-xs font-semibold text-on-surface-variant">
            Verified account ID
            <input aria-label="Verified account ID" className={`${field} mt-1`} value={accountId} onChange={event => setAccountId(event.target.value)} />
          </label>
          <label className="block text-xs font-semibold text-on-surface-variant">
            Confirmation phrase
            <input aria-label="Confirmation phrase" className={`${field} mt-1 font-mono`} value={confirmation} onChange={event => setConfirmation(event.target.value)} placeholder={CONFIRMATION} />
          </label>
          <label className="block text-xs font-semibold text-on-surface-variant">
            Reason for retry
            <textarea aria-label="Reason for retry" className={`${field} mt-1 min-h-20`} value={note} onChange={event => setNote(event.target.value)} />
          </label>
          <button className={riskButton} disabled={
            submitting || accountId !== item.account_id || confirmation !== CONFIRMATION || !note.trim()
          } onClick={() => act(() => api.retryPublicationWithRisk(item.id, {
            confirmed_account_id: accountId, confirmation, note: note.trim(),
          }))}>Authorize possible duplicate</button>
        </div>
      )}

      {mode === 'abandon' && (
        <div className="grid gap-2 rounded-lg bg-surface-container-low p-3 sm:grid-cols-[1fr_auto]">
          <label className="text-xs font-semibold text-on-surface-variant">
            Reason for abandoning this publication
            <textarea className={`${field} mt-1 min-h-16`} value={note} onChange={event => setNote(event.target.value)} />
          </label>
          <button className={`${riskButton} self-end`} disabled={!note.trim() || submitting} onClick={() => act(
            () => api.abandonPublication(item.id, note.trim()),
          )}>Confirm abandon</button>
        </div>
      )}
      {error && <p role="alert" className="text-xs text-error">{error}</p>}
    </div>
  )
}

export default function PublicationReconciliation() {
  const [items, setItems] = useState<PublicationReconciliationItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setItems(await api.publicationReconciliation())
      setError(null)
    } catch (caught) {
      setError(String(caught))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  if (loading) return <div className="rounded-xl border border-outline-variant/40 bg-linen p-5 text-sm text-on-surface-variant">Checking publication evidence...</div>
  if (error) return <div role="alert" className="rounded-xl border border-error/30 bg-error-container/30 p-5 text-sm text-on-error-container">Could not load publication reconciliation: {error}</div>

  return (
    <section aria-labelledby="publication-reconciliation-title" className="space-y-4">
      <div className="flex items-end justify-between border-b border-outline-variant/40 pb-2">
        <div>
          <p className="font-label-caps text-label-caps uppercase text-primary">Distribution control</p>
          <h3 id="publication-reconciliation-title" className="font-headline-md text-headline-md text-ink">Publication reconciliation</h3>
        </div>
        <span className="font-mono text-xs text-on-surface-variant">{items.length} unresolved</span>
      </div>
      {items.length === 0 ? (
        <div className="rounded-xl border border-tertiary/20 bg-tertiary-fixed/20 px-5 py-6 text-sm text-on-tertiary-fixed-variant">
          No publication incidents need review.
        </div>
      ) : items.map(item => (
        <article key={item.id} className="overflow-hidden rounded-xl border border-outline-variant/50 bg-linen shadow-sm">
          <div className="p-5">
            <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
              <div>
                <p className="text-xs font-semibold text-primary">{item.channel_name} / {item.platform === 'youtube' ? 'YouTube' : 'Instagram'}</p>
                <h4 className="mt-1 font-serif text-xl font-medium text-ink">{item.title}</h4>
                <p className="mt-1 text-xs text-error">{safeReason(item.safe_reason, item.platform)}</p>
              </div>
              <span className="rounded-full bg-error-container/45 px-3 py-1 text-xs font-semibold text-on-error-container">Needs proof</span>
            </div>
            <div className="my-4 grid grid-cols-2 gap-px overflow-hidden rounded-lg bg-outline-variant/50 sm:grid-cols-4">
              {[
                ['Account', item.account_handle || item.account_id || 'Unavailable'],
                ['Marker', `...${item.marker_suffix}`],
                ['Age', age(item.upload_started_at)],
                ['History', `${item.attempt_count} attempts`],
              ].map(([label, value]) => (
                <div key={label} className="bg-surface-container-lowest px-3 py-2.5">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-outline">{label}</p>
                  <p className="mt-0.5 truncate font-mono text-xs text-ink">{value}</p>
                </div>
              ))}
            </div>
            <ActionPanel item={item} onComplete={load} />
          </div>
        </article>
      ))}
    </section>
  )
}
