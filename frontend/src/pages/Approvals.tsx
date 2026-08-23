import { useEffect, useState, useCallback } from 'react'
import TopNav from '../components/layout/TopNav'
import ApprovalItem from '../components/ui/ApprovalItem'
import FactCheckPanel from '../components/ui/FactCheckPanel'
import ScriptEditor from '../components/ui/ScriptEditor'
import SkeletonVarietyPanel from '../components/ui/SkeletonVarietyPanel'
import AudioPlayer from '../components/ui/AudioPlayer'
import VideoPlayer from '../components/ui/VideoPlayer'
import {
  api,
  Gate1Video,
  Gate2Video,
  Gate25Video,
  Gate3Video,
  Skeleton,
} from '../lib/api'

// --- unified item type ---

type GateType = 'topic' | 'script' | 'voice' | 'video'

interface UnifiedItem {
  id: string
  title: string
  subtitle: string
  gateType: GateType
  gateLabel: string
  gateIcon: string
  waitingSince: string
  hasBlocking: boolean
}

type FilterKey = 'all' | GateType

const FILTERS: { key: FilterKey; label: string }[] = [
  { key: 'all',    label: 'All'     },
  { key: 'topic',  label: 'Topics'  },
  { key: 'script', label: 'Scripts' },
  { key: 'voice',  label: 'Voice'   },
  { key: 'video',  label: 'Video'   },
]

// --- helpers ---

function toUnified(
  g1: Gate1Video[],
  g2: Gate2Video[],
  g25: Gate25Video[],
  g3: Gate3Video[],
): UnifiedItem[] {
  const items: UnifiedItem[] = []

  for (const v of g1) {
    items.push({
      id: v.id,
      title: v.title,
      subtitle: v.angle,
      gateType: 'topic',
      gateLabel: 'Topic',
      gateIcon: 'lightbulb',
      waitingSince: v.created_at,
      hasBlocking: false,
    })
  }

  for (const v of g2) {
    items.push({
      id: v.id,
      title: v.title,
      subtitle: v.form_key,
      gateType: 'script',
      gateLabel: 'Script',
      gateIcon: 'description',
      waitingSince: v.script?.id ? new Date(0).toISOString() : new Date().toISOString(),
      hasBlocking: v.blocking_count > 0,
    })
  }

  for (const v of g25) {
    items.push({
      id: v.id,
      title: v.title,
      subtitle: v.form_key,
      gateType: 'voice',
      gateLabel: 'Voice',
      gateIcon: 'mic',
      waitingSince: new Date().toISOString(),
      hasBlocking: false,
    })
  }

  for (const v of g3) {
    items.push({
      id: v.id,
      title: v.title,
      subtitle: v.form_key,
      gateType: 'video',
      gateLabel: 'Video',
      gateIcon: 'play_circle',
      waitingSince: new Date().toISOString(),
      hasBlocking: false,
    })
  }

  return items
}

// --- Gate 1 detail ---

function Gate1Detail({
  video,
  onAction,
  actionError,
}: {
  video: Gate1Video
  onAction: (action: string) => void
  actionError: string | null
}) {
  return (
    <div className="p-6 flex flex-col gap-4 max-w-2xl">
      <div>
        <h2 className="text-xl font-semibold text-ink leading-tight mb-1">{video.title}</h2>
        <p className="text-sm text-on-surface-variant">{video.angle}</p>
      </div>

      {video.why_now && (
        <div className="bg-surface-container-low rounded border border-outline-variant p-3">
          <p className="text-xs font-semibold text-on-surface-variant uppercase tracking-wide mb-1">Why now</p>
          <p className="text-sm text-ink">{video.why_now}</p>
        </div>
      )}

      <div>
        <span className="inline-block bg-primary/10 text-primary text-xs font-medium px-2 py-0.5 rounded">
          {video.form_key}
        </span>
      </div>

      {actionError && (
        <p className="text-sm text-error">{actionError}</p>
      )}

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => onAction('reject')}
          className="px-4 py-2 text-sm rounded border border-error text-error hover:bg-error-container transition-colors"
        >
          Reject
        </button>
        <button
          type="button"
          onClick={() => onAction('approve')}
          className="px-4 py-2 text-sm rounded bg-tertiary-container text-on-tertiary-container hover:opacity-90 transition-opacity"
        >
          Approve
        </button>
      </div>
    </div>
  )
}

// --- Gate 2 detail ---

function Gate2Detail({
  video,
  skeletons,
  onAction,
  actionError,
  onEditingChange,
}: {
  video: Gate2Video
  skeletons: Skeleton[]
  onAction: (action: string, editedScript?: string, note?: string) => void
  actionError: string | null
  onEditingChange: (editing: boolean) => void
}) {
  const [editedBody, setEditedBody] = useState(video.script?.body ?? '')
  const [isDirty, setIsDirty] = useState(false)
  const [note, setNote] = useState('')

  useEffect(() => {
    setEditedBody(video.script?.body ?? '')
    setIsDirty(false)
    setNote('')
  }, [video.id, video.script?.body])

  // Tell the parent to hold the 60s refresh while there is unsaved work.
  useEffect(() => {
    onEditingChange(isDirty || note.trim() !== '')
    return () => onEditingChange(false)
  }, [isDirty, note, onEditingChange])

  function handleBodyChange(body: string, dirty: boolean) {
    setEditedBody(body)
    setIsDirty(dirty)
  }

  function handleApprove() {
    onAction('approve', isDirty ? editedBody : undefined, note.trim() || undefined)
  }

  // 'revise' is the action the engine actually accepts. This used to send
  // 'request_changes', which is in no transition map, so the button 400'd.
  function handleRequestChanges() {
    onAction('revise', isDirty ? editedBody : undefined, note.trim() || undefined)
  }

  return (
    <div className="p-6 flex flex-col gap-4 h-full">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-ink leading-tight mb-1">{video.title}</h2>
          <span className="inline-block bg-primary/10 text-primary text-xs font-medium px-2 py-0.5 rounded">
            {video.form_key}
          </span>
        </div>

        {/* SCRIPT_REVIEW has no reject transition. Killing is the explicit
            terminal action; sending `reject` here would only produce a 400. */}
        <div className="flex gap-2 flex-shrink-0">
          <button
            type="button"
            onClick={() => onAction('kill', undefined, note.trim() || undefined)}
            className="px-3 py-1.5 text-sm rounded border border-error/60 text-error hover:bg-error/10 transition-colors"
          >
            Kill
          </button>
          <button
            type="button"
            onClick={handleRequestChanges}
            className="px-3 py-1.5 text-sm rounded border border-outline-variant text-on-surface hover:bg-surface-container transition-colors"
          >
            Request Changes
          </button>
          <button
            type="button"
            onClick={handleApprove}
            className="px-3 py-1.5 text-sm rounded bg-tertiary-container text-on-tertiary-container hover:opacity-90 transition-opacity"
          >
            Approve
          </button>
        </div>
      </div>

      {actionError && (
        <p className="text-sm text-error">{actionError}</p>
      )}

      {/* This is what the revision prompt actually receives. Without it the
          model is told to "change what the notes ask for" against an empty
          notes block, and re-rolls the script instead of revising it. */}
      <div className="flex flex-col gap-1">
        <label
          htmlFor="revision-note"
          className="font-label-caps text-label-caps text-on-surface-variant"
        >
          Notes for the revision
        </label>
        <textarea
          id="revision-note"
          value={note}
          onChange={e => setNote(e.target.value)}
          rows={2}
          placeholder="What should change? e.g. &quot;Open on the discovery, not the background.&quot;"
          className="w-full rounded border border-outline-variant bg-surface-container-lowest px-3 py-2 text-sm text-ink resize-y focus:outline-none focus:ring-1 focus:ring-primary"
        />
      </div>

      {video.script === null ? (
        <p className="text-sm text-on-surface-variant italic">No script available yet.</p>
      ) : (
        <div className="flex gap-4 flex-1 min-h-0">
          <div className="flex-1 flex flex-col min-h-0">
            <ScriptEditor
              initialBody={video.script.body}
              onBodyChange={handleBodyChange}
            />
          </div>
          <div className="w-72 flex-shrink-0 flex flex-col gap-3 overflow-y-auto">
            <FactCheckPanel factChecks={video.fact_checks} />
            <SkeletonVarietyPanel
              currentFormKey={video.form_key}
              skeletons={skeletons}
            />
          </div>
        </div>
      )}
    </div>
  )
}

// --- Gate 2.5 detail ---

function Gate25Detail({
  video,
  onAction,
  actionError,
}: {
  video: Gate25Video
  onAction: (action: string) => void
  actionError: string | null
}) {
  return (
    <div className="p-6 flex flex-col gap-4 max-w-2xl">
      <h2 className="text-xl font-semibold text-ink leading-tight">{video.title}</h2>
      <AudioPlayer src={video.audio_url} />

      {actionError && (
        <p className="text-sm text-error">{actionError}</p>
      )}

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => onAction('re_voice')}
          className="px-4 py-2 text-sm rounded border border-outline-variant text-on-surface hover:bg-surface-container transition-colors"
        >
          Re-voice
        </button>
        <button
          type="button"
          onClick={() => onAction('approve')}
          className="px-4 py-2 text-sm rounded bg-tertiary-container text-on-tertiary-container hover:opacity-90 transition-opacity"
        >
          Approve
        </button>
      </div>
    </div>
  )
}

// --- Gate 3 detail ---

function Gate3Detail({
  video,
  onAction,
  actionError,
}: {
  video: Gate3Video
  onAction: (action: string) => void
  actionError: string | null
}) {
  return (
    <div className="p-6 flex flex-col gap-4 max-w-2xl">
      <h2 className="text-xl font-semibold text-ink leading-tight">{video.title}</h2>
      <VideoPlayer src={video.video_url} />

      {actionError && (
        <p className="text-sm text-error">{actionError}</p>
      )}

      {/* No Reject: RENDER_REVIEW has no reject transition, so the button 400'd.
          Re-visualize is the cheapest correction available here -- it keeps the
          voice track and regenerates only the images. */}
      <div className="flex gap-2 flex-wrap">
        <button
          type="button"
          onClick={() => onAction('re_voice')}
          className="px-4 py-2 text-sm rounded border border-outline-variant text-on-surface hover:bg-surface-container transition-colors"
        >
          Re-voice
        </button>
        <button
          type="button"
          onClick={() => onAction('re_visualize')}
          className="px-4 py-2 text-sm rounded border border-outline-variant text-on-surface hover:bg-surface-container transition-colors"
        >
          Re-visualize
        </button>
        <button
          type="button"
          onClick={() => onAction('re_render')}
          className="px-4 py-2 text-sm rounded border border-outline-variant text-on-surface hover:bg-surface-container transition-colors"
        >
          Re-render
        </button>
        <button
          type="button"
          onClick={() => onAction('approve')}
          className="px-4 py-2 text-sm rounded bg-tertiary-container text-on-tertiary-container hover:opacity-90 transition-opacity"
        >
          Approve
        </button>
      </div>
    </div>
  )
}

// --- Main page ---

export default function Approvals() {
  const [g1Videos, setG1Videos] = useState<Gate1Video[]>([])
  const [g2Videos, setG2Videos] = useState<Gate2Video[]>([])
  const [g2Skeletons, setG2Skeletons] = useState<Skeleton[]>([])
  const [g25Videos, setG25Videos] = useState<Gate25Video[]>([])
  const [g3Videos, setG3Videos] = useState<Gate3Video[]>([])

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [filter, setFilter] = useState<FilterKey>('all')
  const [actionError, setActionError] = useState<string | null>(null)
  // Set while a reviewer has unsaved script edits or a half-typed note, so the
  // background refresh does not wipe their work out from under them.
  const [editInProgress, setEditInProgress] = useState(false)

  const fetchAll = useCallback(async () => {
    try {
      const [r1, r2, r25, r3] = await Promise.all([
        api.gate1(),
        api.gate2(),
        api.gate25(),
        api.gate3(),
      ])
      setG1Videos(r1)
      setG2Videos(r2.videos)
      setG2Skeletons(r2.skeletons)
      setG25Videos(r25)
      setG3Videos(r3)
      setError(null)
    } catch {
      setError('Failed to load approvals.')
    } finally {
      setLoading(false)
    }
  }, [])

  // The poll replaces g2Videos, which resets the script editor via its
  // useEffect on video.script.body -- silently discarding whatever the
  // reviewer had typed. Hold the refresh while an edit is in progress.
  useEffect(() => {
    fetchAll()
    const interval = setInterval(() => {
      if (!editInProgress) fetchAll()
    }, 60_000)
    return () => clearInterval(interval)
  }, [fetchAll, editInProgress])

  const allItems = toUnified(g1Videos, g2Videos, g25Videos, g3Videos)

  const filteredItems =
    filter === 'all' ? allItems : allItems.filter(i => i.gateType === filter)

  const selectedItem = allItems.find(i => i.id === selectedId) ?? null

  async function handleAction(
    videoId: string,
    action: string,
    editedScript?: string,
    note?: string,
  ) {
    setActionError(null)
    try {
      await api.gateAction(videoId, {
        action,
        // Was hardcoded null, so review_events.note was always empty and the
        // revision prompt got no instruction at all.
        note: note ?? null,
        edited_script: editedScript ?? null,
      })
      // Optimistic removal
      setG1Videos(prev => prev.filter(v => v.id !== videoId))
      setG2Videos(prev => prev.filter(v => v.id !== videoId))
      setG25Videos(prev => prev.filter(v => v.id !== videoId))
      setG3Videos(prev => prev.filter(v => v.id !== videoId))
      setSelectedId(null)
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Action failed'
      setActionError(msg)
    }
  }

  if (loading) {
    return (
      <div className="flex flex-col h-full">
        <TopNav title="Approvals" />
        <div className="flex-1 flex items-center justify-center text-on-surface-variant text-sm">
          Loading...
        </div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="flex flex-col h-full">
        <TopNav title="Approvals" />
        <div className="flex-1 flex items-center justify-center text-error text-sm">
          {error}
        </div>
      </div>
    )
  }

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <TopNav title="Approvals" />

      <div className="flex flex-1 overflow-hidden">
        {/* Left pane */}
        <div className="w-80 lg:w-96 flex-shrink-0 bg-surface-container border-r border-outline-variant flex flex-col">
          {/* Inbox header */}
          <div className="px-4 pt-4 pb-2 border-b border-outline-variant">
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-sm font-semibold text-ink">Inbox</h2>
              <span className="text-xs text-on-surface-variant">{allItems.length} pending</span>
            </div>

            {/* Filter pills */}
            <div className="flex flex-wrap gap-1">
              {FILTERS.map(f => (
                <button
                  key={f.key}
                  type="button"
                  onClick={() => setFilter(f.key)}
                  className={[
                    'text-xs px-2.5 py-1 rounded-full border transition-colors',
                    filter === f.key
                      ? 'bg-primary text-on-primary border-primary'
                      : 'border-outline-variant text-on-surface-variant hover:bg-surface-container-high',
                  ].join(' ')}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>

          {/* Item list */}
          <div className="flex-1 overflow-y-auto">
            {filteredItems.length === 0 ? (
              <div className="flex items-center justify-center h-full text-sm text-on-surface-variant italic p-6">
                No items pending
              </div>
            ) : (
              filteredItems.map(item => (
                <ApprovalItem
                  key={item.id}
                  id={item.id}
                  title={item.title}
                  subtitle={item.subtitle}
                  gateLabel={item.gateLabel}
                  gateIcon={item.gateIcon}
                  waitingSince={item.waitingSince}
                  isSelected={item.id === selectedId}
                  hasBlocking={item.hasBlocking}
                  onClick={() => {
                    setSelectedId(item.id)
                    setActionError(null)
                  }}
                />
              ))
            )}
          </div>
        </div>

        {/* Right pane */}
        <div className="flex-1 overflow-y-auto bg-background">
          {selectedItem === null ? (
            <div className="flex items-center justify-center h-full text-sm text-on-surface-variant">
              Select an item to review
            </div>
          ) : selectedItem.gateType === 'topic' ? (
            (() => {
              const v = g1Videos.find(x => x.id === selectedItem.id)
              if (!v) return null
              return (
                <Gate1Detail
                  video={v}
                  onAction={action => handleAction(v.id, action)}
                  actionError={actionError}
                />
              )
            })()
          ) : selectedItem.gateType === 'script' ? (
            (() => {
              const v = g2Videos.find(x => x.id === selectedItem.id)
              if (!v) return null
              return (
                <Gate2Detail
                  video={v}
                  skeletons={g2Skeletons}
                  onAction={(action, edited, note) =>
                    handleAction(v.id, action, edited, note)
                  }
                  onEditingChange={setEditInProgress}
                  actionError={actionError}
                />
              )
            })()
          ) : selectedItem.gateType === 'voice' ? (
            (() => {
              const v = g25Videos.find(x => x.id === selectedItem.id)
              if (!v) return null
              return (
                <Gate25Detail
                  video={v}
                  onAction={action => handleAction(v.id, action)}
                  actionError={actionError}
                />
              )
            })()
          ) : (
            (() => {
              const v = g3Videos.find(x => x.id === selectedItem.id)
              if (!v) return null
              return (
                <Gate3Detail
                  video={v}
                  onAction={action => handleAction(v.id, action)}
                  actionError={actionError}
                />
              )
            })()
          )}
        </div>
      </div>
    </div>
  )
}
