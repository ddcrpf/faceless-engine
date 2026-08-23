import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import Login from './Login'

describe('Login', () => {
  it('starts private-beta sign-in at the same-origin Google OAuth route', () => {
    render(<Login />, { wrapper: MemoryRouter })

    expect(screen.getByRole('link', { name: 'Continue with Google' })).toHaveAttribute(
      'href',
      '/api/auth/google/start',
    )
  })
})
