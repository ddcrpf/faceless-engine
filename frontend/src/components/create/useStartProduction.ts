// One start operation key per draft, held for exactly as long as the outcome
// is unknown.
//
// A lost response is not a failed start. While the outcome is uncertain -- a
// transport failure, a 5xx, or an accepted-but-unfinished start -- the flow
// polls that one key, because creating a second production is never the
// recovery. Once the server gives a determinate answer the key is retired,
// including when the answer is a refusal: the brief is then corrected, its
// revision moves, and replaying the spent key would fail the server's
// request-hash check and be reported to the creator as a production that
// already started.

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

  // Retiring the key is what makes the next Start a new attempt rather than a
  // replay of a spent one.
  const release = useCallback(() => {
    key.current = null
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
          release()
          setState({
            phase: 'idle',
            problems: [],
            message: REFUSALS.try_again_safely,
            conflictRevision: null,
          })
          return
        }
        if (reason instanceof ApiError && reason.status === 404) {
          release()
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
  }, [release, settle])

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
          release()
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
        // Every remaining answer is a determinate 4xx: the server decided, and
        // nothing was recorded that a replay could return.
        release()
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
    [checking, draftId, release, settle],
  )

  const clearConflict = useCallback(
    () => setState(current => ({ ...current, conflictRevision: null })),
    [],
  )

  return { ...state, start, clearConflict }
}
