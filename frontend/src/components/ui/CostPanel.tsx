import { CostBreakdown } from '../../lib/api'

function money(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`
}

function stageName(kind: string): string {
  return kind.replace(/_/g, ' ').replace(/^./, letter => letter.toUpperCase())
}

export default function CostPanel({ costs }: { costs: CostBreakdown }) {
  return (
    <section className="rounded-xl border border-outline-variant/30 bg-surface-container-lowest p-5">
      <div className="flex items-baseline justify-between gap-4">
        <h3 className="font-headline-md text-headline-md text-ink">Spend</h3>
        <p className="font-display text-xl text-ink">{money(costs.total_cents)}</p>
      </div>
      {costs.by_stage.length === 0 ? (
        <p className="mt-3 text-sm text-on-surface-variant">No spend recorded yet.</p>
      ) : (
        <div className="mt-4 divide-y divide-outline-variant/30">
          {costs.by_stage.map(stage => (
            <div key={stage.kind} className="flex items-center justify-between py-2 text-sm">
              <span className="text-on-surface">{stageName(stage.kind)}</span>
              <span className="text-on-surface-variant">
                {money(stage.cents)} · <span>{money(stage.mean_cents)} / call</span>
              </span>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}
