import { FactCheck } from '../../lib/api'

interface FactCheckPanelProps {
  factChecks: FactCheck[]
}

function verdictBorderClass(verdict: FactCheck['verdict']): string {
  switch (verdict) {
    case 'supported':    return 'border-l-2 border-tertiary'
    case 'disputed':     return 'border-l-2 border-error'
    case 'unsupported':  return 'border-l-2 border-orange-400'
    case 'unverifiable': return 'border-l-2 border-outline'
  }
}

function verdictLabel(verdict: FactCheck['verdict']): string {
  switch (verdict) {
    case 'supported':    return 'Supported'
    case 'disputed':     return 'Disputed'
    case 'unsupported':  return 'Unsupported'
    case 'unverifiable': return 'Unverifiable'
  }
}

function verdictTextClass(verdict: FactCheck['verdict']): string {
  switch (verdict) {
    case 'supported':    return 'text-tertiary'
    case 'disputed':     return 'text-error'
    case 'unsupported':  return 'text-orange-500'
    case 'unverifiable': return 'text-outline'
  }
}

export default function FactCheckPanel({ factChecks }: FactCheckPanelProps) {
  if (factChecks.length === 0) {
    return (
      <div className="text-sm text-on-surface-variant italic px-1">
        No fact-check results
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-2">
      {factChecks.map(fc => (
        <div
          key={fc.id}
          className={`bg-surface-container-low rounded pl-3 pr-3 py-2 ${verdictBorderClass(fc.verdict)}`}
        >
          <div className="flex items-center justify-between gap-2 mb-1">
            <span className={`text-xs font-semibold uppercase tracking-wide ${verdictTextClass(fc.verdict)}`}>
              {verdictLabel(fc.verdict)}
            </span>
            {fc.confidence !== null && (
              <span className="text-xs text-on-surface-variant">
                {Math.round(fc.confidence * 100)}%
              </span>
            )}
          </div>
          <p className="text-sm text-ink leading-snug mb-1">{fc.claim}</p>
          {fc.evidence && (
            <p className="text-xs text-on-surface-variant leading-snug">{fc.evidence}</p>
          )}
        </div>
      ))}
    </div>
  )
}
