import { useEffect, useState } from 'react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import TopNav from '../components/layout/TopNav'
import StatusBadge from '../components/ui/StatusBadge'
import AudioPlayer from '../components/ui/AudioPlayer'
import VideoPlayer from '../components/ui/VideoPlayer'
import VideoStatus from '../components/ui/VideoStatus'
import PlatformIcon from '../components/ui/PlatformIcon'
import { api, ApiError, VideoSummary } from '../lib/api'

type AssetResult =
  | { kind: 'ok'; url: string }
  | { kind: 'absent' }
  | { kind: 'error'; message: string }

async function tryAsset(videoId: string, assetKind: string): Promise<AssetResult> {
  try {
    const r = await api.asset(videoId, assetKind)
    return { kind: 'ok', url: r.url }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return { kind: 'absent' }
    return { kind: 'error', message: String(err) }
  }
}

export default function Workspace() {
  const { videoId, itemId, projectId } = useParams<{ videoId?: string; itemId?: string; projectId?: string }>()
  const resolvedVideoId = videoId ?? itemId
  const navigate = useNavigate()

  const [video, setVideo] = useState<VideoSummary | null>(null)
  const [renderAsset, setRenderAsset] = useState<AssetResult>({ kind: 'absent' })
  const [audioAsset, setAudioAsset] = useState<AssetResult>({ kind: 'absent' })
  const [loading, setLoading] = useState(true)
  const [notFound, setNotFound] = useState(false)

  useEffect(() => {
    if (!resolvedVideoId) return
    const id = resolvedVideoId

    async function load() {
      try {
        const [videos, render, audio] = await Promise.all([
          api.videos(),
          tryAsset(id, 'render'),
          tryAsset(id, 'voice'),
        ])
        const found = videos.find(v => v.id === id)
        if (!found) {
          setNotFound(true)
        } else {
          setVideo(found)
          setRenderAsset(render)
          setAudioAsset(audio)
        }
      } catch {
        setNotFound(true)
      } finally {
        setLoading(false)
      }
    }

    load()
  }, [resolvedVideoId])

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
    if (projectId && itemId) {
      return (
        <div className="flex flex-col h-full">
          <TopNav title="Content workspace" />
          <div className="flex-1 px-margin-page py-stack-lg">
            <div className="mx-auto max-w-3xl rounded-xl border border-outline-variant bg-surface-container-lowest p-8">
              <p className="font-display text-3xl text-ink">Content data not available yet</p>
              <p className="mt-3 text-sm leading-6 text-on-surface-variant">
                This project-scoped content item cannot be resolved until the content workspace API is available.
              </p>
              <p className="mt-5 font-mono text-xs text-outline">Required API: GET /api/projects/:id/content/:itemId</p>
              <Link to={`/p/${projectId}/planner`} className="mt-6 inline-block text-sm font-medium text-primary hover:underline">Back to planner</Link>
            </div>
          </div>
        </div>
      )
    }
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

  const platforms = video.connected_platforms

  return (
    <div className="flex flex-col h-full overflow-auto">
      <TopNav title="Workspace" />

      <div className="px-margin-page py-stack-lg border-b border-outline-variant/30 bg-surface-container-lowest">
        <h1 className="font-headline-lg text-headline-lg text-ink">{video.title}</h1>
        <VideoStatus video={video} />
      </div>

      <div className="flex-1 px-margin-page py-stack-lg bg-surface">
        <div className="max-w-7xl mx-auto grid grid-cols-1 lg:grid-cols-12 gap-gutter">

          {/* Left panel */}
          <div className="lg:col-span-8 space-y-6">
            <div>
              <h2 className="font-headline-md text-headline-md text-on-surface mb-3">Canvas Preview</h2>
              {renderAsset.kind === 'ok' ? (
                <div className="rounded-lg overflow-hidden border border-outline-variant">
                  <VideoPlayer src={renderAsset.url} />
                </div>
              ) : renderAsset.kind === 'error' ? (
                <div
                  role="alert"
                  className="aspect-video bg-error-container/20 flex flex-col items-center justify-center rounded-lg border border-error/30 gap-2 text-center px-4"
                >
                  <span className="material-symbols-outlined text-4xl text-error">error</span>
                  <p className="text-sm font-medium text-on-error-container">
                    Asset exists but could not be loaded
                  </p>
                  <p className="text-xs text-error">{renderAsset.message}</p>
                </div>
              ) : (
                <div className="aspect-video bg-surface-container flex flex-col items-center justify-center rounded-lg border border-outline-variant gap-2">
                  <span className="material-symbols-outlined text-4xl text-outline">videocam_off</span>
                  <p className="text-sm text-on-surface-variant">No render available yet</p>
                </div>
              )}
            </div>

            {audioAsset.kind === 'ok' && (
              <div>
                <h2 className="font-headline-md text-headline-md text-on-surface mb-3">Voice Track</h2>
                <AudioPlayer src={audioAsset.url} />
              </div>
            )}

            {audioAsset.kind === 'error' && (
              <div>
                <h2 className="font-headline-md text-headline-md text-on-surface mb-3">Voice Track</h2>
                <div
                  role="alert"
                  className="rounded-lg border border-error/30 bg-error-container/20 px-4 py-3 flex items-center gap-2"
                >
                  <span className="material-symbols-outlined text-error">error</span>
                  <p className="text-sm text-on-error-container">
                    Asset exists but could not be loaded
                  </p>
                </div>
              </div>
            )}
          </div>

          {/* Right panel */}
          <div className="lg:col-span-4">
            <div className="bg-surface-container-lowest border border-outline-variant rounded-lg p-container-padding">
              <div className="flex items-center gap-2 mb-4">
                <span className="material-symbols-outlined text-base text-on-surface-variant">tune</span>
                <span className="font-label-caps text-label-caps uppercase text-on-surface">Details</span>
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
                    <div className="flex flex-wrap gap-2">
                      {platforms.map(platform => (
                        <PlatformIcon key={platform} platform={platform} size={16} />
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
