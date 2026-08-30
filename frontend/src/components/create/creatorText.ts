// Creator language for the values the draft API returns.
//
// Everything here is an allowlist rather than a formatter. The preview's
// assumptions and the profile's effective settings are open-ended maps that
// legitimately carry estimator and profile internals; rendering whatever
// arrives would put a pricing-table version or a provider setting on a
// creator's screen. Anything unnamed here is dropped.

import type { PreviewBudget } from '../../lib/api'

export function money(cents: number, currency: string): string {
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(cents / 100)
  } catch {
    return `${(cents / 100).toFixed(2)} ${currency}`
  }
}

const STREAM_LABELS: Record<string, string> = {
  youtube_short: 'YouTube Short',
  youtube_longform: 'YouTube long-form video',
  instagram_reel: 'Instagram Reel',
  instagram_feed: 'Instagram feed post',
  instagram_story: 'Instagram Story',
}

export function streamLabel(key: string | null | undefined): string {
  if (!key) return 'Not chosen yet'
  return STREAM_LABELS[key] ?? 'This destination'
}

const PRESENTATION_LABELS: Record<string, string> = {
  devanagari: 'Devanagari',
  mixed: 'Mixed script',
  roman: 'Roman script',
}

export function presentationLabel(key: string): string {
  return PRESENTATION_LABELS[key] ?? key
}

const LANGUAGE_LABELS: Record<string, string> = { hindi: 'Hindi', hinglish: 'Hinglish' }

export function languageLabel(key: string | null | undefined): string {
  if (!key) return 'Not chosen yet'
  return LANGUAGE_LABELS[key] ?? key
}

// Which configuration layer supplied a value, named as a creator would say it.
const LAYER_LABELS: Record<string, string> = {
  workspace: 'From the channel defaults',
  project: 'From this project',
  stream: 'From this destination',
  item: 'Set for this video',
  video: 'Set for this video',
  draft: 'Set for this video',
}

export function layerLabel(layer: string | undefined): string | null {
  if (!layer) return null
  return LAYER_LABELS[layer] ?? 'Inherited'
}

// The inherited settings this flow speaks about, in the order they read best.
export const INHERITED_SETTINGS: { path: string; label: string; describe: (value: unknown) => string }[] = [
  { path: 'prompts.target_words', label: 'Script length', describe: v => `${v} words` },
  { path: 'voice.settings.speed', label: 'Narration speed', describe: v => `${v}x` },
  { path: 'render.captions.size_px', label: 'Caption size', describe: v => `${v} px` },
  {
    path: 'render.captions.safe_area_bottom_pct',
    label: 'Caption safe area',
    describe: v => `${v}% clear at the bottom`,
  },
  {
    path: 'render.music.enabled',
    label: 'Background music',
    describe: v => (v === true ? 'On' : 'Off'),
  },
  {
    path: 'review.gate3_required',
    label: 'Final video review',
    describe: v => (v === true ? 'A person approves the finished video' : 'Approved automatically when checks pass'),
  },
  {
    path: 'review.fact_check_blocks_approval',
    label: 'Fact-check outcome',
    describe: v => (v === true ? 'An unresolved claim stops approval' : 'Reviewed alongside the script'),
  },
]

export function settingAt(settings: Record<string, unknown> | undefined, path: string): unknown {
  return path.split('.').reduce<unknown>((node, key) => {
    if (node !== null && typeof node === 'object') return (node as Record<string, unknown>)[key]
    return undefined
  }, settings)
}

// Estimator assumptions a creator can act on. Token ceilings, pricing versions
// and configuration flags are evidence for an audit, not language for a page.
export const ASSUMPTION_LABELS: { key: string; label: string; format?: (value: unknown) => string }[] = [
  { key: 'target_words', label: 'Script length', format: v => `${v} words` },
  { key: 'estimated_narration_seconds', label: 'Narration length', format: v => `${v} seconds` },
  { key: 'planned_shots', label: 'Planned shots' },
  { key: 'maximum_images', label: 'Images at most' },
  { key: 'narration_speed', label: 'Narration speed', format: v => `${v}x` },
  { key: 'research_allowance', label: 'Research passes allowed' },
  { key: 'revisions_covered', label: 'Revisions covered' },
]

export function creatorAssumptions(
  assumptions: Record<string, unknown> | undefined,
): { label: string; value: string }[] {
  if (!assumptions) return []
  return ASSUMPTION_LABELS.flatMap(entry => {
    const value = assumptions[entry.key]
    if (value === undefined || value === null) return []
    return [{ label: entry.label, value: entry.format ? entry.format(value) : String(value) }]
  })
}

export function budgetSummary(budget: PreviewBudget | undefined, currency: string): string | null {
  if (!budget) return null
  if (budget.remaining_cents === undefined) return budget.reason ?? null
  return `${money(budget.remaining_cents, currency)} left this month of ${money(
    budget.monthly_limit_cents ?? 0,
    currency,
  )}`
}

const PRODUCTION_STATUS: Record<string, string> = {
  queued_for_writing: 'Queued for writing',
  writing: 'Writing',
  checking_facts: 'Checking the facts',
  waiting_for_review: 'Waiting for review',
  revising_script: 'Revising the script',
  creating_voice: 'Creating the narration',
  producing_scenes: 'Producing the scenes',
  rendering_preview: 'Rendering a preview',
  ready_to_publish: 'Ready to publish',
  publishing: 'Publishing',
  live: 'Live',
  needs_attention: 'Needs attention',
}

export function productionStatus(status: string): string {
  return PRODUCTION_STATUS[status] ?? 'Needs attention'
}

const REFERENCE_USES: { key: string; label: string; help: string }[] = [
  {
    key: 'inspiration_only',
    label: 'Inspiration only',
    help: 'Learn from its qualities. The material itself is never published.',
  },
  {
    key: 'creator_owned',
    label: 'I own this material',
    help: 'Used according to your own declaration.',
  },
  { key: 'licensed', label: 'Licensed material', help: 'Used within the licence limits you record.' },
  {
    key: 'public_domain',
    label: 'Public domain',
    help: 'Used with the provenance you record.',
  },
  {
    key: 'rights_review_required',
    label: 'Rights need a decision',
    help: 'Can inform planning, but a person decides before it reaches a published video.',
  },
]

export { REFERENCE_USES }

/** A fresh operation key. One attempt, replayed safely on retry. */
export function operationKey(): string {
  const random = globalThis.crypto
  if (random && typeof random.randomUUID === 'function') return random.randomUUID()
  return `op-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}
