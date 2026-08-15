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
  platform_accounts: Record<string, string> | null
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
  platform_accounts: Record<string, string> | null
  created_at: string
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
  state_before_failure: string | null
  attempts: number
  last_error: string | null
}

export interface WorkerRun {
  id: number
  worker: string
  video_id: string | null
  ok: boolean
  duration_ms: number | null
  cost_cents: number | null
  error: string | null
  started_at: string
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

// --- Fetch helper ---

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { credentials: 'include', ...init })
  if (res.status === 401) {
    window.location.href = '/login'
    throw new Error('Unauthenticated')
  }
  if (!res.ok) {
    const text = await res.text()
    throw new Error(`${res.status}: ${text}`)
  }
  return res.json() as Promise<T>
}

// --- API functions ---

export const api = {
  // Auth
  login: (password: string) =>
    apiFetch<{ ok: boolean }>('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password }),
    }),

  logout: () => apiFetch<{ ok: boolean }>('/api/auth/logout'),

  // Board
  board: () => apiFetch<BoardCounts>('/api/board'),
  videos: () => apiFetch<VideoSummary[]>('/api/videos'),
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

  // Metrics
  metrics: () => apiFetch<MetricRow[]>('/api/metrics'),

  // Ops
  opsFailed: () => apiFetch<FailedVideo[]>('/api/ops/failed'),
  opsWorkerRuns: () => apiFetch<WorkerRun[]>('/api/ops/worker-runs'),
  opsRetry: (videoId: string) =>
    apiFetch<{ ok: boolean }>(`/api/ops/${videoId}/retry`, { method: 'POST' }),

  // Assets
  asset: (videoId: string, kind: string) =>
    apiFetch<{ url: string }>(`/api/videos/${videoId}/asset/${kind}`),
}
