import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import CostPanel from '../CostPanel'

it('shows stages in the API spend order with mean cost', () => {
  render(<CostPanel costs={{
    total_cents: 361.19,
    by_provider: [{ provider: 'anthropic', cents: 233.38, calls: 10 }],
    by_stage: [{ kind: 'factcheck', cents: 220.98, calls: 2, mean_cents: 110.49 }],
    by_channel: [], by_video: [], recent: [],
  }} />)

  expect(screen.getByText('Factcheck')).toBeInTheDocument()
  expect(screen.getByText('$1.10 / call')).toBeInTheDocument()
})
