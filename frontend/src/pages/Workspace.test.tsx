import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Workspace from './Workspace'
import { ApiError } from '../lib/api'

// RTL's global auto-cleanup now registers via vitest globals: true.
// This explicit call is now redundant but kept for clarity since the file renders multiple times.
afterEach(cleanup)

const apiMock = vi.hoisted(() => ({
  videos: vi.fn(),
  asset: vi.fn(),
  pipelineShape: vi.fn(),
}))
vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return { ...actual, api: apiMock }
})

const video = {
  id: 'v1',
  state: 'render_review',
  form_key: 'object_as_lens',
  channel_id: 'ch1',
  channel_name: 'Test Channel',
  updated_at: '2026-08-01T00:00:00Z',
  title: 'Test Video',
  connected_platforms: [],
  cost_cents: 0,
  health: 'waiting' as const,
  phase: 'ready',
  attempts: 0,
  blocked_reason: null,
  next_attempt_at: null,
  next_gate: null,
  eta_seconds: null,
  eta_confidence: 'none' as const,
}

function renderWorkspace() {
  return render(
    <MemoryRouter initialEntries={['/workspace/v1']}>
      <Routes>
        <Route path="/workspace/:videoId" element={<Workspace />} />
      </Routes>
    </MemoryRouter>,
  )
}

function renderProjectContentWorkspace() {
  return render(
    <MemoryRouter initialEntries={['/p/project-1/content/content-1']}>
      <Routes>
        <Route path="/p/:projectId/content/:itemId" element={<Workspace />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('Workspace render-asset states', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMock.videos.mockResolvedValue([video])
    apiMock.pipelineShape.mockResolvedValue({ phases: [], gates: {}, terminal: [] })
  })

  it('plays the render when the asset loads (ok)', async () => {
    apiMock.asset.mockResolvedValue({ url: 'https://example.com/render.mp4' })
    renderWorkspace()

    expect(await screen.findByText('Test Video')).toBeInTheDocument()
    expect(document.querySelector('video')).toHaveAttribute(
      'src', 'https://example.com/render.mp4',
    )
    expect(screen.queryByText('No render available yet')).not.toBeInTheDocument()
    expect(screen.queryByText('Asset exists but could not be loaded')).not.toBeInTheDocument()
  })

  it('shows the empty state when no asset row exists (404 / absent)', async () => {
    apiMock.asset.mockRejectedValue(new ApiError(404, '404: Asset not found'))
    renderWorkspace()

    expect(await screen.findByText('No render available yet')).toBeInTheDocument()
    expect(document.querySelector('video')).not.toBeInTheDocument()
    expect(screen.queryByText('Asset exists but could not be loaded')).not.toBeInTheDocument()
  })

  it('shows a visible warning -- not the empty state -- when storage is unreachable (503)', async () => {
    // Both the render and voice asset fetches fail identically here, so the
    // warning legitimately appears twice (Canvas Preview + Voice Track).
    apiMock.asset.mockRejectedValue(new ApiError(503, '503: storage not configured'))
    renderWorkspace()

    expect(await screen.findAllByText('Asset exists but could not be loaded')).toHaveLength(2)
    expect(screen.queryByText('No render available yet')).not.toBeInTheDocument()
    expect(document.querySelector('video')).not.toBeInTheDocument()
  })

  it('labels an uncontracted project content item as unavailable', async () => {
    apiMock.videos.mockResolvedValue([])
    apiMock.asset.mockRejectedValue(new ApiError(404, '404: Asset not found'))
    renderProjectContentWorkspace()

    expect(await screen.findByText('Content data not available yet')).toBeInTheDocument()
    expect(screen.getByText(/GET \/api\/projects\/:id\/content\/:itemId/)).toBeInTheDocument()
    expect(screen.queryByText('Video not found')).not.toBeInTheDocument()
  })
})
