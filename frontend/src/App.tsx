import { Routes, Route, Navigate } from 'react-router-dom'
import { Suspense, lazy } from 'react'
import RequireAuth from './components/auth/RequireAuth'

const Login = lazy(() => import('./pages/Login'))
const Kanban = lazy(() => import('./pages/Kanban'))
const Approvals = lazy(() => import('./pages/Approvals'))
const Channels = lazy(() => import('./pages/Channels'))
const ProjectSwitcher = lazy(() => import('./pages/ProjectSwitcher'))
const ProjectSurface = lazy(() => import('./pages/ProjectSurface'))
const ProjectContent = lazy(() => import('./pages/ProjectContent'))
const CreateVideo = lazy(() => import('./pages/CreateVideo'))
const SystemHealth = lazy(() => import('./pages/SystemHealth'))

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
          <Route path="p/:projectId/references" element={<ProjectSurface surface="references" />} />
          <Route path="p/:projectId/settings" element={<ProjectSurface surface="settings" />} />
          <Route path="p/:projectId/create" element={<CreateVideo />} />
          <Route path="p/:projectId/drafts/:draftId" element={<CreateVideo />} />
          <Route path="p/:projectId/content/:itemId" element={<ProjectContent />} />
          <Route path="system-health" element={<SystemHealth />} />
          <Route path="approvals" element={<Approvals />} />
          <Route path="overview" element={<Navigate to="/" replace />} />
          <Route path="kanban" element={<Kanban />} />
          <Route path="workspace/:videoId" element={<Navigate to="/kanban" replace />} />
          <Route path="channels" element={<Channels />} />
          <Route path="analytics" element={<Navigate to="/" replace />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  )
}
