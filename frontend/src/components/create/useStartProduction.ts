// One start operation key per draft, held through timeouts and lost responses.
//
// A lost response is not a failed start. When the outcome is unknown the flow
// polls that one key until the server can answer, because creating a second
// production is never the recovery. The key is only retired once a production
// exists, so every retry the creator makes replays the same attempt.

import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from '../../lib/api'
import type { BriefProblem, StartResult } from '../../lib/api'
import { operationKey } from './creatorText'

const POLL_INTERVAL_MS = 400

export type StartPhase = 'idle' | 'starting' | 'checking' | 'started'

export interface StartState {
  phase: StartPhase
  problems: BriefProblem[]
  message: string | null
  conflictRevision: number | null
}

const REFUSALS: Record<string, string> = {
  start_conflict: 'This brief already started a production. Open it from the project.',
  try_again_safely: 'Nothing was started. You can try again when you are ready.',
}

export function useStartProduction(
  draftId: string | undefined,
  onStarted: (videoId: string) => void,
) {
  const [state, setState] = useState<StartState>({
    phase: 'idle',
    problems: [],
    message: null,
    conflictRevision: null,
  })
  const key = useRef<string | null>(null)
  const alive = useRef(true)
  useEffect(() => () => {
    alive.current = false
  }, [])

  const settle = useCallback(
    (result: StartResult) => {
      if (result.outcome === 'started' && result.video_id) {
        key.current = null
        setState({ phase: 'started', problems: [], message: null, conflictRevision: null })
        onStarted(result.video_id)
        return true
      }
      return false
    },
    [onStarted],
  )

  // Polling never enables a second start: the button stays disabled while the
  // phase is 'checking', and only an answer moves it off that phase.
  const poll = useCallback(() => {
    const current = key.current
    if (!current) return
    api
      .startOutcome(current)
      .then(result => {
        if (!alive.current) return
        if (settle(result)) return
        setTimeout(poll, POLL_INTERVAL_MS)
      })
      .catch(reason => {
        if (!alive.current) return
        if (reason instanceof ApiError && reason.category === 'try_again_safely') {
          setState({
            phase: 'idle',
            problems: [],
            message: REFUSALS.try_again_safely,
            conflictRevision: null,
          })
          return
        }
        if (reason instanceof ApiError && reason.status === 404) {
          setState({
            phase: 'idle',
            problems: [],
            message: 'Nothing was started. You can try again when you are ready.',
            conflictRevision: null,
          })
          return
        }
        setTimeout(poll, POLL_INTERVAL_MS)
      })
  }, [settle])

  const checking = useCallback(() => {
    setState({
      phase: 'checking',
      problems: [],
      message: 'Checking whether this production already started. Do not start it again.',
      conflictRevision: null,
    })
    poll()
  }, [poll])

  const start = useCallback(
    async (expectedRevision: number, maximumCostCents: number) => {
      if (!draftId) return
      if (!key.current) key.current = operationKey()
      setState({ phase: 'starting', problems: [], message: null, conflictRevision: null })
      try {
        const result = await api.startDraft(
          draftId,
          { expected_revision: expectedRevision, maximum_cost_cents: maximumCostCents },
          key.current,
        )
        if (settle(result)) return
        checking()
      } catch (reason) {
        if (!(reason instanceof ApiError)) {
          // The request never returned an answer, so the start may or may not
          // have committed. Ask the server, do not offer another start.
          checking()
          return
        }
        if (reason.latestRevision !== undefined) {
          setState({
            phase: 'idle',
            problems: [],
            message: null,
            conflictRevision: reason.latestRevision,
          })
          return
        }
        if (reason.status >= 500) {
          checking()
          return
        }
        setState({
          phase: 'idle',
          problems: reason.problems,
          message:
            reason.problems.length > 0
              ? null
              : (reason.category && REFUSALS[reason.category]) ??
                'This production cannot start yet.',
          conflictRevision: null,
        })
      }
    },
    [checking, draftId, settle],
  )

  const clearConflict = useCallback(
    () => setState(current => ({ ...current, conflictRevision: null })),
    [],
  )

  return { ...state, start, clearConflict }
}
