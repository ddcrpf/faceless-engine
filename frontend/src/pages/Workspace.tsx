import { useEffect, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import TopNav from '../components/layout/TopNav'
import StatusBadge from '../components/ui/StatusBadge'
import AudioPlayer from '../components/ui/AudioPlayer'
import VideoPlayer from '../components/ui/VideoPlayer'
import PipelineProgress from '../components/ui/PipelineProgress'
import { api, VideoSummary } from '../lib/api'

const PLATFORM_COLORS: Record<string, string> = {
  youtube: '#FF0000',
  instagram: '#C13584',
  tiktok: '#010101',
}

const PLATFORM_LABELS: Record<string, string> = {
  youtube: 'YT',
  instagram: 'IG',
  tiktok: 'TT',
}

function platformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform.slice(0, 2).toUpperCase()
}

function platformColor(platform: string): string {
  return PLATFORM_COLORS[platform] ?? '#666'
}

async function tryAsset(videoId: string, kind: string): Promise<string | null> {
  try {
    const result = await api.asset(videoId, kind)
    return result.url
  } catch {
    return null
  }
}

export default function Workspace() {
  const { videoId } = useParams<{ videoId: string }>()
  const navigate = useNavigate()

  const [video, setVideo] = useState<VideoSummary | null>(null)
  const [renderUrl, setRenderUrl] = useState<string | null>(null)
  const [audioUrl, setAudioUrl] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [notFound, setNotFound] = useState(false)

  useEffect(() => {
    if (!videoId) return

    async function load() {
      try {
        const [videos, render, audio] = await Promise.all([
          api.videos(),
          tryAsset(videoId!, 'render'),
          tryAsset(videoId!, 'voice'),
        ])
        const found = videos.find(v => v.id === videoId)
        if (!found) {
          setNotFound(true)
        } else {
          setVideo(found)
          setRenderUrl(render)
          setAudioUrl(audio)
        }
      } catch {
        setNotFound(true)
      } finally {
        setLoading(false)
      }
    }

    load()
  }, [videoId])

  if (loading) {
    return (
      <div className="flex flex-col h-full">
        <TopNav title="Workspace" />
        <div className="flex-1 flex items-center justify-center text-on-surface-variant text-sm">
          Loading...
        </div>
      </div>
    )
  }

  if (notFound || !video) {
    return (
      <div className="flex flex-col h-full">
        <TopNav title="Workspace" />
        <div className="flex-1 flex items-center justify-center">
          <div className="bg-surface-container-lowest border border-outline-variant rounded-lg p-8 text-center max-w-sm">
            <span className="material-symbols-outlined text-4xl text-outline mb-3 block">
              video_file
            </span>
            <p className="text-on-surface font-medium mb-4">Video not found</p>
            <button
              onClick={() => navigate('/')}
              className="text-sm px-4 py-2 rounded bg-surface-container text-on-surface hover:bg-surface-container-high transition-colors"
            >
              Back to overview
            </button>
          </div>
        </div>
      </div>
    )
  }

  const platforms = video.platform_accounts ? Object.keys(video.platform_accounts) : []

  return (
    <div className="flex flex-col h-full overflow-auto">
      <TopNav title="Workspace" />

      <div className="px-margin-page py-stack-lg border-b border-outline-variant/30 bg-surface-container-lowest">
        <h1 className="font-headline-lg text-headline-lg text-ink">{video.title}</h1>
        <PipelineProgress currentState={video.state} />
      </div>

      <div className="flex-1 px-margin-page py-stack-lg bg-surface">
        <div className="max-w-7xl mx-auto grid grid-cols-1 lg:grid-cols-12 gap-gutter">

          {/* Left panel */}
          <div className="lg:col-span-8 space-y-6">
            <div>
              <p className="text-label-lg text-on-surface-variant mb-3">Canvas Preview</p>
              {renderUrl ? (
                <div className="rounded-lg overflow-hidden border border-outline-variant">
                  <VideoPlayer src={renderUrl} />
                </div>
              ) : (
                <div className="aspect-video bg-surface-container flex flex-col items-center justify-center rounded-lg border border-outline-variant gap-2">
                  <span className="material-symbols-outlined text-4xl text-outline">videocam_off</span>
                  <p className="text-sm text-on-surface-variant">No render available yet</p>
                </div>
              )}
            </div>

            {audioUrl && (
              <div>
                <p className="text-label-lg text-on-surface-variant mb-3">Voice Track</p>
                <AudioPlayer src={audioUrl} />
              </div>
            )}
          </div>

          {/* Right panel */}
          <div className="lg:col-span-4">
            <div className="bg-surface-container-lowest border border-outline-variant rounded-lg p-container-padding">
              <div className="flex items-center gap-2 mb-4">
                <span className="material-symbols-outlined text-base text-on-surface-variant">tune</span>
                <span className="text-label-lg text-on-surface font-medium">Details</span>
              </div>

              <div className="space-y-3">
                <div>
                  <p className="text-xs text-on-surface-variant uppercase tracking-wide mb-1">State</p>
                  <StatusBadge state={video.state} />
                </div>
                <div>
                  <p className="text-xs text-on-surface-variant uppercase tracking-wide mb-1">Channel</p>
                  <p className="text-sm text-on-surface">{video.channel_name}</p>
                </div>
                <div>
                  <p className="text-xs text-on-surface-variant uppercase tracking-wide mb-1">Form Key</p>
                  <p className="text-sm font-mono text-on-surface">{video.form_key}</p>
                </div>
                <div>
                  <p className="text-xs text-on-surface-variant uppercase tracking-wide mb-1">Last Updated</p>
                  <p className="text-sm text-on-surface">{new Date(video.updated_at).toLocaleString()}</p>
                </div>

                {platforms.length > 0 && (
                  <div>
                    <p className="text-xs text-on-surface-variant uppercase tracking-wide mb-1">Platforms</p>
                    <div className="flex flex-wrap gap-1.5">
                      {platforms.map(platform => (
                        <span
                          key={platform}
                          className="text-[10px] font-bold px-1.5 py-0.5 rounded"
                          style={{ background: platformColor(platform), color: '#fff' }}
                        >
                          {platformLabel(platform)}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>

        </div>
      </div>
    </div>
  )
}
