import { FormEvent, useEffect, useMemo, useState } from 'react'
import { api, credentialsUnreadable } from '../../lib/api'
import type { ChannelCreateRequest, ChannelDetail, InstagramCredentialImportRequest, YouTubeCredentialImportRequest } from '../../lib/api'
import CredentialStatus from './CredentialStatus'
import PreflightChecklist from './PreflightChecklist'

const STORE_KEY = 'faceless-channel-wizard:v1'
const STEPS = ['Identity', 'Creative config', 'Cadence', 'Connect', 'Verify', 'Preflight', 'Activate']

type Draft = ChannelCreateRequest & { step: number; channelId?: string }
const initialDraft: Draft = {
  step: 0, id: '', display_name: '', niche_key: 'history-animation', timezone: 'UTC',
  weekly_target: 7, cadence: {}, monthly_budget_cents: null, enabled_platforms: ['youtube'],
}

function restoreDraft(): Draft {
  try {
    const saved = sessionStorage.getItem(STORE_KEY)
    return saved ? { ...initialDraft, ...JSON.parse(saved) } : initialDraft
  } catch {
    return initialDraft
  }
}

export default function ChannelWizard({ onClose, onActivated }: {
  onClose: () => void
  onActivated: () => void
}) {
  const [draft, setDraft] = useState<Draft>(restoreDraft)
  const [detail, setDetail] = useState<ChannelDetail | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [connection, setConnection] = useState<YouTubeCredentialImportRequest>({
    client_id: '', client_secret: '', refresh_token: '', project_id: '',
    account_id: '', account_handle: '',
  })
  const [instagramConnection, setInstagramConnection] = useState<InstagramCredentialImportRequest>({
    access_token: '', account_id: '', account_handle: '', expires_at: '',
  })

  useEffect(() => {
    sessionStorage.setItem(STORE_KEY, JSON.stringify(draft))
  }, [draft])
  useEffect(() => {
    if (draft.channelId && draft.step >= 3) api.channel(draft.channelId).then(setDetail).catch(() => undefined)
  }, [draft.channelId, draft.step])

  // detail.credentials has no "youtube" key under the degraded
  // ({available: false}) shape -- `?.youtube` on that shape silently
  // yields undefined, which reads exactly like "no credential ever
  // configured". Narrow the shape explicitly so the two don't collapse.
  const credentialsAreUnreadable = !!detail && credentialsUnreadable(detail.credentials)
  const platform = draft.enabled_platforms[0]
  const credential = detail && !credentialsUnreadable(detail.credentials)
    ? (platform === 'instagram' ? detail.credentials.instagram : detail.credentials.youtube) ?? null
    : null
  const blockers = useMemo(
    () => detail?.preflight.filter(problem => problem.severity === 'error') || [],
    [detail],
  )
  const update = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft(current => ({ ...current, [key]: value }))

  async function run(action: () => Promise<void>) {
    setBusy(true); setError(null)
    try { await action() } catch (reason) { setError(String(reason)) } finally { setBusy(false) }
  }

  async function next() {
    await run(async () => {
      if (draft.step === 0) {
        const channel = await api.createChannel({
          id: draft.id, display_name: draft.display_name, niche_key: draft.niche_key,
          timezone: draft.timezone, weekly_target: draft.weekly_target,
          cadence: draft.cadence, monthly_budget_cents: draft.monthly_budget_cents,
          enabled_platforms: draft.enabled_platforms,
        })
        setDraft(current => ({ ...current, channelId: channel.id, id: channel.id, step: 1 }))
      } else if (draft.step === 2 && draft.channelId) {
        await api.updateChannel(draft.channelId, {
          timezone: draft.timezone, weekly_target: draft.weekly_target,
          cadence: draft.cadence, monthly_budget_cents: draft.monthly_budget_cents,
        })
        setDraft(current => ({ ...current, step: 3 }))
      } else {
        setDraft(current => ({ ...current, step: Math.min(6, current.step + 1) }))
      }
    })
  }

  async function importCredential(event: FormEvent) {
    event.preventDefault()
    if (!draft.channelId) return
    await run(async () => {
      if (platform === 'instagram') {
        await api.importInstagram(draft.channelId!, instagramConnection)
        setInstagramConnection({ access_token: '', account_id: '', account_handle: '', expires_at: '' })
      } else {
        await api.importYouTube(draft.channelId!, connection)
        setConnection({ client_id: '', client_secret: '', refresh_token: '', project_id: '', account_id: '', account_handle: '' })
      }
      const channel = await api.channel(draft.channelId!)
      setDetail(channel); setDraft(current => ({ ...current, step: 4 }))
    })
  }

  async function beginOAuth() {
    if (!draft.channelId) return
    await run(async () => {
      const result = await api.startYouTubeOAuth(draft.channelId!, {
        client_id: connection.client_id,
        client_secret: connection.client_secret,
        project_id: connection.project_id,
      })
      setConnection(current => ({ ...current, client_secret: '', refresh_token: '' }))
      window.location.assign(result.authorization_url)
    })
  }

  async function verify() {
    if (!draft.channelId) return
    await run(async () => {
      if (platform === 'instagram') await api.verifyInstagram(draft.channelId!)
      else await api.verifyYouTube(draft.channelId!)
      setDetail(await api.channel(draft.channelId!))
      setDraft(current => ({ ...current, step: 5 }))
    })
  }

  async function revoke() {
    if (!draft.channelId) return
    await run(async () => {
      if (platform === 'instagram') await api.revokeInstagram(draft.channelId!)
      else await api.revokeYouTube(draft.channelId!)
      setDetail(await api.channel(draft.channelId!))
      setDraft(current => ({ ...current, step: 3 }))
    })
  }

  async function refreshPreflight() {
    if (!draft.channelId) return
    await run(async () => {
      setDetail(await api.channel(draft.channelId!))
      setDraft(current => ({ ...current, step: 6 }))
    })
  }

  async function activate() {
    if (!draft.channelId || !confirmed) return
    await run(async () => {
      await api.activateChannel(draft.channelId!)
      sessionStorage.removeItem(STORE_KEY)
      onActivated()
    })
  }

  const input = 'w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2.5 text-sm text-ink outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/15'
  return (
    <div className="fixed inset-0 z-50 overflow-y-auto bg-ink/35 p-4 backdrop-blur-sm" role="dialog" aria-modal="true" aria-label="Create channel">
      <div className="mx-auto my-4 grid min-h-[640px] max-w-5xl overflow-hidden rounded-2xl bg-surface-container-lowest shadow-2xl md:grid-cols-[240px_1fr]">
        <aside className="bg-charcoal p-6 text-white">
          <p className="font-label-caps text-label-caps text-primary-fixed-dim">Launch rail</p>
          <h2 className="mt-3 font-serif text-3xl leading-tight">One channel, cleared for takeoff.</h2>
          <ol className="mt-10 space-y-1">
            {STEPS.map((label, index) => (
              <li key={label} className={`flex items-center gap-3 rounded-lg px-2 py-2 text-sm ${index === draft.step ? 'bg-white/10 text-white' : index < draft.step ? 'text-tertiary-fixed' : 'text-white/45'}`}>
                <span className={`grid h-6 w-6 place-items-center rounded-full border text-[11px] ${index <= draft.step ? 'border-primary-fixed-dim' : 'border-white/20'}`}>
                  {index < draft.step ? '✓' : index + 1}
                </span>{label}
              </li>
            ))}
          </ol>
        </aside>

        <main className="flex min-w-0 flex-col p-6 md:p-10">
          <div className="flex items-start justify-between gap-4">
            <div>
              <p className="font-label-caps text-label-caps text-primary">Step {draft.step + 1} of 7</p>
              <h3 className="mt-2 font-serif text-3xl text-ink">{STEPS[draft.step]}</h3>
            </div>
            <button onClick={onClose} className="rounded-lg p-2 text-on-surface-variant hover:bg-surface-container" aria-label="Close setup">✕</button>
          </div>

          <div className="mt-8 flex-1">
            {draft.step === 0 && <div className="grid gap-5">
              <label className="text-sm font-medium text-ink">Channel name<input className={`${input} mt-2`} value={draft.display_name} onChange={e => update('display_name', e.target.value)} /></label>
              <label className="text-sm font-medium text-ink">Channel ID<input className={`${input} mt-2`} value={draft.id} onChange={e => update('id', e.target.value)} placeholder="history-animated-en" /></label>
              <label className="text-sm font-medium text-ink">Creative system<select className={`${input} mt-2`} value={draft.niche_key} onChange={e => update('niche_key', e.target.value)}><option value="history-animation">History animation</option><option value="science-discovery">Science discovery</option></select></label>
              <label className="text-sm font-medium text-ink">Publishing platform<select className={`${input} mt-2`} value={platform} onChange={e => update('enabled_platforms', [e.target.value as 'instagram' | 'youtube'])}><option value="youtube">YouTube</option><option value="instagram">Instagram</option></select></label>
            </div>}

            {draft.step === 1 && <div className="rounded-xl border border-tertiary/25 bg-tertiary-fixed/20 p-5">
              <p className="font-medium text-on-tertiary-fixed-variant">Creative configuration validated</p>
              <p className="mt-2 text-sm text-on-surface-variant">The prompts, formats, voice, renderer, and review gates for <strong>{draft.niche_key}</strong> loaded successfully.</p>
            </div>}

            {draft.step === 2 && <div className="grid gap-5 sm:grid-cols-2">
              <label className="text-sm font-medium text-ink">Timezone<input className={`${input} mt-2`} value={draft.timezone} onChange={e => update('timezone', e.target.value)} /></label>
              <label className="text-sm font-medium text-ink">Videos per week<input type="number" min="1" max="100" className={`${input} mt-2`} value={draft.weekly_target} onChange={e => update('weekly_target', Number(e.target.value))} /></label>
              <label className="text-sm font-medium text-ink sm:col-span-2">Monthly budget (cents)<input type="number" min="0" className={`${input} mt-2`} value={draft.monthly_budget_cents ?? ''} onChange={e => update('monthly_budget_cents', e.target.value ? Number(e.target.value) : null)} /></label>
            </div>}

            {draft.step === 3 && platform === 'instagram' && <form onSubmit={importCredential} className="space-y-4"><p className="text-sm text-on-surface-variant">Import the long-lived token for the exact Instagram Business account this pipeline may publish to.</p><div className="grid gap-4 sm:grid-cols-2"><label className="text-sm font-medium text-ink">Account ID<input className={`${input} mt-1.5`} value={instagramConnection.account_id} onChange={e => setInstagramConnection(value => ({ ...value, account_id: e.target.value }))} /></label><label className="text-sm font-medium text-ink">Account handle<input className={`${input} mt-1.5`} value={instagramConnection.account_handle} onChange={e => setInstagramConnection(value => ({ ...value, account_handle: e.target.value }))} /></label><label className="text-sm font-medium text-ink">Token expiry<input type="datetime-local" className={`${input} mt-1.5`} value={instagramConnection.expires_at} onChange={e => setInstagramConnection(value => ({ ...value, expires_at: e.target.value }))} /></label><label className="text-sm font-medium text-ink">Access token<input type="password" className={`${input} mt-1.5`} value={instagramConnection.access_token} onChange={e => setInstagramConnection(value => ({ ...value, access_token: e.target.value }))} /></label></div><button disabled={busy || !instagramConnection.access_token || !instagramConnection.account_id || !instagramConnection.expires_at} className="rounded-lg bg-primary px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50">Import Instagram access</button></form>}
            {draft.step === 3 && platform === 'youtube' && <form onSubmit={importCredential} className="space-y-4">
              <p className="text-sm text-on-surface-variant">Connect the exact Google project and YouTube channel this pipeline may publish to.</p>
              <div className="grid gap-4 sm:grid-cols-2">
                {(['client_id', 'project_id', 'account_id', 'account_handle'] as const).map(key => <label key={key} className="text-sm font-medium text-ink">{key.replace(/_/g, ' ')}<input className={`${input} mt-1.5`} value={connection[key]} onChange={e => setConnection(v => ({ ...v, [key]: e.target.value }))} /></label>)}
                <label className="text-sm font-medium text-ink">Client secret<input type="password" className={`${input} mt-1.5`} value={connection.client_secret} onChange={e => setConnection(v => ({ ...v, client_secret: e.target.value }))} /></label>
                <label className="text-sm font-medium text-ink">Refresh token<input type="password" className={`${input} mt-1.5`} value={connection.refresh_token} onChange={e => setConnection(v => ({ ...v, refresh_token: e.target.value }))} /></label>
              </div>
              <div className="flex flex-wrap gap-3"><button disabled={busy} className="rounded-lg bg-primary px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50">Import existing access</button><button type="button" onClick={beginOAuth} disabled={busy || !connection.client_id || !connection.client_secret || !connection.project_id} className="rounded-lg border border-primary px-4 py-2.5 text-sm font-semibold text-primary disabled:opacity-40">Connect with Google</button></div>
            </form>}

            {draft.step === 4 && <div className="space-y-5"><CredentialStatus credential={credential} unreadable={credentialsAreUnreadable} /><div className="flex gap-3"><button onClick={verify} disabled={busy || !credential} className="rounded-lg bg-primary px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-40">Verify this identity</button>{credential && <button onClick={revoke} disabled={busy} className="rounded-lg border border-outline-variant px-4 py-2.5 text-sm font-semibold text-on-surface-variant">Revoke and reconnect</button>}</div></div>}
            {draft.step === 5 && <div className="space-y-5"><PreflightChecklist problems={detail?.preflight || []} /><button onClick={refreshPreflight} disabled={busy} className="rounded-lg bg-primary px-4 py-2.5 text-sm font-semibold text-white">Run launch checks</button></div>}
            {draft.step === 6 && <div className="space-y-5"><CredentialStatus credential={credential} unreadable={credentialsAreUnreadable} /><PreflightChecklist problems={detail?.preflight || []} /><label className="flex items-start gap-3 rounded-xl border border-outline-variant p-4 text-sm text-ink"><input type="checkbox" className="mt-0.5" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} /><span>I confirm this pipeline may publish to <strong>{credential?.account_handle || credential?.account_id || 'the verified account'}</strong>.</span></label><button onClick={activate} disabled={busy || blockers.length > 0 || !confirmed || !credential?.verified_at} className="rounded-lg bg-tertiary px-5 py-3 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-35">Activate channel</button></div>}
          </div>

          {error && <div role="alert" className="mt-5 rounded-lg bg-error-container px-3 py-2 text-sm text-on-error-container">{error}</div>}
          {draft.step < 3 && <div className="mt-8 flex justify-end"><button onClick={next} disabled={busy || (draft.step === 0 && (!draft.id || !draft.display_name))} className="rounded-lg bg-primary px-5 py-2.5 text-sm font-semibold text-white disabled:opacity-40">{draft.step === 2 ? 'Save cadence' : 'Continue'}</button></div>}
        </main>
      </div>
    </div>
  )
}
