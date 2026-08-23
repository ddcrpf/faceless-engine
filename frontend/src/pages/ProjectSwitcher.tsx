import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Project } from '../lib/api'

export default function ProjectSwitcher() {
  const [projects, setProjects] = useState<Project[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => { api.listProjects().then(setProjects).catch(err => setError(String(err))) }, [])

  return <main className="min-h-screen bg-background px-5 py-12 sm:px-10">
    <div className="mx-auto max-w-5xl">
      <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-outline">Faceless Engine · private beta</p>
      <h1 className="mt-3 font-display text-5xl text-ink sm:text-6xl">Your projects</h1>
      <p className="mt-4 max-w-xl text-base leading-7 text-on-surface-variant">Choose the account workspace where you plan, review, and publish content.</p>
      {error && <p className="mt-8 text-sm text-error">Could not load projects: {error}</p>}
      {!error && <div className="mt-10 grid gap-4 md:grid-cols-2">
        {projects.map(project => <Link key={project.id} to={`/p/${project.id}`} className="group rounded-xl border border-outline-variant bg-surface-container-lowest p-6 transition-colors hover:bg-surface-container">
          <p className="font-display text-3xl text-ink">{project.display_name}</p>
          <p className="mt-2 text-sm capitalize text-on-surface-variant">{project.platform} · {project.status}</p>
          <p className="mt-7 text-sm font-medium text-primary group-hover:underline">Open workspace</p>
        </Link>)}
        {projects.length === 0 && <p className="text-sm text-on-surface-variant">No projects are available to this account.</p>}
      </div>}
    </div>
  </main>
}
