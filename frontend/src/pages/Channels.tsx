import { useEffect, useState } from 'react'
import TopNav from '../components/layout/TopNav'
import ChannelCard from '../components/ui/ChannelCard'
import ChannelWizard from '../components/channels/ChannelWizard'
import { api } from '../lib/api'
import type { Channel } from '../lib/api'

export default function Channels() {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [channels, setChannels] = useState<Channel[]>([])
  const [wizardOpen, setWizardOpen] = useState(false)

  const refresh = () => api.channels().then(setChannels)

  useEffect(() => {
    refresh()
      .catch(err => setError(String(err)))
      .finally(() => setLoading(false))
    const query = new URLSearchParams(window.location.search)
    if (query.get('youtube') === 'connected') {
      const saved = sessionStorage.getItem('faceless-channel-wizard:v1')
      if (saved) {
        const draft = JSON.parse(saved)
        sessionStorage.setItem(
          'faceless-channel-wizard:v1', JSON.stringify({ ...draft, step: 4 }),
        )
        setWizardOpen(true)
      }
      window.history.replaceState({}, '', '/channels')
    }
  }, [])

  return (
    <>
      <TopNav title="Channels" />
      <div className="p-margin-page max-w-6xl mx-auto">
        <header className="mb-stack-lg flex items-end justify-between gap-5">
          <div><h2 className="font-headline-lg text-headline-lg-mobile md:text-headline-lg text-ink font-medium tracking-tight">Publishing channels</h2>
          <p className="font-body-lg text-body-lg text-on-surface-variant mt-2">Connect accounts, clear launch checks, and control each pipeline.</p></div>
          <button onClick={() => setWizardOpen(true)} className="shrink-0 rounded-lg bg-primary px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-on-primary-fixed-variant">Create channel</button>
        </header>

        {loading && (
          <div className="flex items-center justify-center h-48 text-on-surface-variant text-sm">
            Loading...
          </div>
        )}

        {error && (
          <div className="p-4 text-error text-sm">{error}</div>
        )}

        {!loading && !error && channels.length === 0 && (
          <div className="rounded-xl bg-linen border-[0.5px] border-artsy-pink/30 px-6 py-12 text-center text-on-surface-variant text-sm">
            No channels configured
          </div>
        )}

        {!loading && !error && channels.length > 0 && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-gutter">
            {channels.map(ch => (
              <ChannelCard key={ch.id} channel={ch}
                onSetup={() => {
                  sessionStorage.setItem('faceless-channel-wizard:v1', JSON.stringify({
                    ...ch, step: 3, channelId: ch.id,
                  }))
                  setWizardOpen(true)
                }}
                onPause={() => api.pauseChannel(ch.id).then(refresh).catch(err => setError(String(err)))}
                onResume={() => api.resumeChannel(ch.id).then(refresh).catch(err => setError(String(err)))}
                onArchive={() => api.archiveChannel(ch.id).then(refresh).catch(err => setError(String(err)))}
              />
            ))}
          </div>
        )}
        {wizardOpen && <ChannelWizard onClose={() => setWizardOpen(false)} onActivated={() => {
          setWizardOpen(false); refresh()
        }} />}
      </div>
    </>
  )
}
