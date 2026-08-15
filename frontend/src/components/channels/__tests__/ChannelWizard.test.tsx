import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ChannelWizard from '../ChannelWizard'

const credential = {
  platform: 'youtube' as const, status: 'connected' as const, project_id: 'project',
  account_id: 'UC1', account_handle: '@channel', scopes: ['youtube.upload'],
  verified_at: null, refreshed_at: null, expires_at: null, revoked_at: null,
  last_error: null, created_at: '', updated_at: '',
}
const apiMock = vi.hoisted(() => ({
  channel: vi.fn(), importYouTube: vi.fn(), createChannel: vi.fn(), updateChannel: vi.fn(),
  startYouTubeOAuth: vi.fn(), verifyYouTube: vi.fn(), activateChannel: vi.fn(),
}))
vi.mock('../../../lib/api', () => ({ api: apiMock }))

describe('ChannelWizard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    sessionStorage.setItem('faceless-channel-wizard:v1', JSON.stringify({
      step: 3, channelId: 'channel', id: 'channel', display_name: 'Channel',
      niche_key: 'history-animation', timezone: 'UTC', weekly_target: 7,
      cadence: {}, monthly_budget_cents: null,
    }))
    apiMock.channel.mockResolvedValue({
      id: 'channel', credentials: { youtube: credential }, preflight: [],
    })
    apiMock.importYouTube.mockResolvedValue(credential)
  })

  it('renders the seven-step launch rail and clears submitted secrets', async () => {
    const user = userEvent.setup()
    render(<ChannelWizard onClose={() => undefined} onActivated={() => undefined} />)
    expect(screen.getAllByRole('listitem')).toHaveLength(7)
    const fields = screen.getAllByRole('textbox')
    await user.type(fields[0], 'client-id')
    await user.type(fields[1], 'project')
    await user.type(fields[2], 'UC1')
    const passwords = document.querySelectorAll<HTMLInputElement>('input[type="password"]')
    await user.type(passwords[0], 'never-render-this-secret')
    await user.type(passwords[1], 'never-render-this-token')
    await user.click(screen.getByRole('button', { name: 'Import existing access' }))
    await waitFor(() => expect(apiMock.importYouTube).toHaveBeenCalled())
    expect(document.body).not.toHaveTextContent('never-render-this-secret')
    expect(document.body).not.toHaveTextContent('never-render-this-token')
    expect(sessionStorage.getItem('faceless-channel-wizard:v1')).not.toContain('never-render')
  })

  it('sends only OAuth fields accepted by the strict API', async () => {
    const user = userEvent.setup()
    apiMock.startYouTubeOAuth.mockImplementation(() => new Promise(() => undefined))
    render(<ChannelWizard onClose={() => undefined} onActivated={() => undefined} />)
    const fields = screen.getAllByRole('textbox')
    await user.type(fields[0], 'client-id')
    await user.type(fields[1], 'project-id')
    const passwords = document.querySelectorAll<HTMLInputElement>('input[type="password"]')
    await user.type(passwords[0], 'client-secret')
    await user.click(screen.getByRole('button', { name: 'Connect with Google' }))
    await waitFor(() => expect(apiMock.startYouTubeOAuth).toHaveBeenCalledWith('channel', {
      client_id: 'client-id', client_secret: 'client-secret', project_id: 'project-id',
    }))
  })
})
