import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { phaseOf } from '../pipelineShape'

describe('phaseOf', () => {
  it('finds a state in the API-provided pipeline shape', () => {
    expect(phaseOf({
      phases: [{ key: 'production', label: 'Production', states: ['visualizing'] }],
      gates: {},
      terminal: [],
    }, 'visualizing')).toBe('production')
  })

  it('addresses the stream endpoint through the project ID and stream key', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({}),
    }))

    await api.setStreamEnabled('project-a', 'youtube_longform', true)

    expect(fetch).toHaveBeenCalledWith(
      '/api/projects/project-a/streams/youtube_longform',
      expect.objectContaining({ method: 'PATCH', credentials: 'include' }),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })
})
