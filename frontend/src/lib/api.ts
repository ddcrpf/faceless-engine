// --- Types ---

export interface BoardCounts {
  counts: Record<string, number>
}

export interface VideoSummary {
  id: string
  state: string
  form_key: string
  channel_id: string
  channel_name: string
  updated_at: string
  title: string
  connected_platforms: string[]
  cost_cents: number
  health: 'blocked' | 'held' | 'waiting' | 'working' | 'idle'
  phase: string
  attempts: number
  blocked_reason: string | null
  next_attempt_at: string | null
  next_gate: string | null
  eta_seconds: number | null
  eta_confidence: 'none' | 'low' | 'medium' | 'high'
}

export interface PipelinePhase {
  key: string
  label: string
  states: string[]
}

export interface PipelineShape {
  phases: PipelinePhase[]
  gates: Record<string, string>
  terminal: string[]
}

export interface CostBreakdown {
  total_cents: number
  by_provider: { provider: string; cents: number; calls: number }[]
  by_stage: { kind: string; cents: number; calls: number; mean_cents: number }[]
  by_channel: { channel_id: string; cents: number }[]
  by_video: { video_id: string; title: string; cents: number }[]
  recent: { created_at: string; provider: string; kind: string; cents: number }[]
}

export interface FactCheck {
  id: number
  claim: string
  verdict: 'supported' | 'disputed' | 'unsupported' | 'unverifiable'
  confidence: number | null
  evidence: string | null
  sources: string[] | null
  human_override: string | null
}

export interface ScriptVersion {
  id: number
  video_id: string
  n: number
  source: string
  body: string
  hook: string | null
  beats: string[] | null
  word_count: number
  est_duration_s: number
  human_note: string | null
  cost_cents: number | null
}

export interface Skeleton {
  id: string
  title: string
  form_key: string
  hook: string | null
  beats: string[] | null
  word_count: number
}

export interface Gate1Video {
  id: string
  form_key: string
  title: string
  angle: string
  why_now: string | null
  created_at: string
}

export interface Gate2Video {
  id: string
  form_key: string
  title: string
  script: ScriptVersion | null
  fact_checks: FactCheck[]
  blocking_count: number
}

export interface Gate2Response {
  videos: Gate2Video[]
  skeletons: Skeleton[]
}

export interface Gate25Video {
  id: string
  form_key: string
  title: string
  audio_url: string | null
}

export interface Gate3Video {
  id: string
  form_key: string
  title: string
  video_url: string | null
}

export interface Channel {
  id: string
  display_name: string
  niche_key: string
  active: boolean
  status: ChannelStatus
  timezone: string
  weekly_target: number
  cadence: Record<string, unknown>
  monthly_budget_cents: number | null
  connected_platforms: string[]
  created_at: string
}

export type ChannelStatus = 'draft' | 'ready' | 'paused' | 'archived'

// Identity and health only. The OAuth application's cloud project, its scope
// URLs, and raw provider errors are not part of the creator contract.
export interface CredentialStatus {
  platform: 'instagram' | 'youtube'
  status: 'connected' | 'error' | 'revoked'
  account_id: string | null
  account_handle: string | null
  verified_at: string | null
  refreshed_at: string | null
  expires_at: string | null
  revoked_at: string | null
  created_at: string
  updated_at: string
}

export interface PreflightProblem {
  severity: 'error' | 'warning'
  // A product area, not an engine subsystem. Deployment failures arrive
  // collapsed into a single 'system' entry with no configuration detail.
  area: string
  message: string
}

// The API distinguishes "no credential was ever configured" from "a
// credential exists but this deployment cannot decrypt it" (CREDENTIAL_KEYS_JSON
// unset) -- the two are meaningfully different and must not collapse to the
// same shape. See api/routes/channels.py:get_channel.
export type ChannelCredentials =
  | { youtube?: CredentialStatus | null; instagram?: CredentialStatus | null }
  | { available: false }

export function credentialsUnreadable(
  credentials: ChannelCredentials,
): credentials is { available: false } {
  return 'available' in credentials
}

export interface ChannelDetail extends Channel {
  credentials: ChannelCredentials
  preflight: PreflightProblem[]
}

export interface ChannelCreateRequest {
  id: string
  display_name: string
  niche_key: string
  timezone: string
  weekly_target: number
  cadence: Record<string, unknown>
  monthly_budget_cents: number | null
  enabled_platforms: ProjectPlatform[]
}

export interface YouTubeCredentialImportRequest {
  client_id: string
  client_secret: string
  refresh_token: string
  project_id: string
  account_id: string
  account_handle: string
}

export interface InstagramCredentialImportRequest {
  access_token: string
  account_id: string
  account_handle?: string
  expires_at: string
  scopes?: string[]
}

export interface MetricRow {
  title: string
  form_key: string
  platform: string
  url: string | null
  variant_key: string | null
  horizon: string
  views: number | null
  ctr: number | null
  avg_view_pct: number | null
  published_at: string | null
}

export interface FailedVideo {
  id: string
  title: string
  attempts: number
  updated_at: string
  // Already creator language. The raw error and the backend state name stay
  // server-side; operators read them in logs and through the CLI.
  reason: string | null
}

export interface WorkerRun {
  id: number
  worker: string
  video_id: string | null
  ok: boolean
  duration_ms: number | null
  cost_cents: number | null
  started_at: string
}

export interface PublicationReconciliationItem {
  id: number
  channel_id: string
  channel_name: string
  platform: ProjectPlatform
  title: string
  marker_suffix: string
  safe_reason: string | null
  upload_started_at: string | null
  attempt_count: number
  account_id: string | null
  account_handle: string | null
}

export interface PublicationActionResult {
  ok: boolean
  state: string
}

export interface GateActionBody {
  action: string
  note?: string | null
  edited_script?: string | null
  seconds?: number | null
}

export interface CalendarEvent {
  video_id: string
  title: string
  channel_id: string
  channel_name: string
  platform: string
  kind: 'scheduled' | 'published'
  date: string
}

export interface CalendarResponse {
  month: string
  events: CalendarEvent[]
}

export interface CurrentUser {
  id: string
  email: string
  display_name: string | null
}

export interface SystemHealth {
  status: 'healthy' | 'degraded' | 'unavailable'
  checked_at: string
  api: { status: 'healthy' | 'degraded' | 'unavailable' }
  database: { status: 'healthy' | 'degraded' | 'unavailable' }
  latest_worker_activity: {
    worker: string
    state: string | null
    ok: boolean
    started_at: string
  } | null
}

export type ProjectPlatform = 'instagram' | 'youtube'

export interface Project {
  id: string
  display_name: string
  platform: ProjectPlatform
  timezone: string
  monthly_budget_cents: number | null
  status: string
  created_at: string
  updated_at: string
  connection: ProjectConnection | null
}

export interface ProjectConnection {
  platform: ProjectPlatform
  status: 'connected' | 'error' | 'revoked' | 'disconnected'
  account_id: string | null
  account_handle: string | null
  verified_at: string | null
  expires_at: string | null
}

export interface ProjectMember {
  user_id: string
  invited_by_user_id: string | null
  joined_at: string
  email: string
  display_name: string | null
}

export type ProjectInvitationState = 'pending' | 'accepted' | 'revoked' | 'expired'

export interface ProjectInvitation {
  id: string
  project_id: string
  email: string
  invited_by_user_id: string
  state: ProjectInvitationState
  expires_at: string
  accepted_at: string | null
  created_at: string
  updated_at: string
}

export type ProjectStreamKey =
  | 'instagram_reel'
  | 'instagram_feed'
  | 'instagram_story'
  | 'youtube_short'
  | 'youtube_longform'

export interface ProjectStream {
  id: string
  project_id: string
  key: ProjectStreamKey
  enabled: boolean
  // Whether this format can be produced at all, which is a different question
  // from whether the creator has it switched on. Turning on an unavailable
  // stream is refused by the API, so it must not render as a working toggle.
  available: boolean
  settings: Record<string, unknown>
  monthly_budget_cents: number | null
  created_at: string
  updated_at: string
}

export interface ProjectCreateRequest {
  display_name: string
  platform: ProjectPlatform
  timezone?: string
  monthly_budget_cents?: number | null
}


// --- Production drafts (create video from a brief) ---

export type LanguagePack = 'hindi' | 'hinglish'
export type ScriptPresentation = 'devanagari' | 'mixed' | 'roman'
export type ReferenceUse =
  | 'inspiration_only'
  | 'creator_owned'
  | 'licensed'
  | 'public_domain'
  | 'rights_review_required'
export type ReferenceRights = 'creator_declared' | 'licensed' | 'public_domain'

export interface DraftBrief {
  core_idea?: string | null
  audience_outcome?: string | null
  angle?: string | null
  key_points?: string[] | null
  exclusions?: string[] | null
  creator_notes?: string | null
  existing_script?: string | null
  language_pack?: LanguagePack | null
  register?: string | null
  recipe_key?: string | null
  script_presentation?: ScriptPresentation | null
  target_duration_s?: number | null
  hook_enabled?: boolean | null
}

// `sources` maps a creator-visible setting path to the layer that supplied it.
export interface DraftEffective {
  settings: Record<string, unknown>
  sources: Record<string, string>
  available: boolean
}

export interface ProductionDraft {
  id: string
  project_id: string
  revision: number
  status: string
  working_title: string | null
  stream_key: string | null
  brief: DraftBrief
  max_authorized_cost_cents: number | null
  music_enabled: boolean | null
  created_at: string
  updated_at: string
  effective?: DraftEffective
}

export interface DraftWriteBody {
  working_title?: string | null
  stream_key?: string | null
  brief?: DraftBrief | null
  max_authorized_cost_cents?: number | null
  music_enabled?: boolean | null
}

export interface DraftUpdateBody extends DraftWriteBody {
  expected_revision: number
}

export interface OptionEntry {
  key: string
  label?: string
}

// Narrator and captions are inherited summaries. Music has one closed
// video-level choice when `can_toggle` is true.
export interface DraftOptions {
  language_packs: OptionEntry[]
  recipes: OptionEntry[]
  streams: { key: ProjectStreamKey }[]
  narrator: { source?: string; language_packs?: string[]; available?: false }
  captions: { source?: string; script_presentations?: string[]; available?: false }
  music: { enabled?: boolean; can_toggle?: boolean; available?: false }
}

export interface BriefProblem {
  code: string
  field: string
  // Already creator-facing. `recovery` is the smallest useful correction and
  // doubles as the grouping label.
  message: string
  recovery: string
}

export interface DraftValidation {
  startable: boolean
  problems: BriefProblem[]
}

export interface PreviewStage {
  key: string
  label: string
  low_cents: number
  likely_cents: number
  high_cents: number
  units: number
  unit: string
  priced: boolean
  unpriced_reason: string | null
  drivers: Record<string, unknown>
}

// The project's monthly budget state. The owned-channel experiment is a
// separate rupee authorization with its own endpoint and type below.
export interface PreviewBudget {
  blocked: boolean
  reason?: string
  monthly_limit_cents?: number
  remaining_cents?: number
  item_limit_cents?: number
}

export interface DraftPreview {
  low_cents: number
  likely_cents: number
  high_cents: number
  currency: string
  created_at: string
  authorizable: boolean
  unpriced_stages: string[]
  assumptions: Record<string, unknown>
  budget: PreviewBudget
  stages: PreviewStage[]
}

export interface DraftReference {
  id: string
  source: { kind: string; value: string | null }
  display_name: string | null
  media_type: string | null
  intended_use: ReferenceUse
  rights_status: ReferenceRights | null
  attribution: string | null
  restrictions: string | null
  may_publish: boolean
  rights_review_required: boolean
}

export interface ReferenceResult {
  reference: DraftReference
  draft_revision: number
}

export interface InternalExperimentAuthorization {
  applies: boolean
  resets_monthly: false
  total_authorization_inr: number
  single_video_pause_inr: number
  total_authorization_usd_cents: number
  single_video_pause_usd_cents: number
  experiment_spent_usd_cents?: number
  experiment_remaining_usd_cents?: number
  experiment_spent_inr?: number
  experiment_remaining_inr?: number
  conversion_basis: {
    identifier: string
    inr_per_usd: number
    as_of: string
  }
}

export interface AddReferenceBody {
  expected_revision: number
  source_kind: 'description' | 'url'
  source_value: string
  display_name?: string | null
  intended_use: ReferenceUse
  rights_status?: ReferenceRights | null
  attribution?: string | null
  restrictions?: string | null
  may_publish?: boolean | null
}

export interface StartBody {
  expected_revision: number
  maximum_cost_cents: number
}

export interface StartResult {
  outcome: 'started' | 'checking_outcome' | 'retry_safe'
  status: string
  video_id?: string
}

export interface ProductionDetail {
  video_id: string
  title: string
  status: string
  destination: {
    platform?: string | null
    account_id?: string | null
    account_handle?: string | null
    verified_at?: string | null
  }
  draft: { revision: number; source: string }
  incurred_cost_cents: number
  authorization: {
    maximum_cents: number | null
    held: boolean
    hold_kind: 'maximum_reached' | 'single_video_pause' | null
  }
  attention_required: boolean
}

export interface AuthorizationAdjustment {
  maximum_cents: number
  previous_maximum_cents: number | null
  single_video_pause_released: boolean
  hold_cleared: boolean
  project_item_limit_cents: number
  above_project_item_limit: boolean
}

// --- Fetch helper ---

// Carries the HTTP status alongside the message so callers can distinguish
// e.g. a 404 (resource absent) from a 503 (backend unreachable) without
// parsing the message string. Does not override `name`, so String(err)
// stays identical to a plain Error for the many callers that just stringify.
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    // The parsed `detail` body when the server sent one. Draft routes answer a
    // refusal with a stable category, and a revision conflict with the
    // revision that actually won, so a caller can recover without parsing
    // prose. `correlationId` stays undefined unless the server sends one --
    // an invented reference is worse than none.
    readonly detail?: unknown,
    readonly correlationId?: string,
  ) {
    super(message)
  }

  /** A stable creator-facing recovery category, when the server named one. */
  get category(): string | undefined {
    const value = record(this.detail)?.category
    return typeof value === 'string' ? value : undefined
  }

  /** The revision a stale write lost to. */
  get latestRevision(): number | undefined {
    const value = record(this.detail)?.latest_revision
    return typeof value === 'number' ? value : undefined
  }

  /** Independently actionable start blockers, when the server returned them. */
  get problems(): BriefProblem[] {
    const value = record(this.detail)?.problems
    return Array.isArray(value) ? (value as BriefProblem[]) : []
  }
}

function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' ? (value as Record<string, unknown>) : undefined
}

function parseDetail(text: string): unknown {
  try {
    const body = JSON.parse(text) as unknown
    const detail = record(body)?.detail
    return detail === undefined ? body : detail
  } catch {
    return undefined
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { credentials: 'include', ...init })
  if (!res.ok) {
    const text = await res.text()
    throw new ApiError(
      res.status,
      `${res.status}: ${text}`,
      parseDetail(text),
      res.headers?.get?.('X-Request-Id') ?? undefined,
    )
  }
  return res.json() as Promise<T>
}

function keyed(operationKey: string, init: RequestInit): RequestInit {
  return {
    ...init,
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': operationKey },
  }
}

function withKey(operationKey: string, init: RequestInit): RequestInit {
  return { ...init, headers: { 'Idempotency-Key': operationKey } }
}

// --- API functions ---

export const api = {
  // Auth
  me: () => apiFetch<CurrentUser>('/api/auth/me'),
  logout: () => apiFetch<{ ok: boolean }>('/api/auth/logout'),

  // Projects
  listProjects: () => apiFetch<Project[]>('/api/projects'),
  project: (projectId: string) => apiFetch<Project>(`/api/projects/${encodeURIComponent(projectId)}`),
  projectMembers: (projectId: string) =>
    apiFetch<ProjectMember[]>(`/api/projects/${encodeURIComponent(projectId)}/members`),
  projectStreams: (projectId: string) => apiFetch<ProjectStream[]>(`/api/projects/${encodeURIComponent(projectId)}/streams`),
  createProject: (body: ProjectCreateRequest) =>
    apiFetch<Project>('/api/projects', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  inviteProjectMember: (projectId: string, email: string) =>
    apiFetch<ProjectInvitation>(`/api/projects/${projectId}/invitations`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email }),
    }),
  setStreamEnabled: (projectId: string, key: ProjectStreamKey, enabled: boolean) =>
    apiFetch<ProjectStream>(
      `/api/projects/${encodeURIComponent(projectId)}/streams/${encodeURIComponent(key)}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      },
    ),

  // Board
  board: () => apiFetch<BoardCounts>('/api/board'),
  videos: () => apiFetch<VideoSummary[]>('/api/videos'),
  pipelineShape: () => apiFetch<PipelineShape>('/api/pipeline/shape'),
  costs: () => apiFetch<CostBreakdown>('/api/costs'),
  calendar: (month?: string) =>
    apiFetch<CalendarResponse>(`/api/calendar${month ? `?month=${month}` : ''}`),

  // Gates
  gate1: () => apiFetch<Gate1Video[]>('/api/gate/1'),
  gate2: () => apiFetch<Gate2Response>('/api/gate/2'),
  gate25: () => apiFetch<Gate25Video[]>('/api/gate/25'),
  gate3: () => apiFetch<Gate3Video[]>('/api/gate/3'),

  gateAction: (videoId: string, body: GateActionBody) =>
    apiFetch<{ new_state: string }>(`/api/videos/${videoId}/gate-action`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),

  // Channels
  channels: () => apiFetch<Channel[]>('/api/channels'),
  channel: (id: string) => apiFetch<ChannelDetail>(`/api/channels/${id}`),
  createChannel: (body: ChannelCreateRequest) =>
    apiFetch<Channel>('/api/channels', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateChannel: (id: string, body: Partial<Pick<ChannelCreateRequest,
    'display_name' | 'timezone' | 'weekly_target' | 'cadence' | 'monthly_budget_cents'>>) =>
    apiFetch<Channel>(`/api/channels/${id}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importYouTube: (id: string, body: YouTubeCredentialImportRequest) =>
    apiFetch<CredentialStatus>(`/api/channels/${id}/credentials/youtube/import`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importInstagram: (id: string, body: InstagramCredentialImportRequest) =>
    apiFetch<CredentialStatus>(`/api/channels/${id}/credentials/instagram/import`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  startYouTubeOAuth: (id: string, body: Pick<YouTubeCredentialImportRequest,
    'client_id' | 'client_secret' | 'project_id'>) =>
    apiFetch<{ authorization_url: string }>(
      `/api/channels/${id}/credentials/youtube/oauth/start`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),
  verifyYouTube: (id: string) => apiFetch<CredentialStatus>(
    `/api/channels/${id}/credentials/youtube/verify`, { method: 'POST' },
  ),
  verifyInstagram: (id: string) => apiFetch<CredentialStatus>(
    `/api/channels/${id}/credentials/instagram/verify`, { method: 'POST' },
  ),
  revokeInstagram: (id: string) => apiFetch<CredentialStatus>(
    `/api/channels/${id}/credentials/instagram/revoke`, { method: 'POST' },
  ),
  revokeYouTube: (id: string) => apiFetch<CredentialStatus>(
    `/api/channels/${id}/credentials/youtube/revoke`, { method: 'POST' },
  ),
  systemHealth: () => apiFetch<SystemHealth>('/api/system-health'),
  activateChannel: (id: string) => apiFetch<Channel>(
    `/api/channels/${id}/activate`, { method: 'POST' },
  ),
  pauseChannel: (id: string) => apiFetch<Channel>(
    `/api/channels/${id}/pause`, { method: 'POST' },
  ),
  resumeChannel: (id: string) => apiFetch<Channel>(
    `/api/channels/${id}/resume`, { method: 'POST' },
  ),
  archiveChannel: (id: string) => apiFetch<Channel>(
    `/api/channels/${id}/archive`, { method: 'POST' },
  ),

  // Metrics
  metrics: () => apiFetch<MetricRow[]>('/api/metrics'),

  // Ops
  opsFailed: () => apiFetch<FailedVideo[]>('/api/ops/failed'),
  opsWorkerRuns: () => apiFetch<WorkerRun[]>('/api/ops/worker-runs'),
  opsRetry: (videoId: string) =>
    apiFetch<{ ok: boolean }>(`/api/ops/${videoId}/retry`, { method: 'POST' }),
  publicationReconciliation: () => apiFetch<PublicationReconciliationItem[]>(
    '/api/ops/publications/reconciliation',
  ),
  reconcilePublication: (publicationId: number) => apiFetch<PublicationActionResult>(
    `/api/ops/publications/${publicationId}/reconcile`, { method: 'POST' },
  ),
  resolvePublicationFound: (publicationId: number, platformVideoId: string) =>
    apiFetch<PublicationActionResult>(
      `/api/ops/publications/${publicationId}/resolve-found`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ platform_video_id: platformVideoId }),
      },
    ),
  retryPublicationWithRisk: (
    publicationId: number,
    body: { confirmed_account_id: string; confirmation: string; note: string },
  ) => apiFetch<PublicationActionResult>(
    `/api/ops/publications/${publicationId}/retry-with-risk`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  ),
  abandonPublication: (publicationId: number, note: string) =>
    apiFetch<PublicationActionResult>(
      `/api/ops/publications/${publicationId}/abandon`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note }),
      },
    ),

  // Production drafts. Every mutation carries a caller-supplied operation key
  // so a retry replays its result instead of creating a second side effect.
  createDraft: (projectId: string, body: DraftWriteBody, operationKey: string) =>
    apiFetch<ProductionDraft>(
      `/api/projects/${encodeURIComponent(projectId)}/drafts`,
      keyed(operationKey, { method: 'POST', body: JSON.stringify(body) }),
    ),
  listDrafts: (projectId: string) =>
    apiFetch<{ drafts: ProductionDraft[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/drafts`,
    ),
  readDraft: (draftId: string) =>
    apiFetch<ProductionDraft>(`/api/drafts/${encodeURIComponent(draftId)}`),
  updateDraft: (draftId: string, body: DraftUpdateBody, operationKey: string) =>
    apiFetch<ProductionDraft>(
      `/api/drafts/${encodeURIComponent(draftId)}`,
      keyed(operationKey, { method: 'PATCH', body: JSON.stringify(body) }),
    ),
  archiveDraft: (draftId: string, expectedRevision: number, operationKey: string) =>
    apiFetch<ProductionDraft>(
      `/api/drafts/${encodeURIComponent(draftId)}/archive`,
      keyed(operationKey, {
        method: 'POST',
        body: JSON.stringify({ expected_revision: expectedRevision }),
      }),
    ),
  duplicateDraft: (draftId: string, operationKey: string, targetProjectId?: string) =>
    apiFetch<ProductionDraft>(
      `/api/drafts/${encodeURIComponent(draftId)}/duplicate`,
      keyed(operationKey, {
        method: 'POST',
        body: JSON.stringify(targetProjectId ? { target_project_id: targetProjectId } : {}),
      }),
    ),
  draftOptions: (projectId: string) =>
    apiFetch<DraftOptions>(`/api/projects/${encodeURIComponent(projectId)}/draft-options`),
  validateDraft: (draftId: string) =>
    apiFetch<DraftValidation>(`/api/drafts/${encodeURIComponent(draftId)}/validate`, {
      method: 'POST',
    }),
  previewDraft: (draftId: string) =>
    apiFetch<DraftPreview>(`/api/drafts/${encodeURIComponent(draftId)}/preview`, {
      method: 'POST',
    }),
  addReference: (draftId: string, body: AddReferenceBody, operationKey: string) =>
    apiFetch<ReferenceResult>(
      `/api/drafts/${encodeURIComponent(draftId)}/references`,
      keyed(operationKey, { method: 'POST', body: JSON.stringify(body) }),
    ),
  uploadReference: (draftId: string, form: FormData, operationKey: string) =>
    apiFetch<ReferenceResult>(
      `/api/drafts/${encodeURIComponent(draftId)}/references/upload`,
      withKey(operationKey, { method: 'POST', body: form }),
    ),
  listReferences: (draftId: string) =>
    apiFetch<{ references: DraftReference[] }>(
      `/api/drafts/${encodeURIComponent(draftId)}/references`,
    ),
  internalExperiment: (draftId: string) =>
    apiFetch<{ internal_experiment: InternalExperimentAuthorization }>(
      `/api/drafts/${encodeURIComponent(draftId)}/internal-experiment`,
    ),
  removeReference: (
    draftId: string,
    referenceId: string,
    expectedRevision: number,
    operationKey: string,
  ) =>
    apiFetch<{ draft_revision: number }>(
      `/api/drafts/${encodeURIComponent(draftId)}/references/${encodeURIComponent(referenceId)}`,
      keyed(operationKey, {
        method: 'DELETE',
        body: JSON.stringify({ expected_revision: expectedRevision }),
      }),
    ),
  startDraft: (draftId: string, body: StartBody, operationKey: string) =>
    apiFetch<StartResult>(
      `/api/drafts/${encodeURIComponent(draftId)}/start`,
      keyed(operationKey, { method: 'POST', body: JSON.stringify(body) }),
    ),
  startOutcome: (operationKey: string) =>
    apiFetch<StartResult>(`/api/draft-starts/${encodeURIComponent(operationKey)}`),
  production: (videoId: string) =>
    apiFetch<ProductionDetail>(`/api/productions/${encodeURIComponent(videoId)}`),
  adjustProductionAuthorization: (
    videoId: string,
    body: { current_maximum_cents: number | null; new_maximum_cents: number },
  ) =>
    apiFetch<AuthorizationAdjustment>(
      `/api/productions/${encodeURIComponent(videoId)}/authorization`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),

  // Assets
  asset: (videoId: string, kind: string) =>
    apiFetch<{ url: string }>(`/api/videos/${videoId}/asset/${kind}`),
}
