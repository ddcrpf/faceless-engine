import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import UnavailablePanel from './UnavailablePanel'

describe('UnavailablePanel', () => {
  it('makes missing backend data explicit instead of rendering preview content', () => {
    render(<UnavailablePanel title="Comments" endpoint="GET /api/projects/:id/comments" />)

    expect(screen.getByText('Data not available yet')).toBeInTheDocument()
    expect(screen.getByText(/GET \/api\/projects\/:id\/comments/)).toBeInTheDocument()
    expect(screen.queryByText(/preview/i)).not.toBeInTheDocument()
  })
})
