import { Skeleton } from '../../lib/api'

interface SkeletonVarietyPanelProps {
  currentFormKey: string
  skeletons: Skeleton[]
}

export default function SkeletonVarietyPanel({ currentFormKey, skeletons }: SkeletonVarietyPanelProps) {
  return (
    <div className="bg-surface-container-low rounded border border-outline-variant p-3">
      <div className="flex items-center gap-1.5 mb-3">
        <span className="material-symbols-outlined text-base text-on-surface-variant">timeline</span>
        <span className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">
          Script Structure Tracker
        </span>
      </div>

      <div className="mb-3">
        <p className="text-xs text-on-surface-variant mb-1">Current form</p>
        <span className="inline-block bg-primary/10 text-primary text-xs font-medium px-2 py-0.5 rounded">
          {currentFormKey}
        </span>
      </div>

      <div>
        <p className="text-xs text-on-surface-variant mb-2">Historical Pattern (Last 5)</p>
        {skeletons.length === 0 ? (
          <p className="text-xs text-on-surface-variant italic">No approved scripts yet</p>
        ) : (
          <div className="flex flex-col gap-1.5">
            {skeletons.map(sk => (
              <div key={sk.id} className="flex items-center justify-between gap-2">
                <p className="text-xs text-ink truncate flex-1">{sk.title}</p>
                <span className="text-xs text-outline flex-shrink-0">{sk.form_key}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
