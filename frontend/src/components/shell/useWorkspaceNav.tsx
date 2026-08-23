import { BarChart3, CalendarDays, Clapperboard, LayoutList, MessageSquare, PenLine, ShieldCheck, SlidersHorizontal, Sparkles } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import type { ShellNavItem } from './AppShell'

export type WorkspaceNavKey = 'overview' | 'planner' | 'composer' | 'workspace' | 'analytics' | 'comments' | 'settings' | 'references'

export function useWorkspaceNav(projectId: string, active: WorkspaceNavKey): ShellNavItem[] {
  const navigate = useNavigate()
  return [
    { key: 'overview', label: 'Project overview', icon: <LayoutList size={15} />, active: active === 'overview', onSelect: () => navigate(`/p/${projectId}`) },
    { key: 'planner', label: 'Content planner', icon: <CalendarDays size={15} />, active: active === 'planner', onSelect: () => navigate(`/p/${projectId}/planner`) },
    { key: 'composer', label: 'Content composer', icon: <PenLine size={15} />, active: active === 'composer', onSelect: () => navigate(`/p/${projectId}/composer`) },
    { key: 'workspace', label: 'Content workspace', icon: <Clapperboard size={15} />, hint: 'from planner', active: active === 'workspace', disabled: active !== 'workspace' },
    { key: 'analytics', label: 'Analytics', icon: <BarChart3 size={15} />, active: active === 'analytics', onSelect: () => navigate(`/p/${projectId}/analytics`) },
    { key: 'comments', label: 'Comments', icon: <MessageSquare size={15} />, active: active === 'comments', onSelect: () => navigate(`/p/${projectId}/comments`) },
    { key: 'settings', label: 'Creative settings', icon: <SlidersHorizontal size={15} />, active: active === 'settings', onSelect: () => navigate(`/p/${projectId}/settings`) },
    { key: 'references', label: 'References', icon: <Sparkles size={15} />, active: active === 'references', onSelect: () => navigate(`/p/${projectId}/references`) },
    { key: 'gates', label: 'Human gates', icon: <ShieldCheck size={15} />, onSelect: () => navigate('/approvals') },
  ]
}
