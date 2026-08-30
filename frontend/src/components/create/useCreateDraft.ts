// Draft state, autosave, and the stale-draft conflict.
//
// Two rules shape this. An autosave attempt owns one operation key for its
// whole life, so a network retry replays the same mutation instead of writing
// twice; and every write states the revision the server last confirmed, so a
// second tab cannot be silently overwritten.

import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from '../../lib/api'
import type { DraftBrief, DraftWriteBody, ProductionDraft } from '../../lib/api'
import { operationKey } from './creatorText'

const AUTOSAVE_DELAY_MS = 250

export interface DraftEdits {
  brief: DraftBrief
  working_title: string | null
  stream_key: string | null
  max_authorized_cost_cents: number | null
  music_enabled: boolean | null
}

interface PendingEdit {
  snapshot: DraftEdits
  patch: DraftWriteBody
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
    music_enabled: draft.music_enabled,
  }
}

function mergedPatch(earlier: DraftWriteBody, later: DraftWriteBody): DraftWriteBody {
  const next = { ...earlier, ...later }
  if (earlier.brief !== undefined && later.brief !== undefined) {
    next.brief =
      later.brief === null
        ? null
        : { ...(earlier.brief ?? {}), ...later.brief }
  }
  return next
}

function combined(earlier: PendingEdit, later: PendingEdit | null): PendingEdit {
  if (!later) return earlier
  return {
    snapshot: later.snapshot,
    patch: mergedPatch(earlier.patch, later.patch),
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
  const pending = useRef<PendingEdit | null>(null)
  const attempt = useRef<{ target: PendingEdit; key: string } | null>(null)
  const requestOpen = useRef(false)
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
    if (requestOpen.current) return
    const base = latest.current
    if (!base) return
    if (!attempt.current) {
      const target = pending.current
      if (!target) return
      pending.current = null
      attempt.current = { target, key: operationKey() }
    }
    const currentAttempt = attempt.current
    requestOpen.current = true
    setSaving(true)
    setSaveError(null)
    try {
      const saved = await api.updateDraft(
        base.id,
        {
          expected_revision: base.revision,
          ...currentAttempt.target.patch,
        },
        currentAttempt.key,
      )
      attempt.current = null
      latest.current = saved
      setDraft(saved)
      if (pending.current) {
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(() => void flush(), 0)
      }
    } catch (reason) {
      if (reason instanceof ApiError && reason.latestRevision !== undefined) {
        setConflict({ latestRevision: reason.latestRevision })
        pending.current = combined(currentAttempt.target, pending.current)
        attempt.current = null
      } else if (replayable(reason)) {
        // The attempt keeps both its original body and key. A newer edit waits
        // behind it and receives its own key after this one is resolved.
        timer.current = setTimeout(() => void flush(), AUTOSAVE_DELAY_MS)
      } else {
        pending.current = combined(currentAttempt.target, pending.current)
        attempt.current = null
        setSaveError('This change could not be saved. Your text is still here.')
      }
    } finally {
      requestOpen.current = false
      setSaving(false)
    }
  }, [])

  const edit = useCallback(
    (change: Partial<DraftEdits>) => {
      setSaving(true)
      setEdits(current => {
        if (!current) return current
        const next = { ...current, ...change }
        const queued = { snapshot: next, patch: change }
        pending.current = pending.current ? combined(pending.current, queued) : queued
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(() => void flush(), AUTOSAVE_DELAY_MS)
        return next
      })
    },
    [flush],
  )

  const editBrief = useCallback(
    (change: Partial<DraftBrief>) => {
      setSaving(true)
      setEdits(current => {
        if (!current) return current
        const next = { ...current, brief: { ...current.brief, ...change } }
        const queued = { snapshot: next, patch: { brief: change } }
        pending.current = pending.current ? combined(pending.current, queued) : queued
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(() => void flush(), AUTOSAVE_DELAY_MS)
        return next
      })
    },
    [flush],
  )

  // Deliberately reapplying a change is a different mutation from the one that
  // lost, so it gets a fresh key and states the revision that won.
  const reapply = useCallback(async () => {
    const target = pending.current
    const won = conflict?.latestRevision
    const base = latest.current
    if (!target || won === undefined || !base) return
    pending.current = null
    setConflict(null)
    try {
      const saved = await api.updateDraft(
        base.id,
        {
          expected_revision: won,
          ...target.patch,
        },
        operationKey(),
      )
      latest.current = saved
      setDraft(saved)
      if (pending.current) timer.current = setTimeout(() => void flush(), 0)
    } catch (reason) {
      pending.current = combined(target, pending.current)
      if (reason instanceof ApiError && reason.latestRevision !== undefined) {
        setConflict({ latestRevision: reason.latestRevision })
      } else {
        setSaveError('This change could not be saved. Your text is still here.')
      }
    }
  }, [conflict, flush])

  const reload = useCallback(() => {
    pending.current = null
    attempt.current = null
    requestOpen.current = false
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
