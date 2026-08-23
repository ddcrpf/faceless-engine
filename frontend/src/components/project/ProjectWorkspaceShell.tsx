import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { AppShell, Slate } from '../shell/AppShell'
import { useWorkspaceNav, type WorkspaceNavKey } from '../shell/useWorkspaceNav'
import type { Project } from '../../lib/api'

export function ProjectWorkspaceShell({ project, active, children, inspector }: { project: Project; active: WorkspaceNavKey; children: ReactNode; inspector?: ReactNode }) {
  const nav = useWorkspaceNav(project.id, active)
  return <AppShell nav={nav} inspector={inspector} slate={<Slate projectName={project.display_name} platform={project.platform} accountHandle="No account linked" meta={<div className="flex flex-wrap items-center gap-x-4 gap-y-2"><Link to="/" className="technical text-muted-foreground hover:text-foreground">← All projects</Link><span className="technical text-muted-foreground">{project.id}</span></div>} />}>{children}</AppShell>
}

export function ContractInspector({ contracts }: { contracts: string[] }) {
  return <div className="px-5 py-8"><p className="technical text-muted-foreground">Inspector</p><p className="mt-4 text-sm text-muted-foreground">Provider metadata, prompts, seeds and job logs appear here when their production contract is available.</p><div className="hairline-t mt-6 pt-6"><p className="technical text-muted-foreground">Contracts in use</p><ul className="mt-3 space-y-2">{contracts.map(contract => <li key={contract} className="technical text-accent">{contract}</li>)}</ul></div></div>
}
