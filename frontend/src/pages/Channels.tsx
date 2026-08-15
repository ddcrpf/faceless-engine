import { useEffect, useState } from 'react'
import TopNav from '../components/layout/TopNav'
import ChannelCard from '../components/ui/ChannelCard'
import { api } from '../lib/api'
import type { Channel } from '../lib/api'

export default function Channels() {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [channels, setChannels] = useState<Channel[]>([])

  useEffect(() => {
    api.channels()
      .then(setChannels)
      .catch(err => setError(String(err)))
      .finally(() => setLoading(false))
  }, [])

  return (
    <>
      <TopNav title="Channels" />
      <div className="p-margin-page max-w-6xl mx-auto">
        <header className="mb-stack-lg">
          <h2 className="font-headline-lg text-headline-lg-mobile md:text-headline-lg text-ink font-medium tracking-tight">Active Channels</h2>
          <p className="font-body-lg text-body-lg text-on-surface-variant mt-2">
            Manage your autonomous creative pipelines.
          </p>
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
              <ChannelCard key={ch.id} channel={ch} />
            ))}
          </div>
        )}
      </div>
    </>
  )
}
