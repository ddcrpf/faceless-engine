// Cases are derived from states the draft API can actually return -- an
// unpriced preview, a revision conflict, an uncertain start, and a draft whose
// project has no usable connection -- not from the components under test.

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import CreateVideo from './CreateVideo'
import { ApiError } from '../lib/api'

const apiMock = vi.hoisted(() => ({
  project: vi.fn(),
  createDraft: vi.fn(),
  readDraft: vi.fn(),
  updateDraft: vi.fn(),
  archiveDraft: vi.fn(),
  duplicateDraft: vi.fn(),
  draftOptions: vi.fn(),
  validateDraft: vi.fn(),
  previewDraft: vi.fn(),
  addReference: vi.fn(),
  removeReference: vi.fn(),
  uploadReference: vi.fn(),
  listReferences: vi.fn(),
  internalExperiment: vi.fn(),
  startDraft: vi.fn(),
  startOutcome: vi.fn(),
  logout: vi.fn(),
}))
vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return { ...actual, api: apiMock }
})

const project = {
  id: 'project-1',
  display_name: 'Salt histories',
  platform: 'youtube' as const,
  timezone: 'UTC',
  monthly_budget_cents: 50000,
  status: 'active',
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
  connection: {
    platform: 'youtube' as const,
    status: 'connected' as const,
    account_id: 'UC-1',
    account_handle: '@salthistories',
    verified_at: '2026-08-02T00:00:00Z',
    expires_at: null,
  },
}

const draft = {
  id: 'draft-1',
  project_id: 'project-1',
  revision: 3,
  status: 'editable',
  working_title: null,
  stream_key: 'youtube_short',
  brief: { core_idea: 'भारत की पहली रेल', language_pack: 'hindi' },
  max_authorized_cost_cents: 900,
  music_enabled: null,
  created_at: '2026-08-20T00:00:00Z',
  updated_at: '2026-08-20T00:00:00Z',
  effective: {
    available: true,
    settings: {
      prompts: { target_words: 130 },
      voice: { settings: { speed: 1 } },
      render: { captions: { size_px: 84, safe_area_bottom_pct: 22 }, music: { enabled: true, gain_db: -22 } },
      review: { gate3_required: true, fact_check_blocks_approval: false },
    },
    sources: {
      'prompts.target_words': 'workspace',
      'voice.settings.speed': 'project',
      'render.music.enabled': 'stream',
      'review.gate3_required': 'workspace',
    },
  },
}

const options = {
  language_packs: [
    { key: 'hindi', label: 'Hindi' },
    { key: 'hinglish', label: 'Hinglish' },
  ],
  recipes: [{ key: 'illustrated_documentary', label: 'Illustrated documentary' }],
  streams: [{ key: 'youtube_short' }],
  narrator: { source: 'inherited', language_packs: ['hindi', 'hinglish'] },
  captions: { source: 'inherited', script_presentations: ['devanagari', 'mixed', 'roman'] },
  music: { enabled: true, can_toggle: true },
}

const pricedStage = {
  key: 'voice',
  label: 'Recording the narration',
  low_cents: 23,
  likely_cents: 24,
  high_cents: 30,
  units: 975,
  unit: 'characters',
  priced: true,
  unpriced_reason: null,
  drivers: {},
}

const pricedPreview = {
  low_cents: 94,
  likely_cents: 111,
  high_cents: 601,
  currency: 'USD',
  created_at: '2026-08-20T01:00:00Z',
  authorizable: true,
  unpriced_stages: [],
  assumptions: {
    target_words: 130,
    estimated_narration_seconds: 60,
    planned_shots: 11,
    maximum_images: 33,
    revisions_covered: 1,
    pricing_version: '2026-08-29.4',
  },
  budget: { blocked: false, monthly_limit_cents: 50000, remaining_cents: 42000, item_limit_cents: 800 },
  stages: [pricedStage],
}

const unpricedPreview = {
  ...pricedPreview,
  authorizable: false,
  unpriced_stages: ['factcheck'],
  stages: [
    pricedStage,
    {
      key: 'factcheck',
      label: 'Checking the facts',
      low_cents: 0,
      likely_cents: 0,
      high_cents: 0,
      units: 2,
      unit: 'checking passes',
      priced: false,
      unpriced_reason:
        'How much research this step may do is not limited yet, so the most it could cost cannot be worked out in advance.',
      drivers: {},
    },
  ],
}

function renderAt(path = '/p/project-1/drafts/draft-1') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/p/:projectId/create" element={<CreateVideo />} />
        <Route path="/p/:projectId/drafts/:draftId" element={<CreateVideo />} />
        <Route path="/p/:projectId/content/:itemId" element={<div>Production opened</div>} />
        <Route path="/p/:projectId/composer" element={<div>Brief list</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

// The non-linear stepper is a tablist, so the steps are tabs and arrow keys
// move between them.
async function goToStep(user: ReturnType<typeof userEvent.setup>, name: RegExp) {
  await user.click(await screen.findByRole('tab', { name }))
}

beforeEach(() => {
  vi.clearAllMocks()
  apiMock.project.mockResolvedValue(project)
  apiMock.readDraft.mockResolvedValue(draft)
  apiMock.draftOptions.mockResolvedValue(options)
  apiMock.updateDraft.mockImplementation((_id: string, body: { expected_revision: number }) =>
    Promise.resolve({ ...draft, revision: body.expected_revision + 1 }),
  )
  apiMock.validateDraft.mockResolvedValue({ startable: true, problems: [] })
  apiMock.previewDraft.mockResolvedValue(pricedPreview)
  apiMock.listReferences.mockResolvedValue({ references: [] })
  apiMock.internalExperiment.mockResolvedValue({
    internal_experiment: {
      applies: true,
      resets_monthly: false,
      total_authorization_inr: 3000,
      single_video_pause_inr: 750,
      total_authorization_usd_cents: 3409,
      single_video_pause_usd_cents: 852,
      experiment_spent_usd_cents: 601,
      experiment_remaining_usd_cents: 2808,
      experiment_spent_inr: 528.88,
      experiment_remaining_inr: 2471.12,
      conversion_basis: {
        identifier: 'internal-validation-2026-08-29',
        inr_per_usd: 88,
        as_of: '2026-08-29',
      },
    },
  })
})

describe('CreateVideo', () => {
  it('duplicates a draft through the lifecycle route', async () => {
    apiMock.duplicateDraft.mockResolvedValue({ ...draft, id: 'draft-2', revision: 1 })
    const user = userEvent.setup()
    renderAt()
    await screen.findByDisplayValue('भारत की पहली रेल')

    await user.click(screen.getByRole('button', { name: /duplicate this draft/i }))
    await waitFor(() => expect(apiMock.duplicateDraft).toHaveBeenCalledWith('draft-1', expect.any(String)))
  })

  it('archives a draft through the lifecycle route', async () => {
    apiMock.archiveDraft.mockResolvedValue({ ...draft, status: 'archived', revision: 4 })
    const user = userEvent.setup()
    renderAt()
    await screen.findByDisplayValue('भारत की पहली रेल')
    await user.click(screen.getByRole('button', { name: /archive this draft/i }))
    await waitFor(() =>
      expect(apiMock.archiveDraft).toHaveBeenCalledWith('draft-1', 3, expect.any(String)),
    )
    expect(await screen.findByText('Brief list')).toBeInTheDocument()
  })

  it('records the only enabled destination on a new draft', async () => {
    apiMock.readDraft.mockResolvedValue({ ...draft, stream_key: null })
    const user = userEvent.setup()
    renderAt()

    await goToStep(user, /^Recipe and language$/)

    await waitFor(
      () =>
        expect(
          apiMock.updateDraft.mock.calls.some(
            call => call[1].stream_key === 'youtube_short',
          ),
        ).toBe(true),
      { timeout: 3000 },
    )
  })

  it('does not start while a newer draft edit is still queued for saving', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /start production/i })).toBeEnabled())

    await goToStep(user, /^The idea$/)
    await user.type(screen.getByLabelText(/core idea/i), '।')
    await goToStep(user, /^Review and start$/)

    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
  })

  it('autosaves Hindi intent against the confirmed revision without starting production', async () => {
    const user = userEvent.setup()
    renderAt()
    await screen.findByDisplayValue('भारत की पहली रेल')

    await user.type(screen.getByLabelText(/core idea/i), '।')

    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalled(), { timeout: 3000 })
    const [, body] = apiMock.updateDraft.mock.calls[0]
    expect(body.expected_revision).toBe(3)
    expect(body.brief.core_idea).toBe('भारत की पहली रेल।')
    // Partial PATCH means fields the creator never touched are absent and the
    // server preserves them.
    expect(body.brief.language_pack).toBeUndefined()
    expect(apiMock.startDraft).not.toHaveBeenCalled()
  })

  it('keeps an edit typed while an earlier save is still in flight', async () => {
    const user = userEvent.setup()
    let release: () => void = () => {}
    apiMock.updateDraft
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            release = () => resolve({ ...draft, revision: 4 })
          }),
      )
      .mockImplementation((_id: string, body: { expected_revision: number }) =>
        Promise.resolve({ ...draft, revision: body.expected_revision + 1 }),
      )
    renderAt()
    const field = await screen.findByDisplayValue('भारत की पहली रेल')

    await user.type(field, 'A')
    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalledTimes(1), { timeout: 3000 })
    // Typed while the first save is still open, then the first save lands.
    fireEvent.change(field, { target: { value: 'भारत की पहली रेलAB' } })
    release()

    await waitFor(
      () =>
        expect(
          apiMock.updateDraft.mock.calls.some(
            call => call[1].brief.core_idea === 'भारत की पहली रेलAB',
          ),
        ).toBe(true),
      { timeout: 3000 },
    )
  })

  it('retries a recoverable in-flight save without changing its body or key, then saves the newer edit', async () => {
    const user = userEvent.setup()
    let fail: () => void = () => {}
    apiMock.updateDraft
      .mockImplementationOnce(
        () =>
          new Promise((_resolve, reject) => {
            fail = () => reject(new TypeError('response lost'))
          }),
      )
      .mockResolvedValueOnce({ ...draft, revision: 4 })
      .mockResolvedValueOnce({ ...draft, revision: 5 })
    renderAt()
    const field = await screen.findByDisplayValue('भारत की पहली रेल')

    await user.type(field, 'A')
    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalledTimes(1), { timeout: 3000 })
    fireEvent.change(field, { target: { value: 'भारत की पहली रेलAB' } })
    fail()

    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalledTimes(3), { timeout: 4000 })
    const [first, replay, later] = apiMock.updateDraft.mock.calls
    expect(replay[1]).toEqual(first[1])
    expect(replay[2]).toBe(first[2])
    expect(later[1]).toEqual({ expected_revision: 4, brief: { core_idea: 'भारत की पहली रेलAB' } })
    expect(later[2]).not.toBe(first[2])
  })

  it('patches only the brief field that changed', async () => {
    const user = userEvent.setup()
    renderAt()
    await screen.findByDisplayValue('भारत की पहली रेल')

    await user.type(screen.getByLabelText(/core idea/i), '।')

    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalled(), { timeout: 3000 })
    expect(apiMock.updateDraft.mock.calls[0][1]).toEqual({
      expected_revision: 3,
      brief: { core_idea: 'भारत की पहली रेल।' },
    })
  })

  it('reuses one mutation key when an autosave attempt is retried', async () => {
    const user = userEvent.setup()
    apiMock.updateDraft
      .mockRejectedValueOnce(new TypeError('network down'))
      .mockImplementation(() => Promise.resolve({ ...draft, revision: 4 }))
    renderAt()
    await screen.findByDisplayValue('भारत की पहली रेल')

    await user.type(screen.getByLabelText(/core idea/i), '!')

    await waitFor(() => expect(apiMock.updateDraft.mock.calls.length).toBeGreaterThanOrEqual(2), {
      timeout: 3000,
    })
    const keys = apiMock.updateDraft.mock.calls.slice(0, 2).map(call => call[2])
    expect(keys[0]).toBeTruthy()
    expect(keys[1]).toBe(keys[0])
  })

  it('shows an incomplete draft as calm remaining work grouped by correction', async () => {
    apiMock.validateDraft.mockResolvedValue({
      startable: false,
      problems: [
        { code: 'brief.intent_required', field: 'core_idea', message: 'Add an idea or an existing script before starting.', recovery: 'Describe the video' },
        { code: 'destination.account_unverified', field: 'destination', message: 'Verify the destination account before starting.', recovery: 'Reconnect account' },
        { code: 'preview.required', field: 'preview', message: 'Create a current cost preview before starting.', recovery: 'Refresh preview' },
      ],
    })
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)

    expect(await screen.findByText('Still to prepare')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Describe the video' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Reconnect account' })).toBeInTheDocument()
    expect(screen.getByText('Verify the destination account before starting.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
  })

  it('moves focus to the readiness summary after checking the brief', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)
    await screen.findByRole('button', { name: /check this brief/i })

    await user.click(screen.getByRole('button', { name: /check this brief/i }))

    await waitFor(() =>
      expect(screen.getByRole('region', { name: /readiness/i })).toHaveFocus(),
    )
  })

  it('refuses to authorize an unpriced preview and shows the creator-facing reason', async () => {
    apiMock.previewDraft.mockResolvedValue(unpricedPreview)
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)

    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))

    expect(await screen.findByText(/Not priced/)).toBeInTheDocument()
    expect(
      screen.getByText(/How much research this step may do is not limited yet/),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
  })

  it('shows the priced range, stage assumptions, and the project budget it was measured against', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)

    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))

    const costs = await screen.findByRole('region', { name: /estimated cost/i })
    expect(within(costs).getByText('$0.94')).toBeInTheDocument()
    expect(within(costs).getByText('$1.11')).toBeInTheDocument()
    expect(within(costs).getByText('$6.01')).toBeInTheDocument()
    expect(within(costs).getByText('Recording the narration')).toBeInTheDocument()
    expect(within(costs).getByText('975 characters')).toBeInTheDocument()
    expect(within(costs).getByText(/Planned shots/)).toBeInTheDocument()
    expect(within(costs).getByText(/\$420\.00 left this month/)).toBeInTheDocument()
    // A pricing table version is a developer diagnostic, not creator language.
    expect(within(costs).queryByText(/2026-08-29\.4/)).not.toBeInTheDocument()
  })

  it('opens the stale-draft dialog with the revision the API reported', async () => {
    const user = userEvent.setup()
    apiMock.updateDraft.mockRejectedValue(
      new ApiError(409, '409: conflict', { message: 'Draft changed elsewhere.', latest_revision: 9 }),
    )
    renderAt()
    await screen.findByDisplayValue('भारत की पहली रेल')

    await user.type(screen.getByLabelText(/core idea/i), '!')

    const dialog = await screen.findByRole('dialog', { name: /changed somewhere else/i }, { timeout: 3000 })
    expect(within(dialog).getByText(/version 9/i)).toBeInTheDocument()
    apiMock.readDraft.mockResolvedValue({ ...draft, revision: 9 })
    await user.click(within(dialog).getByRole('button', { name: /reload/i }))
    await waitFor(() => expect(apiMock.readDraft).toHaveBeenCalledTimes(2))
  })

  it('polls one start operation key after an uncertain start instead of offering another start', async () => {
    const user = userEvent.setup()
    apiMock.startDraft.mockResolvedValue({ outcome: 'checking_outcome', status: 'checking_outcome' })
    apiMock.startOutcome
      .mockResolvedValueOnce({ outcome: 'checking_outcome', status: 'checking_outcome' })
      .mockResolvedValue({ outcome: 'started', status: 'queued_for_writing', video_id: 'video-1' })
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /start production/i })).toBeEnabled())

    await user.click(screen.getByRole('button', { name: /start production/i }))

    expect(await screen.findByText(/Checking whether this production already started/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
    await waitFor(() => expect(screen.getByText('Production opened')).toBeInTheDocument(), { timeout: 4000 })
    expect(apiMock.startDraft).toHaveBeenCalledTimes(1)
    const polled = apiMock.startOutcome.mock.calls.map(call => call[0])
    expect(new Set(polled).size).toBe(1)
    expect(polled[0]).toBe(apiMock.startDraft.mock.calls[0][2])
  })

  it('releases the start key once the server confirms nothing started', async () => {
    const user = userEvent.setup()
    apiMock.startDraft.mockRejectedValueOnce(new TypeError('network down'))
    apiMock.startOutcome.mockRejectedValue(new ApiError(409, '409: retry', { category: 'try_again_safely' }))
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /start production/i })).toBeEnabled())

    await user.click(screen.getByRole('button', { name: /start production/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /start production/i })).toBeEnabled())

    apiMock.startDraft.mockResolvedValue({ outcome: 'started', status: 'queued_for_writing', video_id: 'video-1' })
    await user.click(screen.getByRole('button', { name: /start production/i }))

    await waitFor(() => expect(screen.getByText('Production opened')).toBeInTheDocument())
    const keys = apiMock.startDraft.mock.calls.map(call => call[2])
    expect(keys.length).toBe(2)
    // The lost response was polled under the first key; once the server said
    // nothing started, that key is spent and the next attempt is a new one.
    expect(apiMock.startOutcome.mock.calls[0][0]).toBe(keys[0])
    expect(keys[1]).not.toBe(keys[0])
  })

  it('starts under a fresh key after a determinate refusal, rather than replaying the refused one', async () => {
    const user = userEvent.setup()
    apiMock.startDraft.mockRejectedValueOnce(
      new ApiError(422, '422: refused', {
        category: 'fix_the_brief',
        problems: [
          {
            code: 'brief.intent_required',
            field: 'core_idea',
            message: 'Add an idea or an existing script before starting.',
            recovery: 'Describe the video',
          },
        ],
      }),
    )
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /start production/i })).toBeEnabled())

    await user.click(screen.getByRole('button', { name: /start production/i }))
    expect(
      await screen.findByText('Add an idea or an existing script before starting.'),
    ).toBeInTheDocument()

    apiMock.startDraft.mockResolvedValue({
      outcome: 'started',
      status: 'queued_for_writing',
      video_id: 'video-1',
    })
    await user.click(screen.getByRole('button', { name: /start production/i }))

    await waitFor(() => expect(screen.getByText('Production opened')).toBeInTheDocument())
    const keys = apiMock.startDraft.mock.calls.map(call => call[2])
    expect(keys.length).toBe(2)
    // The refusal was determinate: nothing was recorded under the first key, and
    // replaying it against a bumped revision is what fakes an "already started".
    expect(keys[1]).not.toBe(keys[0])
  })

  it('reports a draft whose project has no usable connection without offering to raise it here', async () => {
    apiMock.project.mockResolvedValue({ ...project, connection: null })
    apiMock.validateDraft.mockResolvedValue({
      startable: false,
      problems: [
        { code: 'destination.account_unavailable', field: 'destination', message: 'Connect the destination account before starting.', recovery: 'Reconnect account' },
      ],
    })
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)

    const destination = await screen.findByRole('region', { name: /where this publishes/i })
    expect(within(destination).getByText('Account connection required')).toBeInTheDocument()
    expect(within(destination).getByText('Account not verified')).toBeInTheDocument()
    expect(screen.getByText('Connect the destination account before starting.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /authorize more|raise the limit|release the hold/i })).toBeNull()
  })

  it('offers only the recipe the production system can execute', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Recipe and language$/)

    expect(await screen.findByText('Illustrated documentary')).toBeInTheDocument()
    expect(screen.queryByText(/cinematic reconstruction/i)).toBeNull()
    expect(screen.queryByText(/animated map/i)).toBeNull()
    expect(screen.queryByText(/mechanism explainer/i)).toBeNull()
    expect(screen.queryByRole('combobox', { name: /recipe/i })).toBeNull()
  })

  it('keeps narrator inherited and offers only the closed music choice', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Recipe and language$/)

    expect(await screen.findByText('Narrator')).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: /narrator/i })).toBeNull()
    expect(screen.queryByRole('checkbox', { name: /music/i })).toBeNull()
    expect(screen.getByRole('radio', { name: /use project setting \(on\)/i })).toBeChecked()
  })

  it('saves a video-level music choice through the closed music field', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Recipe and language$/)
    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalled(), { timeout: 3000 })
    apiMock.updateDraft.mockClear()

    await user.click(await screen.findByRole('radio', { name: /^Off$/ }))

    await waitFor(() => expect(apiMock.updateDraft).toHaveBeenCalled(), { timeout: 3000 })
    const latestCall = apiMock.updateDraft.mock.calls[apiMock.updateDraft.mock.calls.length - 1]
    expect(latestCall[1]).toEqual({
      expected_revision: 4,
      music_enabled: false,
    })
  })

  it('adds a reference with its rights intent against the confirmed revision', async () => {
    const user = userEvent.setup()
    apiMock.addReference.mockResolvedValue({
      reference: {
        id: 'ref-1',
        source: { kind: 'url', value: 'https://example.org/archive' },
        display_name: null,
        media_type: null,
        intended_use: 'rights_review_required',
        rights_status: null,
        attribution: null,
        restrictions: null,
        may_publish: false,
        rights_review_required: true,
      },
      draft_revision: 4,
    })
    renderAt()
    await goToStep(user, /^References$/)

    await user.type(await screen.findByLabelText(/link or description/i), 'https://example.org/archive')
    await user.click(screen.getByRole('button', { name: /add reference/i }))

    await waitFor(() => expect(apiMock.addReference).toHaveBeenCalled())
    const [, body] = apiMock.addReference.mock.calls[0]
    expect(body.expected_revision).toBe(3)
    expect(body.intended_use).toBe('inspiration_only')
    expect(await screen.findByText('https://example.org/archive')).toBeInTheDocument()
    expect(screen.getByText(/Needs a rights decision/i)).toBeInTheDocument()
  })

  it('reloads references already saved with the brief', async () => {
    apiMock.listReferences.mockResolvedValue({
      references: [
        {
          id: 'ref-saved',
          source: { kind: 'url', value: 'https://example.org/saved-source' },
          display_name: 'Saved archive',
          media_type: null,
          intended_use: 'inspiration_only',
          rights_status: 'public_domain',
          attribution: null,
          restrictions: null,
          may_publish: false,
          rights_review_required: false,
        },
      ],
    })
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^References$/)

    expect(await screen.findByText('Saved archive')).toBeInTheDocument()
    expect(apiMock.listReferences).toHaveBeenCalledWith('draft-1')
    expect(screen.getByText('Saved with this brief')).toBeInTheDocument()
  })

  it('shows the internal rupee experiment separately from the monthly dollar budget', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))

    const experiment = await screen.findByRole('region', {
      name: /internal validation experiment/i,
    })
    expect(within(experiment).getByText(/₹2,471\.12 remaining/i)).toBeInTheDocument()
    expect(within(experiment).getByText(/₹750.*single-video pause/i)).toBeInTheDocument()
    expect(within(experiment).getByText(/does not reset monthly/i)).toBeInTheDocument()
    expect(screen.getByText(/monthly project budget \(USD\)/i)).toBeInTheDocument()
  })

  it('keeps raw identifiers, endpoint paths, and provider names off the creator surface', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))
    await screen.findByRole('region', { name: /estimated cost/i })

    const text = document.body.textContent ?? ''
    expect(text).not.toMatch(/\/api\//)
    expect(text).not.toMatch(/draft-1|video-1|project-1/)
    expect(text).not.toMatch(/eleven_multilingual|elevenlabs|openai|anthropic|flux|gemini/i)
    expect(text).not.toMatch(/illustrated_documentary|youtube_short/)
  })

  it('names the layer each inherited production setting came from', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)

    const inherited = await screen.findByRole('region', { name: /inherited production settings/i })
    expect(within(inherited).getByText('Script length')).toBeInTheDocument()
    expect(within(inherited).getAllByText('From the channel defaults').length).toBeGreaterThan(0)
    expect(within(inherited).getByText('From this project')).toBeInTheDocument()
    expect(within(inherited).getByText('From this destination')).toBeInTheDocument()
  })

  it('retires an estimate once the brief moves on from it', async () => {
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))
    await screen.findByRole('region', { name: /estimated cost/i })

    // The stored estimate is fingerprinted against the draft revision, so a
    // further save makes it describe a video that no longer exists.
    await user.type(screen.getByLabelText(/maximum for this video/i), '5')

    await waitFor(
      () => expect(screen.getByText(/moved past the last estimate/i)).toBeInTheDocument(),
      { timeout: 3000 },
    )
    expect(screen.queryByRole('region', { name: /estimated cost/i })).toBeNull()
    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
  })

  it('states a project that cannot begin new paid work', async () => {
    apiMock.previewDraft.mockResolvedValue({
      ...pricedPreview,
      budget: {
        blocked: true,
        reason: 'This project has reached its monthly budget.',
        monthly_limit_cents: 50000,
        remaining_cents: 0,
        item_limit_cents: 800,
      },
    })
    apiMock.validateDraft.mockResolvedValue({
      startable: false,
      problems: [
        { code: 'budget.limit_exceeded', field: 'budget', message: 'This project has reached its monthly budget.', recovery: 'Adjust cost' },
      ],
    })
    const user = userEvent.setup()
    renderAt()
    await goToStep(user, /^Review and start$/)
    await user.click(await screen.findByRole('button', { name: /estimate the cost/i }))

    const costs = await screen.findByRole('region', { name: /estimated cost/i })
    expect(within(costs).getByText('This project has reached its monthly budget.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /start production/i })).toBeDisabled()
  })

  it('moves between steps from the keyboard alone', async () => {
    const user = userEvent.setup()
    renderAt()
    await screen.findByRole('tab', { name: /^The idea$/ })

    await user.click(screen.getByRole('tab', { name: /^The idea$/ }))
    await user.keyboard('{ArrowRight}')

    expect(screen.getByRole('tab', { name: /^Recipe and language$/ })).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(await screen.findByText('How this video gets made')).toBeInTheDocument()
  })

  it('creates the draft once and moves to its own address', async () => {
    apiMock.createDraft.mockResolvedValue(draft)
    renderAt('/p/project-1/create')

    await waitFor(() => expect(apiMock.createDraft).toHaveBeenCalledTimes(1))
    expect(await screen.findByDisplayValue('भारत की पहली रेल')).toBeInTheDocument()
    expect(apiMock.createDraft.mock.calls[0][2]).toBeTruthy()
  })
})
