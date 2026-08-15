import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import TopNav from '../components/layout/TopNav'
import MetricCard from '../components/ui/MetricCard'
import StatusBadge from '../components/ui/StatusBadge'
import { api } from '../lib/api'
import type { VideoSummary, BoardCounts, FailedVideo } from '../lib/api'

const GATE_STATES = ['topic_proposed', 'script_review', 'voice_review', 'render_review']

function formatWaitingSince(updatedAt: string): string {
  const diff = Date.now() - new Date(updatedAt).getTime()
  const hours = Math.floor(diff / 3_600_000)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  return `${days}d ago`
}

export default function Overview() {
  const navigate = useNavigate()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [videos, setVideos] = useState<VideoSummary[]>([])
  const [board, setBoard] = useState<BoardCounts>({ counts: {} })
  const [failed, setFailed] = useState<FailedVideo[]>([])

  useEffect(() => {
    Promise.all([api.board(), api.videos(), api.opsFailed()])
      .then(([b, v, f]) => {
        setBoard(b)
        setVideos(v)
        setFailed(f)
      })
      .catch(err => setError(String(err)))
      .finally(() => setLoading(false))
  }, [])

  const pendingApprovals = videos.filter(v => GATE_STATES.includes(v.state))
  const needsAttention = [...pendingApprovals].sort(
    (a, b) => new Date(a.updated_at).getTime() - new Date(b.updated_at).getTime()
  )
  const publishedMTD = board.counts['published'] ?? 0
  const systemHealthValue =
    failed.length === 0
      ? '100%'
      : `${Math.round(100 - (failed.length / Math.max(videos.length, 1)) * 100)}%`

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64 text-on-surface-variant">
        Loading...
      </div>
    )
  }

  if (error) {
    return (
      <div className="p-8 text-error text-sm">{error}</div>
    )
  }

  return (
    <>
      <TopNav title="Overview" />
      <div className="p-margin-page space-y-stack-lg max-w-7xl mx-auto">
        <div>
          <h2 className="font-display text-display text-ink">Overview</h2>
          <p className="font-body-lg text-on-surface-variant mt-2">
            A summary of your video pipeline health and items awaiting review.
          </p>
        </div>

        {/* Stats cards */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-gutter">
          <MetricCard
            label="Active Pipeline"
            value={videos.length}
            icon="play_circle"
          />
          <MetricCard
            label="Pending Approvals"
            value={pendingApprovals.length}
            icon="pending_actions"
            highlight={pendingApprovals.length > 0}
          />
          <MetricCard
            label="Published (MTD)"
            value={publishedMTD}
            icon="publish"
          />
          <MetricCard
            label="System Health"
            value={systemHealthValue}
            icon="health_and_safety"
          />
        </div>

        {/* Needs Attention */}
        <div>
          <h3 className="font-headline-lg text-ink mb-3">Needs Attention</h3>
          {needsAttention.length === 0 ? (
            <div className="rounded-xl bg-linen border-[0.5px] border-artsy-pink/30 px-6 py-8 text-center text-on-surface-variant text-sm">
              All clear — no items awaiting review
            </div>
          ) : (
            <div className="rounded-xl border-[0.5px] border-artsy-pink/30 overflow-hidden divide-y divide-outline-variant/30">
              {needsAttention.map(video => (
                <button
                  key={video.id}
                  onClick={() => navigate('/approvals')}
                  className="w-full flex items-center justify-between px-4 py-3 bg-linen hover:bg-surface-variant transition-colors text-left"
                >
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium text-ink truncate">{video.title}</p>
                    <p className="text-xs text-on-surface-variant mt-0.5">{video.channel_name}</p>
                  </div>
                  <div className="flex items-center gap-3 ml-4 shrink-0">
                    <StatusBadge state={video.state} />
                    <span className="text-xs text-on-surface-variant">
                      waiting {formatWaitingSince(video.updated_at)}
                    </span>
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Failed Videos */}
        {failed.length > 0 && (
          <div>
            <h3 className="font-headline-lg text-ink mb-3">Pipeline Failures</h3>
            <div className="rounded-xl border-[0.5px] border-error/30 overflow-hidden divide-y divide-outline-variant/30">
              {failed.map(fv => (
                <div key={fv.id} className="px-4 py-3 bg-linen flex flex-col gap-1">
                  <div className="flex items-center gap-3">
                    <span className="text-xs font-mono text-ink truncate max-w-[200px]">{fv.id}</span>
                    {fv.state_before_failure && (
                      <span className="text-xs text-on-surface-variant">
                        {fv.state_before_failure}
                      </span>
                    )}
                    <span className="text-xs text-on-surface-variant ml-auto">
                      {fv.attempts} attempt{fv.attempts !== 1 ? 's' : ''}
                    </span>
                  </div>
                  {fv.last_error && (
                    <p className="text-xs text-error truncate">
                      {fv.last_error.slice(0, 80)}
                    </p>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </>
  )
}
