import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ChannelCard from './ChannelCard'
import type { Channel } from '../../lib/api'

// vite.config.ts does not set test.globals, so RTL's auto-cleanup (which
// checks for a global afterEach) never registers -- do it explicitly since
// this file now renders more than once.
afterEach(cleanup)

const pausedChannel: Channel = {
  id: 'hist-en',
  display_name: 'History, Animated',
  niche_key: 'history-animation',
  active: false,
  status: 'paused',
  timezone: 'UTC',
  weekly_target: 7,
  cadence: {},
  monthly_budget_cents: null,
  storage_prefix: 'channels/hist-en',
  connected_platforms: [],
  created_at: '2026-08-15T00:00:00Z',
}

describe('ChannelCard', () => {
  it('offers connection setup when a paused channel cannot pass preflight', () => {
    render(<ChannelCard channel={pausedChannel} onSetup={vi.fn()} onResume={vi.fn()} />)

    expect(screen.getByRole('button', { name: 'Manage connection' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument()
  })

  it('counts platforms from connected_platforms, not the dead platform_accounts column', () => {
    const connectedChannel: Channel = { ...pausedChannel, connected_platforms: ['youtube'] }
    render(<ChannelCard channel={connectedChannel} onSetup={vi.fn()} onResume={vi.fn()} />)

    const platformsLabel = screen.getByText('Platforms')
    expect(platformsLabel.nextElementSibling).toHaveTextContent('1')
  })
})
