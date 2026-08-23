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
const ProjectSwitcher = lazy(() => import('./pages/ProjectSwitcher'))
const ProjectSurface = lazy(() => import('./pages/ProjectSurface'))
const ProjectContent = lazy(() => import('./pages/ProjectContent'))

export default function App() {
  return (
    <Suspense fallback={<div className="flex items-center justify-center h-screen text-on-surface-variant">Loading...</div>}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<RequireAuth />}>
          <Route index element={<ProjectSwitcher />} />
          <Route path="p/:projectId" element={<ProjectSurface surface="overview" />} />
          <Route path="p/:projectId/planner" element={<ProjectSurface surface="planner" />} />
          <Route path="p/:projectId/composer" element={<ProjectSurface surface="composer" />} />
          <Route path="p/:projectId/analytics" element={<ProjectSurface surface="analytics" />} />
          <Route path="p/:projectId/comments" element={<ProjectSurface surface="comments" />} />
          <Route path="p/:projectId/references" element={<ProjectSurface surface="references" />} />
          <Route path="p/:projectId/settings" element={<ProjectSurface surface="settings" />} />
          <Route path="p/:projectId/content/:itemId" element={<ProjectContent />} />
          <Route path="approvals" element={<Approvals />} />
          <Route element={<Layout />}>
            <Route path="overview" element={<Overview />} />
            <Route path="kanban" element={<Kanban />} />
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
