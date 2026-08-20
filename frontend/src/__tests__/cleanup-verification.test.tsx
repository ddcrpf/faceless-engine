import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

// Minimal component to verify cleanup between test cases.
function TestComponent() {
  return <div>test marker: unique-text</div>
}

describe('cleanup between renders (verification)', () => {
  it('renders the component once', () => {
    render(<TestComponent />)
    const matches = screen.getAllByText(/test marker/)
    expect(matches).toHaveLength(1)
  })

  it('renders the component again without DOM leak from case 1', () => {
    render(<TestComponent />)
    // With globals: true enabled, RTL's auto-cleanup runs afterEach,
    // so the component from the previous test is removed. Without it,
    // this would find 2 matches (one stale, one fresh).
    const matches = screen.getAllByText(/test marker/)
    expect(matches).toHaveLength(1)
  })
})
