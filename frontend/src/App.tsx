import { Routes, Route, Navigate } from 'react-router-dom'
import { Suspense, lazy } from 'react'
import RequireAuth from './components/auth/RequireAuth'

const Layout = lazy(() => import('./components/layout/Layout'))
const Login = lazy(() => import('./pages/Login'))
const Overview = lazy(() => import('./pages/Overview'))
const Kanban = lazy(() => import('./pages/Kanban'))
const Approvals = lazy(() => import('./pages/Approvals'))
const Workspace = lazy(() => import('./pages/Workspace'))
const Channels = lazy(() => import('./pages/Channels'))
const Analytics = lazy(() => import('./pages/Analytics'))

export default function App() {
  return (
    <Suspense fallback={<div className="flex items-center justify-center h-screen text-on-surface-variant">Loading...</div>}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<RequireAuth />}>
          <Route element={<Layout />}>
            <Route index element={<Overview />} />
            <Route path="kanban" element={<Kanban />} />
            <Route path="approvals" element={<Approvals />} />
            <Route path="workspace/:videoId" element={<Workspace />} />
            <Route path="channels" element={<Channels />} />
            <Route path="analytics" element={<Analytics />} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  )
}
