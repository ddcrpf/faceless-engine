import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import Approvals from './Approvals'

const apiMock = vi.hoisted(() => ({
  gate1: vi.fn(),
  gate2: vi.fn(),
  gate25: vi.fn(),
  gate3: vi.fn(),
  gateAction: vi.fn(),
  logout: vi.fn(),
}))

vi.mock('../lib/api', () => ({ api: apiMock }))

describe('Approvals', () => {
  it('offers a destructive Kill action at the script-review gate', async () => {
    apiMock.gate1.mockResolvedValue([])
    apiMock.gate2.mockResolvedValue({
      videos: [{
        id: 'script-1',
        form_key: 'mystery_reveal',
        title: 'A script ready to kill',
        script: {
          id: 1, video_id: 'script-1', n: 1, source: 'ai_draft', body: 'Draft',
          hook: null, beats: null, word_count: 1, est_duration_s: 1,
          human_note: null, cost_cents: null,
        },
        fact_checks: [],
        blocking_count: 0,
      }],
      skeletons: [],
    })
    apiMock.gate25.mockResolvedValue([])
    apiMock.gate3.mockResolvedValue([])

    const user = userEvent.setup()
    render(<Approvals />, { wrapper: MemoryRouter })

    await user.click(await screen.findByText('A script ready to kill'))

    expect(screen.getByRole('button', { name: 'Kill' })).toBeInTheDocument()
  })
})
