// Draft state, autosave, and the stale-draft conflict.
//
// Two rules shape this. An autosave attempt owns one operation key for its
// whole life, so a network retry replays the same mutation instead of writing
// twice; and every write states the revision the server last confirmed, so a
// second tab cannot be silently overwritten.

import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from '../../lib/api'
import type { DraftBrief, ProductionDraft } from '../../lib/api'
import { operationKey } from './creatorText'

const AUTOSAVE_DELAY_MS = 250

export interface DraftEdits {
  brief: DraftBrief
  working_title: string | null
  stream_key: string | null
  max_authorized_cost_cents: number | null
}

export interface Conflict {
  latestRevision: number
}

function editsOf(draft: ProductionDraft): DraftEdits {
  return {
    brief: draft.brief ?? {},
    working_title: draft.working_title,
    stream_key: draft.stream_key,
    max_authorized_cost_cents: draft.max_authorized_cost_cents,
  }
}

/** Whether a failure is safe to replay with the same key. */
function replayable(reason: unknown): boolean {
  if (reason instanceof ApiError) return reason.status >= 500
  return true // a transport failure never proves the server saw the request
}

export function useCreateDraft(projectId: string | undefined, draftId: string | undefined) {
  const [draft, setDraft] = useState<ProductionDraft | null>(null)
  const [edits, setEdits] = useState<DraftEdits | null>(null)
  const [conflict, setConflict] = useState<Conflict | null>(null)
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [saveError, setSaveError] = useState<string | null>(null)

  // The timer fires long after the closure that scheduled it was created,
  // so the confirmed revision is read from a ref rather than captured.
  const latest = useRef<ProductionDraft | null>(null)
  latest.current = draft
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const attemptKey = useRef<string | null>(null)
  const pending = useRef<DraftEdits | null>(null)
  const creating = useRef(false)

  const load = useCallback(() => {
    if (!draftId) return
    api
      .readDraft(draftId)
      .then(next => {
        setDraft(next)
        setEdits(editsOf(next))
        setConflict(null)
      })
      .catch(setLoadError)
  }, [draftId])

  useEffect(load, [load])

  // A visit to the create address makes exactly one draft, then lives at the
  // draft's own address so a reload never starts a second one.
  const [createdId, setCreatedId] = useState<string | null>(null)
  useEffect(() => {
    if (draftId || !projectId || creating.current) return
    creating.current = true
    const key = operationKey()
    api
      .createDraft(projectId, {}, key)
      .then(next => {
        setDraft(next)
        setEdits(editsOf(next))
        setCreatedId(next.id)
      })
      .catch(setLoadError)
  }, [projectId, draftId])

  const flush = useCallback(async () => {
    const target = pending.current
    const base = latest.current
    if (!target || !base) return
    if (!attemptKey.current) attemptKey.current = operationKey()
    setSaving(true)
    setSaveError(null)
    try {
      const saved = await api.updateDraft(
        base.id,
        {
          expected_revision: base.revision,
          brief: target.brief,
          working_title: target.working_title,
          stream_key: target.stream_key,
          max_authorized_cost_cents: target.max_authorized_cost_cents,
        },
        attemptKey.current,
      )
      attemptKey.current = null
      latest.current = saved
      setDraft(saved)
      // Only the edit that was actually saved is settled. An edit made while
      // this request was open is newer than what the server now holds, so it
      // stays pending and goes out immediately rather than waiting for the
      // next keystroke that may never come.
      if (pending.current === target) {
        pending.current = null
      } else {
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(() => void flush(), 0)
      }
    } catch (reason) {
      if (reason instanceof ApiError && reason.latestRevision !== undefined) {
        setConflict({ latestRevision: reason.latestRevision })
        attemptKey.current = null
      } else if (replayable(reason)) {
        // Same key, so the server can only ever record this attempt once.
        timer.current = setTimeout(() => void flush(), AUTOSAVE_DELAY_MS)
      } else {
        attemptKey.current = null
        setSaveError('This change could not be saved. Your text is still here.')
      }
    } finally {
      setSaving(false)
    }
  }, [])

  const edit = useCallback(
    (change: Partial<DraftEdits> | ((current: DraftEdits) => Partial<DraftEdits>)) => {
      setEdits(current => {
        if (!current) return current
        const next = {
          ...current,
          ...(typeof change === 'function' ? change(current) : change),
        }
        pending.current = next
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(() => void flush(), AUTOSAVE_DELAY_MS)
        return next
      })
    },
    [flush],
  )

  const editBrief = useCallback(
    (change: Partial<DraftBrief>) => edit(current => ({ brief: { ...current.brief, ...change } })),
    [edit],
  )

  // Deliberately reapplying a change is a different mutation from the one that
  // lost, so it gets a fresh key and states the revision that won.
  const reapply = useCallback(async () => {
    const target = pending.current ?? edits
    const won = conflict?.latestRevision
    const base = latest.current
    if (!target || won === undefined || !base) return
    setConflict(null)
    try {
      const saved = await api.updateDraft(
        base.id,
        {
          expected_revision: won,
          brief: target.brief,
          working_title: target.working_title,
          stream_key: target.stream_key,
          max_authorized_cost_cents: target.max_authorized_cost_cents,
        },
        operationKey(),
      )
      pending.current = null
      setDraft(saved)
    } catch (reason) {
      if (reason instanceof ApiError && reason.latestRevision !== undefined) {
        setConflict({ latestRevision: reason.latestRevision })
      } else {
        setSaveError('This change could not be saved. Your text is still here.')
      }
    }
  }, [conflict, edits])

  const reload = useCallback(() => {
    pending.current = null
    attemptKey.current = null
    setConflict(null)
    load()
  }, [load])

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
    },
    [],
  )

  return {
    draft,
    edits,
    conflict,
    saving,
    loadError,
    saveError,
    createdId,
    edit,
    editBrief,
    reapply,
    reload,
    setDraft,
  }
}
