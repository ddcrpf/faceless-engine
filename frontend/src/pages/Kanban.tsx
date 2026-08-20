import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import TopNav from '../components/layout/TopNav'
import KanbanCard from '../components/ui/KanbanCard'
import KanbanColumn from '../components/ui/KanbanColumn'
import { api, VideoSummary } from '../lib/api'
import { usePipelineShape } from '../lib/pipelineShape'

const PALETTE = ['#E53E3E', '#DD6B20', '#38A169', '#3182CE', '#805AD5', '#D69E2E', '#00B5D8', '#D53F8C']

function channelColor(channelId: string): string {
  let hash = 0
  for (let i = 0; i < channelId.length; i++) hash = (hash * 31 + channelId.charCodeAt(i)) & 0xffffffff
  return PALETTE[Math.abs(hash) % PALETTE.length]
}

export default function Kanban() {
  const navigate = useNavigate()
  const [videos, setVideos] = useState<VideoSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const { shape, loading: shapeLoading } = usePipelineShape()
  const fetchData = useCallback(async () => {
    try {
      setVideos(await api.videos())
      setError(null)
    } catch {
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
  if (loading || shapeLoading) return <div className="flex flex-col h-full"><TopNav title="Production Kanban" /><div className="flex-1 flex items-center justify-center text-on-surface-variant text-sm">Loading...</div></div>
  if (error) return <div className="flex flex-col h-full"><TopNav title="Production Kanban" /><div className="flex-1 flex items-center justify-center text-error text-sm">{error}</div></div>
  const byState: Record<string, VideoSummary[]> = {}
  for (const video of videos) (byState[video.state] ??= []).push(video)
  const active = videos.filter(video => video.health !== 'waiting').length
  const waiting = videos.filter(video => video.health === 'waiting').length
  return <div className="flex flex-col h-full overflow-hidden"><TopNav title="Production Kanban" /><div className="flex-1 overflow-auto px-6 py-4"><p className="text-xs text-on-surface-variant mb-3">{active} active videos · {waiting} awaiting review</p><div className="flex gap-4 overflow-x-auto pb-4">{shape?.phases.map(phase => {
    const phaseVideos = phase.states.flatMap(state => byState[state] ?? [])
    return <KanbanColumn key={phase.key} name={phase.label} count={phaseVideos.length} hasGate={phase.states.some(state => state in shape.gates)}>{phaseVideos.map(video => <KanbanCard key={video.id} id={video.id} title={video.title} channelName={video.channel_name} state={video.state} formKey={video.form_key} connectedPlatforms={video.connected_platforms} updatedAt={video.updated_at} channelColor={channelColor(video.channel_id)} onClick={() => navigate(`/workspace/${video.id}`)} />)}</KanbanColumn>
  })}</div></div></div>
}
