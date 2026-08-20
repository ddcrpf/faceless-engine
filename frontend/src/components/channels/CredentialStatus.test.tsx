import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import CredentialStatus from './CredentialStatus'

// vite.config.ts does not set test.globals, so RTL's auto-cleanup (which
// checks for a global afterEach) never registers -- do it explicitly since
// this file renders more than once.
afterEach(cleanup)

describe('CredentialStatus', () => {
  it('reports no credential distinctly from an unreadable one', () => {
    render(<CredentialStatus credential={null} unreadable={false} />)
    expect(screen.getByText('No YouTube account connected.')).toBeInTheDocument()
  })

  it('reports unreadable credentials with a message distinct from "no credential"', () => {
    render(<CredentialStatus credential={null} unreadable />)
    expect(screen.queryByText('No YouTube account connected.')).not.toBeInTheDocument()
    expect(screen.getByText(/credentials unreadable/i)).toBeInTheDocument()
    expect(screen.getByText(/CREDENTIAL_KEYS_JSON/)).toBeInTheDocument()
  })
})
