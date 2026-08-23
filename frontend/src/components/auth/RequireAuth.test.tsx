import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../lib/api'
import RequireAuth from './RequireAuth'

const apiMock = vi.hoisted(() => ({ me: vi.fn() }))

vi.mock('../../lib/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../../lib/api')>()
  return { ...actual, api: apiMock }
})

describe('RequireAuth', () => {
  it('redirects an unauthenticated visitor to the Google sign-in screen', async () => {
    apiMock.me.mockRejectedValue(new ApiError(401, 'Not authenticated'))

    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route element={<RequireAuth />}>
            <Route path="/" element={<div>Protected production desk</div>} />
          </Route>
          <Route path="/login" element={<div>Google sign-in</div>} />
        </Routes>
      </MemoryRouter>,
    )

    expect(await screen.findByText('Google sign-in')).toBeInTheDocument()
    expect(screen.queryByText('Protected production desk')).not.toBeInTheDocument()
  })
})
