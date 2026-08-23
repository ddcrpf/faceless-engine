interface UnavailablePanelProps {
  title: string
  endpoint: string
  detail?: string
}

export default function UnavailablePanel({ title, endpoint, detail }: UnavailablePanelProps) {
  return (
    <section className="rounded-xl border border-outline-variant bg-surface-container-lowest p-6 sm:p-8">
      <p className="font-display text-3xl text-ink">{title}</p>
      <p className="mt-3 max-w-2xl text-sm leading-6 text-on-surface-variant">
        {detail ?? 'This screen is part of the production workspace, but its project-scoped data contract has not been built yet.'}
      </p>
      <div className="mt-6 border-t border-outline-variant pt-4">
        <p className="text-sm font-medium text-ink">Data not available yet</p>
        <p className="mt-1 font-mono text-xs text-outline">Required API: {endpoint}</p>
      </div>
    </section>
  )
}
