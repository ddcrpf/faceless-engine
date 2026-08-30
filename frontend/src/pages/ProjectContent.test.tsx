import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../lib/api'
import ProjectContent from './ProjectContent'

const apiMock = vi.hoisted(() => ({
  project: vi.fn(),
  production: vi.fn(),
  adjustProductionAuthorization: vi.fn(),
  logout: vi.fn(),
}))
vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return { ...actual, api: apiMock }
})

const project = {
  id: 'project-1',
  display_name: 'Salt histories',
  platform: 'youtube' as const,
  timezone: 'UTC',
  monthly_budget_cents: 50000,
  status: 'active',
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
  connection: null,
}

function renderAt() {
  return render(
    <MemoryRouter initialEntries={['/p/project-1/content/video-1']}>
      <Routes>
        <Route path="/p/:projectId/content/:itemId" element={<ProjectContent />} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  apiMock.project.mockResolvedValue(project)
})

describe('ProjectContent', () => {
  it('opens the production a brief started, in creator language', async () => {
    apiMock.production.mockResolvedValue({
      video_id: 'video-1',
      title: 'भारत की पहली रेल',
      status: 'queued_for_writing',
      destination: { platform: 'youtube', account_id: 'UC-1', account_handle: '@salthistories', verified_at: '2026-08-02T00:00:00Z' },
      draft: { revision: 4, source: 'creator_brief' },
      incurred_cost_cents: 0,
      authorization: { maximum_cents: 900, held: false, hold_kind: null },
      attention_required: false,
    })
    renderAt()

    expect(await screen.findByRole('heading', { name: 'भारत की पहली रेल' })).toBeInTheDocument()
    expect(screen.getByText('Queued for writing')).toBeInTheDocument()
    expect(screen.getByText('@salthistories')).toBeInTheDocument()
    expect(screen.getByText('$0.00')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/video-1|queued_for_writing/)
  })

  it('says plainly when a production needs a person', async () => {
    apiMock.production.mockResolvedValue({
      video_id: 'video-1',
      title: 'भारत की पहली रेल',
      status: 'needs_attention',
      destination: {},
      draft: { revision: 4, source: 'creator_brief' },
      incurred_cost_cents: 250,
      authorization: { maximum_cents: 900, held: false, hold_kind: null },
      attention_required: true,
    })
    renderAt()

    expect(await screen.findByText('Needs attention')).toBeInTheDocument()
    expect(screen.getByText('$2.50')).toBeInTheDocument()
  })

  it('states plainly when this item is not a production started from a brief', async () => {
    apiMock.production.mockRejectedValue(new ApiError(404, '404: production not found'))
    renderAt()

    expect(await screen.findByText(/could not be opened/i)).toBeInTheDocument()
  })

  it('raises the maximum and releases the anomaly pause as one action', async () => {
    apiMock.production.mockResolvedValue({
      video_id: 'video-1',
      title: 'भारत की पहली रेल',
      status: 'writing',
      destination: { platform: 'youtube', account_handle: '@salthistories' },
      draft: { revision: 3, source: 'creator_brief' },
      incurred_cost_cents: 850,
      attention_required: true,
      authorization: { maximum_cents: 900, held: true, hold_kind: 'single_video_pause' },
    })
    apiMock.adjustProductionAuthorization.mockResolvedValue({
      maximum_cents: 1500,
      previous_maximum_cents: 900,
      single_video_pause_released: true,
      hold_cleared: true,
      project_item_limit_cents: 5000,
      above_project_item_limit: false,
    })
    const user = userEvent.setup()
    renderAt()

    await user.clear(await screen.findByLabelText(/new maximum for this video/i))
    await user.type(screen.getByLabelText(/new maximum for this video/i), '15')
    await user.click(screen.getByRole('button', { name: /authorize more and continue/i }))

    await waitFor(() =>
      expect(apiMock.adjustProductionAuthorization).toHaveBeenCalledWith('video-1', {
        current_maximum_cents: 900,
        new_maximum_cents: 1500,
      }),
    )
    expect(apiMock.production).toHaveBeenCalledTimes(2)
  })
})
