import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import Approvals from './Approvals'

const apiMock = vi.hoisted(() => ({
  gate1: vi.fn(), gate2: vi.fn(), gate25: vi.fn(), gate3: vi.fn(), gateAction: vi.fn(),
}))
vi.mock('../lib/api', () => ({ api: apiMock }))

describe('Approvals', () => {
  it('labels human gates as one global queue and sends a supported approval action', async () => {
    apiMock.gate1.mockResolvedValue([{ id: 'topic-1', title: 'A ready topic', angle: 'A clear angle', why_now: null, created_at: '2026-08-20T00:00:00Z' }])
    apiMock.gate2.mockResolvedValue({ videos: [], skeletons: [] })
    apiMock.gate25.mockResolvedValue([])
    apiMock.gate3.mockResolvedValue([])
    apiMock.gateAction.mockResolvedValue({ new_state: 'topic_approved' })
    const user = userEvent.setup()

    render(<Approvals />, { wrapper: MemoryRouter })

    expect(await screen.findByText('Human gates across projects you can access')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(apiMock.gateAction).toHaveBeenCalledWith('topic-1', { action: 'approve' }))
  })
})
