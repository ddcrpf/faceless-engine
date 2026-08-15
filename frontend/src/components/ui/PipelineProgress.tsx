interface PipelineProgressProps {
  currentState: string
}

const PIPELINE_STAGES = [
  { label: 'Topic',    states: ['topic_proposed', 'topic_approved'] },
  { label: 'Script',   states: ['script_draft', 'script_ready', 'script_review', 'script_approved'] },
  { label: 'Voice',    states: ['voice_generating', 'voice_ready', 'voice_review', 'voice_approved'] },
  { label: 'Visuals',  states: ['visual_generating', 'visual_done'] },
  { label: 'Render',   states: ['render_review', 'render_approved'] },
  { label: 'Schedule', states: ['scheduling', 'scheduled'] },
  { label: 'Publish',  states: ['publishing', 'published'] },
  { label: 'Failed',   states: ['failed'] },
]

function getCurrentStageIndex(state: string): number {
  return PIPELINE_STAGES.findIndex(s => s.states.includes(state))
}

export default function PipelineProgress({ currentState }: PipelineProgressProps) {
  const currentIndex = getCurrentStageIndex(currentState)
  const isFailed = currentState === 'failed'

  return (
    <div className="flex flex-wrap items-center mt-3">
      {PIPELINE_STAGES.map((stage, index) => {
        const isLast = index === PIPELINE_STAGES.length - 1
        const isCurrent = index === currentIndex
        const isCompleted = currentIndex > -1 && index < currentIndex && !isFailed
        const isFailedStage = stage.label === 'Failed' && isFailed

        let labelClass = ''
        if (isFailedStage) {
          labelClass = 'text-error border-b-2 border-error pb-1 font-bold'
        } else if (isCurrent) {
          labelClass = 'text-artsy-pink font-bold border-b-2 border-artsy-pink pb-1 flex items-center gap-1'
        } else if (isCompleted) {
          labelClass = 'text-on-surface-variant hover:text-creative-lavender cursor-pointer transition-colors'
        } else {
          labelClass = 'opacity-50 cursor-not-allowed text-on-surface-variant'
        }

        return (
          <span key={stage.label} className="flex items-center">
            <span className={labelClass}>
              {isCurrent && !isFailed && (
                <span className="material-symbols-outlined text-sm leading-none">movie_creation</span>
              )}
              {stage.label}
            </span>
            {!isLast && (
              <span className="material-symbols-outlined text-xs mx-2 opacity-50">arrow_forward_ios</span>
            )}
          </span>
        )
      })}
    </div>
  )
}
