import { VideoSummary } from '../../lib/api'
import { usePipelineShape } from '../../lib/pipelineShape'

function formatEta(seconds: number): string {
  if (seconds < 60) return `~${Math.round(seconds)} sec`
  return `~${Math.ceil(seconds / 60)} min`
}

function statusLine(video: VideoSummary): string {
  if (video.health === 'blocked') return video.blocked_reason ?? 'Worker retry failed'
  if (video.health === 'held') return 'Held for operator action'
  if (video.health === 'waiting') return 'Waiting on your review'
  if (video.health === 'idle') return 'Queued for a worker'
  if (video.eta_seconds === null) return 'Working — no estimate yet'
  return `${formatEta(video.eta_seconds)}${video.next_gate ? ` to ${video.next_gate}` : ' to publish'}`
}

export default function VideoStatus({ video }: { video: VideoSummary }) {
  const { shape, loading } = usePipelineShape()
  const currentPhase = video.phase

  return (
    <div className="mt-3 space-y-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        {shape?.phases.map(phase => (
          <span
            key={phase.key}
            className={phase.key === currentPhase
              ? 'border-b-2 border-artsy-pink pb-1 font-semibold text-artsy-pink'
              : 'text-on-surface-variant/60'}
          >
            {phase.label}
          </span>
        ))}
        {loading && <span className="text-on-surface-variant">Loading pipeline…</span>}
      </div>
      <p className={video.health === 'blocked' ? 'text-sm text-error' : 'text-sm text-on-surface-variant'}>
        <span className="font-semibold">{video.health.toUpperCase()}</span>
        {' · '}
        <span>{statusLine(video)}</span>
        {' · '}
        ${(video.cost_cents / 100).toFixed(2)} spent
      </p>
    </div>
  )
}
