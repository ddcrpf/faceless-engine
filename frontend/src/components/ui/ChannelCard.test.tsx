import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ChannelCard from './ChannelCard'
import type { Channel } from '../../lib/api'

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
  platform_accounts: {},
  created_at: '2026-08-15T00:00:00Z',
}

describe('ChannelCard', () => {
  it('offers connection setup when a paused channel cannot pass preflight', () => {
    render(<ChannelCard channel={pausedChannel} onSetup={vi.fn()} onResume={vi.fn()} />)

    expect(screen.getByRole('button', { name: 'Manage connection' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument()
  })
})
