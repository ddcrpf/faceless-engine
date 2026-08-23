import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ThemeProvider } from '@mui/material/styles'
import { PhaseAvailability } from './PhaseAvailability'
import { theme } from '../../theme'

describe('PhaseAvailability', () => {
  it('identifies a planned product capability without a disabled fake control', () => {
    render(
      <ThemeProvider theme={theme}>
        <PhaseAvailability phase="Phase 2" capability="Analytics sync" />
      </ThemeProvider>,
    )

    expect(screen.getByText('Planned in Phase 2 — Analytics sync')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
