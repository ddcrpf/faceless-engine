import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PublicationReconciliation from './PublicationReconciliation'

// RTL's global auto-cleanup now registers via vitest globals: true.
// This explicit call is now redundant but kept for clarity during transition.
afterEach(cleanup)

const operation = {
  id: 17,
  channel_id: 'history-en',
  channel_name: 'History EN',
  platform: 'youtube',
  title: 'The map that changed a border',
  marker_suffix: 'a1b2c3d4',
  safe_reason: 'youtube.marker_not_found',
  upload_started_at: '2026-08-16T05:00:00Z',
  attempt_count: 3,
  account_id: 'UC123',
  account_handle: '@history',
}

const apiMock = vi.hoisted(() => ({
  publicationReconciliation: vi.fn(),
  reconcilePublication: vi.fn(),
  resolvePublicationFound: vi.fn(),
  retryPublicationWithRisk: vi.fn(),
  abandonPublication: vi.fn(),
}))
vi.mock('../../lib/api', () => ({ api: apiMock }))

describe('PublicationReconciliation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMock.publicationReconciliation.mockResolvedValue([operation])
    apiMock.reconcilePublication.mockResolvedValue({ ok: true, state: 'live' })
    apiMock.retryPublicationWithRisk.mockResolvedValue({ ok: true, state: 'pending' })
  })

  it('renders safe evidence without credential or session material', async () => {
    render(<PublicationReconciliation />)

    expect(await screen.findByText('The map that changed a border')).toBeInTheDocument()
    expect(screen.getByText('@history')).toBeInTheDocument()
    expect(screen.getByText(/a1b2c3d4/)).toBeInTheDocument()
    expect(screen.getByText(/3 attempts/)).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('session_uri')
    expect(document.body).not.toHaveTextContent('refresh_token')
  })

  it('rechecks once and refreshes the queue', async () => {
    const user = userEvent.setup()
    apiMock.publicationReconciliation
      .mockResolvedValueOnce([operation])
      .mockResolvedValueOnce([])
    render(<PublicationReconciliation />)

    await user.click(await screen.findByRole('button', { name: 'Check YouTube again' }))

    await waitFor(() => expect(apiMock.reconcilePublication).toHaveBeenCalledWith(17))
    expect(apiMock.publicationReconciliation).toHaveBeenCalledTimes(2)
    expect(await screen.findByText('No publication incidents need review.')).toBeInTheDocument()
  })

  it('requires explicit duplicate-risk confirmation and account identity', async () => {
    const user = userEvent.setup()
    apiMock.publicationReconciliation
      .mockResolvedValueOnce([operation])
      .mockResolvedValueOnce([])
    render(<PublicationReconciliation />)

    await user.click(await screen.findByRole('button', { name: 'Authorize risk retry' }))
    const submit = screen.getByRole('button', { name: 'Authorize possible duplicate' })
    expect(submit).toBeDisabled()
    await user.type(screen.getByLabelText('Verified account ID'), 'UC123')
    await user.type(
      screen.getByLabelText('Confirmation phrase'),
      'AUTHORIZE POSSIBLE DUPLICATE',
    )
    await user.type(screen.getByLabelText('Reason for retry'), 'Provider cannot prove absence.')
    expect(submit).toBeEnabled()
    await user.click(submit)

    await waitFor(() => expect(apiMock.retryPublicationWithRisk).toHaveBeenCalledWith(17, {
      confirmed_account_id: 'UC123',
      confirmation: 'AUTHORIZE POSSIBLE DUPLICATE',
      note: 'Provider cannot prove absence.',
    }))
  })
})
