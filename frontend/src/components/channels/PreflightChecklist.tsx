import type { PreflightProblem } from '../../lib/api'

export default function PreflightChecklist({ problems }: { problems: PreflightProblem[] }) {
  if (problems.length === 0) {
    return (
      <div className="rounded-xl border border-tertiary/25 bg-tertiary-fixed/25 p-4 text-sm text-on-tertiary-fixed-variant">
        All launch checks passed.
      </div>
    )
  }
  return (
    <div className="space-y-2">
      {problems.map((problem, index) => (
        <div key={`${problem.where}-${index}`} className={`rounded-lg border px-3 py-2.5 text-sm ${
          problem.severity === 'error'
            ? 'border-error/25 bg-error-container/45 text-on-error-container'
            : 'border-outline-variant bg-surface-container-low text-on-surface-variant'
        }`}>
          <span className="font-semibold capitalize">{problem.where}</span>
          <span className="mx-2 opacity-40">/</span>{problem.message}
        </div>
      ))}
    </div>
  )
}
