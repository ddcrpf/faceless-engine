import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import VideoStatus from '../VideoStatus'

vi.mock('../../../lib/pipelineShape', () => ({
  usePipelineShape: () => ({
    loading: false,
    shape: {
      phases: [{ key: 'production', label: 'Production', states: ['visualizing'] }],
      gates: {}, terminal: [],
    },
  }),
}))

const video = {
  id: 'v1', state: 'visualizing', form_key: 'object', channel_id: 'ch1', channel_name: 'History',
  updated_at: '2026-08-20T00:00:00Z', title: 'Test', connected_platforms: [], cost_cents: 178,
  health: 'blocked' as const, phase: 'production', attempts: 3,
  blocked_reason: 'Replicate 402 Payment Required', next_attempt_at: '2026-08-20T16:28:44Z',
  next_gate: null, eta_seconds: null, eta_confidence: 'none' as const,
}

describe('VideoStatus', () => {
  it('shows a blocked reason instead of an estimate', () => {
    render(<VideoStatus video={video} />)

    expect(screen.getByText('Replicate 402 Payment Required')).toBeInTheDocument()
    expect(screen.queryByText(/to /)).not.toBeInTheDocument()
  })
})
