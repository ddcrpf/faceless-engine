import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AwaitingContract } from './States'

describe('AwaitingContract', () => {
  it('shows missing API data honestly without preview content', () => {
    render(
      <AwaitingContract
        what="The project analytics cockpit"
        endpointNote="Needs a contract: GET /api/projects/:id/analytics"
      />,
    )

    expect(screen.getByText('Not available from API')).toBeInTheDocument()
    expect(screen.getByText(/The project analytics cockpit has no Phase-1 backend contract yet/)).toBeInTheDocument()
    expect(screen.getByText(/GET \/api\/projects\/:id\/analytics/)).toBeInTheDocument()
    expect(screen.queryByText(/preview/i)).not.toBeInTheDocument()
  })
})
