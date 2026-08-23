import { useEffect, useState } from 'react'
import { Navigate, Outlet } from 'react-router-dom'
import { ApiError, api } from '../../lib/api'

type SessionState = 'checking' | 'authenticated' | 'unauthenticated' | 'error'

export default function RequireAuth() {
  const [sessionState, setSessionState] = useState<SessionState>('checking')

  useEffect(() => {
    let current = true

    api.me()
      .then(() => current && setSessionState('authenticated'))
      .catch(error => {
        if (!current) return
        setSessionState(error instanceof ApiError && error.status === 401 ? 'unauthenticated' : 'error')
      })

    return () => { current = false }
  }, [])

  if (sessionState === 'unauthenticated') return <Navigate to="/login" replace />

  if (sessionState === 'error') {
    return (
      <div className="flex min-h-screen items-center justify-center px-6 text-center">
        <div className="max-w-md border-l-2 border-error pl-4 text-left">
          <p className="font-mono text-[11px] uppercase tracking-[0.12em] text-error">Session check failed</p>
          <h1 className="mt-3 font-display text-3xl text-ink">The production desk is unavailable.</h1>
          <p className="mt-3 text-sm leading-6 text-on-surface-variant">
            Check the connection and refresh. No review action was sent.
          </p>
        </div>
      </div>
    )
  }

  if (sessionState === 'checking') {
    return <div className="flex min-h-screen items-center justify-center text-sm text-on-surface-variant">Checking session…</div>
  }

  return <Outlet />
}
