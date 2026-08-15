import { useEffect, useState, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import TopNav from '../components/layout/TopNav'
import KanbanColumn from '../components/ui/KanbanColumn'
import KanbanCard from '../components/ui/KanbanCard'
import { api, VideoSummary } from '../lib/api'

const KANBAN_COLS = [
  { name: 'Topics',        states: ['topic_proposed'],                                              hasGate: true  },
  { name: 'Writing',       states: ['topic_approved', 'scripting', 'fact_checking'],                hasGate: false },
  { name: 'Script Review', states: ['script_review', 'script_revising'],                            hasGate: true  },
  { name: 'Ready',         states: ['script_approved'],                                             hasGate: false },
  { name: 'Production',    states: ['voicing', 'voice_review', 'visualizing', 'rendering'],         hasGate: true  },
  { name: 'Render Review', states: ['render_review'],                                               hasGate: true  },
  { name: 'Published',     states: ['scheduled', 'publishing', 'published', 'takedown_requested', 'taken_down'], hasGate: false },
  { name: 'Failed',        states: ['failed'],                                                      hasGate: false },
]

const GATE_STATES = new Set(['topic_proposed', 'script_review', 'voice_review', 'render_review'])

const PALETTE = ['#E53E3E', '#DD6B20', '#38A169', '#3182CE', '#805AD5', '#D69E2E', '#00B5D8', '#D53F8C']

function channelColor(channelId: string): string {
  let hash = 0
  for (let i = 0; i < channelId.length; i++) hash = (hash * 31 + channelId.charCodeAt(i)) & 0xffffffff
  return PALETTE[Math.abs(hash) % PALETTE.length]
}

interface ChannelInfo {
  id: string
  name: string
  nicheKey: string
  color: string
}

export default function Kanban() {
  const navigate = useNavigate()
  const [videos, setVideos] = useState<VideoSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const fetchData = useCallback(async () => {
    try {
      const data = await api.videos()
      setVideos(data)
      setError(null)
    } catch (e) {
      setError('Failed to load board.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchData()
    const interval = setInterval(fetchData, 30_000)
    return () => clearInterval(interval)
  }, [fetchData])

  // Build channel legend from video list
  const channelMap = new Map<string, ChannelInfo>()
  for (const v of videos) {
    if (!channelMap.has(v.channel_id)) {
      channelMap.set(v.channel_id, {
        id: v.channel_id,
        name: v.channel_name,
        nicheKey: v.channel_id, // channel_id is the niche slug
        color: channelColor(v.channel_id),
      })
    }
  }
  const channels = Array.from(channelMap.values())

  // Group videos by state
  const byState: Record<string, VideoSummary[]> = {}
  for (const v of videos) {
    if (!byState[v.state]) byState[v.state] = []
    byState[v.state].push(v)
  }

  const activeCount = videos.filter(v => v.state !== 'published' && v.state !== 'failed').length
  const pendingGateCount = videos.filter(v => GATE_STATES.has(v.state)).length

  if (loading) {
    return (
      <div className="flex flex-col h-full">
        <TopNav title="Production Kanban" />
        <div className="flex-1 flex items-center justify-center text-on-surface-variant text-sm">
          Loading...
        </div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="flex flex-col h-full">
        <TopNav title="Production Kanban" />
        <div className="flex-1 flex items-center justify-center text-error text-sm">
          {error}
        </div>
      </div>
    )
  }

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <TopNav title="Production Kanban" />

      <div className="flex-1 overflow-auto px-6 py-4">
        {/* Summary line */}
        <p className="text-xs text-on-surface-variant mb-3">
          {activeCount} active {activeCount === 1 ? 'video' : 'videos'} &middot; {pendingGateCount} awaiting review
        </p>

        {/* Channel legend */}
        {channels.length > 0 && (
          <div className="flex flex-wrap gap-2 mb-5">
            {channels.map(ch => (
              <div
                key={ch.id}
                className="flex items-center gap-1.5 border-l-4 pl-2 pr-3 py-1 bg-surface rounded-r text-xs text-on-surface-variant"
                style={{ borderLeftColor: ch.color }}
              >
                <span className="font-medium text-on-surface">{ch.name}</span>
                <span className="text-on-surface-variant/60">{ch.nicheKey}</span>
              </div>
            ))}
          </div>
        )}

        {/* Kanban board */}
        <div className="flex gap-4 overflow-x-auto pb-4">
          {KANBAN_COLS.map(col => {
            const colVideos = col.states.flatMap(s => byState[s] ?? [])
            return (
              <KanbanColumn
                key={col.name}
                name={col.name}
                count={colVideos.length}
                hasGate={col.hasGate}
              >
                {colVideos.map(v => (
                  <KanbanCard
                    key={v.id}
                    id={v.id}
                    title={v.title}
                    channelName={v.channel_name}
                    state={v.state}
                    formKey={v.form_key}
                    platformAccounts={v.platform_accounts}
                    updatedAt={v.updated_at}
                    channelColor={channelColor(v.channel_id)}
                    onClick={() => navigate(`/workspace/${v.id}`)}
                  />
                ))}
              </KanbanColumn>
            )
          })}
        </div>
      </div>
    </div>
  )
}
