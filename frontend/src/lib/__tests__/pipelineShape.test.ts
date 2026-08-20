import { describe, expect, it } from 'vitest'
import { phaseOf } from '../pipelineShape'

describe('phaseOf', () => {
  it('finds a state in the API-provided pipeline shape', () => {
    expect(phaseOf({
      phases: [{ key: 'production', label: 'Production', states: ['visualizing'] }],
      gates: {},
      terminal: [],
    }, 'visualizing')).toBe('production')
  })
})
