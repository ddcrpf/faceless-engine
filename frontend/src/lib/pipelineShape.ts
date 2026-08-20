import { useEffect, useState } from 'react'
import { api, PipelineShape } from './api'

let cachedShape: PipelineShape | null = null
let pendingShape: Promise<PipelineShape> | null = null

function loadShape(): Promise<PipelineShape> {
  if (cachedShape) return Promise.resolve(cachedShape)
  pendingShape ??= api.pipelineShape().then(shape => {
    cachedShape = shape
    return shape
  }).finally(() => {
    pendingShape = null
  })
  return pendingShape
}

export function usePipelineShape() {
  const [shape, setShape] = useState<PipelineShape | null>(cachedShape)

  useEffect(() => {
    loadShape().then(setShape).catch(() => setShape(null))
  }, [])

  return { shape, loading: shape === null }
}

export function phaseOf(shape: PipelineShape, state: string): string | undefined {
  return shape.phases.find(phase => phase.states.includes(state))?.key
}
