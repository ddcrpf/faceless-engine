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

    expect(screen.getByText('Planned capability')).toBeInTheDocument()
    expect(screen.getByText(/The project analytics cockpit will appear when its product phase is complete/)).toBeInTheDocument()
    expect(screen.getByText(/GET \/api\/projects\/:id\/analytics/)).toBeInTheDocument()
    expect(screen.queryByText(/preview/i)).not.toBeInTheDocument()
  })
})
