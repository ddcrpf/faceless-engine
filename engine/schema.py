"""Schema. SQLAlchemy Core so the same definition runs on SQLite (local dev,
tests) and Postgres (prod). pgvector columns are added by a Postgres-only
migration; see migrations/002_pgvector.sql.

Design notes live in DESIGN.md Part 3. The load-bearing ones:
  - video 1:N publications; metrics hang off publication, not video
  - script_versions is append-only; it is the training corpus
  - every generated artifact records the prompt_version + effective_config id
  - cost_cents everywhere
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _ts(name: str, **kw):
    return Column(name, DateTime(timezone=True), **kw)


# --------------------------------------------------------------------------
# Identity & projects (private beta)
# --------------------------------------------------------------------------

# A project is exactly one connected social account. It is the authorization
# boundary for the whole product; channels stay as the worker-facing handle and
# are bridged to a project by channels.project_id.

PROJECT_PLATFORMS = ("instagram", "youtube")

STREAM_KEYS_BY_PLATFORM = {
    "instagram": ("instagram_reel", "instagram_feed", "instagram_story"),
    "youtube": ("youtube_short", "youtube_longform"),
}

STREAM_KEYS = tuple(k for keys in STREAM_KEYS_BY_PLATFORM.values() for k in keys)

# Streams that can actually be produced today. Publishing resolves its
# destination from channels.enabled_platforms[0] and ignores the stream key
# entirely, so only the vertical short-form path exists: a YouTube upload and an
# Instagram Reel. The rest are declared destinations with no production path.
#
# This is the one place that answers "can we make this?", so the enable
# boundary and any future production-start boundary agree.
PRODUCIBLE_STREAM_KEYS = ("youtube_short", "instagram_reel")

PROFILE_SCOPES = ("workspace", "project", "stream")
DRAFT_STATUSES = ("editable", "started", "archived")
DRAFT_REFERENCE_SOURCE_KINDS = ("description", "url", "upload")
DRAFT_OPERATION_STATES = ("committed", "uncertain")

# The workspace profile is a single row. scope_ref is NOT NULL and empty for it
# because SQL treats NULLs as distinct in a unique constraint, so a nullable
# scope_ref would let a second workspace profile exist.
WORKSPACE_SCOPE_REF = ""

INVITATION_STATES = ("pending", "accepted", "revoked", "expired")


def _in_list(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


# Invitation-only. There is no signup row to create; a user exists because an
# operator bootstrapped them or an invitation was accepted.
users = Table(
    "users",
    metadata,
    Column("id", String, primary_key=True),
    Column("email", String, nullable=False),          # stored strip().lower()
    Column("google_subject", String),                 # set on first Google sign-in
    Column("display_name", String),
    _ts("created_at", nullable=False, default=_now),
    _ts("last_login_at"),
    _ts("disabled_at"),
    UniqueConstraint("email", name="uq_users_email"),
    UniqueConstraint("google_subject", name="uq_users_google_subject"),
)

projects = Table(
    "projects",
    metadata,
    Column("id", String, primary_key=True),
    Column("display_name", String, nullable=False),
    Column("platform", String, nullable=False),
    Column("timezone", String, nullable=False, default="UTC"),
    Column("monthly_budget_cents", Integer),
    Column("status", String, nullable=False, default="active"),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(_in_list("platform", PROJECT_PLATFORMS), name="ck_projects_platform"),
)

# Private beta membership is all-or-nothing: a row here means full access.
# invited_by_user_id is kept so ownership history survives into a later role
# model without reconstructing it.
project_members = Table(
    "project_members",
    metadata,
    Column("id", String, primary_key=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("user_id", String, ForeignKey("users.id"), nullable=False, index=True),
    Column("invited_by_user_id", String, ForeignKey("users.id")),
    _ts("joined_at", nullable=False, default=_now),
    UniqueConstraint("project_id", "user_id", name="uq_project_member"),
)

project_invitations = Table(
    "project_invitations",
    metadata,
    Column("id", String, primary_key=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("email", String, nullable=False),           # stored strip().lower()
    Column("invited_by_user_id", String, ForeignKey("users.id"), nullable=False),
    Column("state", String, nullable=False, default="pending"),
    _ts("expires_at", nullable=False),
    _ts("accepted_at"),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(_in_list("state", INVITATION_STATES), name="ck_project_invitation_state"),
)

# Partial unique index rather than a plain constraint: re-inviting after a
# revoked or expired invitation must stay possible, so only pending rows collide.
Index(
    "uq_project_invitation_pending",
    project_invitations.c.project_id,
    project_invitations.c.email,
    unique=True,
    sqlite_where=project_invitations.c.state == "pending",
    postgresql_where=project_invitations.c.state == "pending",
)

project_streams = Table(
    "project_streams",
    metadata,
    Column("id", String, primary_key=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("key", String, nullable=False),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("settings", JSON, nullable=False, default=dict),
    Column("monthly_budget_cents", Integer),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(_in_list("key", STREAM_KEYS), name="ck_project_stream_key"),
    UniqueConstraint("project_id", "key", name="uq_project_stream"),
)

# Connection identity and health only. Encrypted tokens stay in the credential
# service; nothing secret may land in `metadata` or `capabilities`.
project_connections = Table(
    "project_connections",
    metadata,
    Column("id", String, primary_key=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("platform", String, nullable=False),
    Column("external_account_id", String),
    Column("handle", String),
    Column("status", String, nullable=False, default="disconnected"),
    Column("capabilities", JSON, nullable=False, default=list),
    Column("metadata", JSON, nullable=False, default=dict),
    _ts("verified_at"),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(
        _in_list("platform", PROJECT_PLATFORMS), name="ck_project_connection_platform"
    ),
    UniqueConstraint("external_account_id", name="uq_project_connection_account"),
    UniqueConstraint("project_id", "platform", name="uq_project_connection_platform"),
)

# Sign-in handshake state. Same shape as channel_connection_attempts: the raw
# state, code, and ID token are never persisted -- only a hash and a sealed blob.
auth_oauth_attempts = Table(
    "auth_oauth_attempts",
    metadata,
    Column("id", String, primary_key=True),
    Column("state_hash", String, nullable=False),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("nonce", LargeBinary, nullable=False),
    Column("key_version", String, nullable=False),
    _ts("expires_at", nullable=False),
    _ts("consumed_at"),
    _ts("created_at", nullable=False, default=_now),
    UniqueConstraint("state_hash", name="uq_auth_oauth_attempt_state"),
)

# Append-only. Who did what to which project, with redacted before/after detail.
audit_events = Table(
    "audit_events",
    metadata,
    Column("id", String, primary_key=True),
    Column("actor_user_id", String, ForeignKey("users.id"), index=True),
    Column("project_id", String, ForeignKey("projects.id"), index=True),
    Column("kind", String, nullable=False),           # project.created|project.member_invited
    Column("target_type", String, nullable=False),
    Column("target_id", String, nullable=False),
    Column("detail", JSON, nullable=False, default=dict),
    _ts("created_at", nullable=False, default=_now, index=True),
)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

# A channel is one (niche, platform-account) home. Workers are niche-agnostic
# and load everything they need by channel_id -> project_id -> creative profile.
channels = Table(
    "channels",
    metadata,
    Column("id", String, primary_key=True),          # e.g. "history-anim-en"
    Column("display_name", String, nullable=False),
    Column("niche_key", String, nullable=False),     # dir under niches/
    Column("active", Boolean, nullable=False, default=True),
    Column("status", String, nullable=False, default="draft"),
    Column("timezone", String, nullable=False, default="UTC"),
    Column("weekly_target", Integer, nullable=False, default=7),
    Column("cadence", JSON, nullable=False, default=dict),
    Column("monthly_budget_cents", Integer),
    Column("storage_prefix", String),
    Column("platform_accounts", JSON, nullable=False, default=dict),
    Column("enabled_platforms", JSON, nullable=False, default=lambda: ["youtube"]),
    # Compatibility bridge to the project domain, not a second authorization
    # source: workers still resolve everything by channel_id.
    Column("project_id", String, ForeignKey("projects.id")),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    UniqueConstraint("project_id", name="uq_channels_project"),
)

channel_credentials = Table(
    "channel_credentials",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False, index=True),
    Column("platform", String, nullable=False),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("nonce", LargeBinary, nullable=False),
    Column("key_version", String, nullable=False),
    Column("metadata", JSON, nullable=False, default=dict),
    Column("status", String, nullable=False, default="connected"),
    Column("scopes", JSON, nullable=False, default=list),
    _ts("expires_at"),
    _ts("verified_at"),
    _ts("refreshed_at"),
    Column("last_error", Text),
    _ts("revoked_at"),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    UniqueConstraint("channel_id", "platform", name="uq_channel_credential_platform"),
)

channel_connection_attempts = Table(
    "channel_connection_attempts",
    metadata,
    Column("id", String, primary_key=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False, index=True),
    Column("platform", String, nullable=False),
    Column("state_hash", String, nullable=False, unique=True),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("nonce", LargeBinary, nullable=False),
    Column("key_version", String, nullable=False),
    _ts("expires_at", nullable=False),
    _ts("consumed_at"),
    _ts("created_at", nullable=False, default=_now),
)

# Creative configuration. Replaced niche_config_versions, which held a hash of
# a YAML file in git. Versions are immutable and append-only -- the same
# discipline script_versions follows, and for the same reason: this is the
# record of what made a published item.
creative_profiles = Table(
    "creative_profiles",
    metadata,
    Column("id", String, primary_key=True),
    Column("scope", String, nullable=False),
    Column("scope_ref", String, nullable=False),
    Column("active_version_id", Integer),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(_in_list("scope", PROFILE_SCOPES), name="ck_profile_scope"),
    UniqueConstraint("scope", "scope_ref", name="uq_profile_scope"),
)

creative_profile_versions = Table(
    "creative_profile_versions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("profile_id", String, ForeignKey("creative_profiles.id"), nullable=False,
           index=True),
    Column("version_no", Integer, nullable=False),
    # Complete at workspace scope; partial at project and stream scope -- a
    # child version carries only what it overrides.
    Column("groups", JSON, nullable=False),
    Column("content_hash", String, nullable=False),
    Column("note", Text),
    Column("created_by", String, ForeignKey("users.id")),
    _ts("created_at", nullable=False, default=_now),
    UniqueConstraint("profile_id", "version_no", name="uq_profile_version_no"),
    UniqueConstraint("profile_id", "content_hash", name="uq_profile_version_hash"),
)

# The flattened result of resolving the layers, deduplicated by content hash.
# This is what an item pins.
effective_configs = Table(
    "effective_configs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("content_hash", String, nullable=False, unique=True),
    Column("config", JSON, nullable=False),
    _ts("first_seen_at", nullable=False, default=_now),
)


# Creator work that has not yet entered the paid production pipeline. Drafts
# are project-scoped and remain independently addressable after a start records
# their approved revision as provenance.
production_drafts = Table(
    "production_drafts",
    metadata,
    Column("id", String, primary_key=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("created_by_user_id", String, ForeignKey("users.id"), nullable=False, index=True),
    Column("revision", Integer, nullable=False, default=1),
    Column("status", String, nullable=False, default="editable"),
    Column("working_title", String),
    Column("stream_key", String),
    Column("brief", JSON),
    Column("profile_override", JSON),
    Column("approval_override", JSON),
    Column("max_authorized_cost_cents", Integer),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(_in_list("status", DRAFT_STATUSES), name="ck_production_draft_status"),
    CheckConstraint("revision >= 1", name="ck_production_draft_revision"),
)

production_draft_references = Table(
    "production_draft_references",
    metadata,
    Column("id", String, primary_key=True),
    Column("draft_id", String, ForeignKey("production_drafts.id"), nullable=False, index=True),
    Column("source_kind", String, nullable=False),
    Column("source_value", Text),
    Column("storage_uri", String),
    Column("display_name", String),
    Column("media_type", String),
    Column("intended_use", String),
    Column("rights_status", String),
    Column("attribution", Text),
    Column("restrictions", Text),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(
        _in_list("source_kind", DRAFT_REFERENCE_SOURCE_KINDS),
        name="ck_production_draft_reference_source_kind",
    ),
)

draft_operations = Table(
    "draft_operations",
    metadata,
    Column("id", String, primary_key=True),
    Column("actor_user_id", String, ForeignKey("users.id"), nullable=False, index=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("operation_key", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("request_hash", String, nullable=False),
    Column("state", String, nullable=False, default="committed"),
    Column("draft_id", String, ForeignKey("production_drafts.id"), index=True),
    Column("result", JSON),
    _ts("created_at", nullable=False, default=_now),
    CheckConstraint(_in_list("state", DRAFT_OPERATION_STATES), name="ck_draft_operation_state"),
    UniqueConstraint("actor_user_id", "operation_key", name="uq_draft_operation_actor_key"),
)

draft_cost_previews = Table(
    "draft_cost_previews",
    metadata,
    Column("id", String, primary_key=True),
    Column("draft_id", String, ForeignKey("production_drafts.id"), nullable=False, index=True),
    Column("draft_revision", Integer, nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("low_cents", Integer, nullable=False),
    Column("likely_cents", Integer, nullable=False),
    Column("high_cents", Integer, nullable=False),
    Column("stage_breakdown", JSON, nullable=False),
    Column("assumptions", JSON, nullable=False),
    Column("unpriced_stages", JSON, nullable=False),
    Column("currency", String, nullable=False),
    Column("budget_snapshot", JSON, nullable=False),
    _ts("created_at", nullable=False, default=_now),
    UniqueConstraint("draft_id", "fingerprint", name="uq_draft_cost_preview_fingerprint"),
)


# Prompts are versioned separately from the rest of config: they change most
# often and attribution ("did my March edit help?") depends on this.
prompt_versions = Table(
    "prompt_versions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("kind", String, nullable=False),          # topic|script|factcheck|caption
    Column("content_hash", String, nullable=False),
    Column("body", Text, nullable=False),
    Column("note", Text),                            # why this version exists
    _ts("created_at", nullable=False, default=_now),
    UniqueConstraint("project_id", "kind", "content_hash", name="uq_prompt_project_hash"),
)

# The few-shot pool. Grows over time; Gate 2 edits get promoted in here and the
# weakest example retired. Sampled randomly per generation to resist mode
# collapse -- see DESIGN.md Part 1 §1.
script_examples = Table(
    "script_examples",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("form_key", String, nullable=False),      # which structure it demonstrates
    Column("body", Text, nullable=False),
    Column("source", String, nullable=False),        # seed|promoted_from_gate2
    Column("source_video_id", String),
    Column("weight", Float, nullable=False, default=1.0),
    Column("active", Boolean, nullable=False, default=True),
    _ts("created_at", nullable=False, default=_now),
)

experiments = Table(
    "experiments",
    metadata,
    Column("id", String, primary_key=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False),
    Column("hypothesis", Text, nullable=False),
    Column("dimension", String, nullable=False),     # hook|caption_style|title|post_time
    Column("variants", JSON, nullable=False),        # {"a": {...}, "b": {...}}
    Column("primary_metric", String, nullable=False),
    Column("status", String, nullable=False, default="active"),
    _ts("started_at", nullable=False, default=_now),
    _ts("ended_at"),
)


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------

topics = Table(
    "topics",
    metadata,
    Column("id", String, primary_key=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False),
    Column("batch_id", String, nullable=False, index=True),   # Gate 1 works in batches
    Column("title", String, nullable=False),
    Column("angle", Text, nullable=False),
    Column("why_now", Text),
    Column("form_key", String, nullable=False),               # anti-template rotation
    Column("embedding_json", JSON),                           # SQLite fallback; pgvector in prod
    Column("dedupe_score", Float),                            # max cosine vs. prior topics
    Column("rank_score", Float),
    Column("prompt_version_id", Integer, ForeignKey("prompt_versions.id")),
    Column("cost_cents", Float, nullable=False, default=0.0),
    _ts("created_at", nullable=False, default=_now),
)

videos = Table(
    "videos",
    metadata,
    Column("id", String, primary_key=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False),
    Column("topic_id", String, ForeignKey("topics.id"), nullable=False),
    Column("state", String, nullable=False, index=True),
    Column("state_before_failure", String),
    Column("form_key", String, nullable=False),
    # The item layer, and the pin to what resolving it produced. Both are
    # recorded: the override says what the user asked for, the pin says what
    # actually ran.
    Column("profile_override", JSON),
    Column("effective_config_id", Integer, ForeignKey("effective_configs.id")),
    # Nullability preserves legacy items, which did not originate from a
    # creator draft. New starts record the exact creator-selected provenance.
    Column("stream_key", String),
    Column("production_draft_id", String, ForeignKey("production_drafts.id")),
    Column("production_brief", JSON),
    Column("authorized_cost_cents", Integer),
    # A person reviewed this video's anomalous spend and permitted it up to
    # this figure. Null means the single-video anomaly pause still applies as
    # written: raising the captured maximum alone must not move it, or a video
    # the pause stopped would silently resume.
    Column("anomaly_pause_released_cents", Integer),
    # Baked in from day one even though v1 doesn't act on them (DESIGN.md §8).
    Column("experiment_id", String, ForeignKey("experiments.id")),
    Column("variant_key", String),
    Column("attempts", Integer, nullable=False, default=0),
    _ts("next_attempt_at"),
    Column("lease_token", String),
    Column("leased_by", String),
    _ts("lease_expires_at"),
    _ts("attempt_started_at"),
    Column("hold_reason", String),
    _ts("held_at"),
    Column("last_error", Text),
    Column("cost_cents", Float, nullable=False, default=0.0),
    _ts("created_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    _ts("published_at"),
    UniqueConstraint("production_draft_id", name="uq_videos_production_draft_id"),
)

Index(
    "ix_videos_workqueue",
    videos.c.state,
    videos.c.next_attempt_at,
    videos.c.lease_expires_at,
)

production_starts = Table(
    "production_starts",
    metadata,
    Column("id", String, primary_key=True),
    Column("draft_id", String, ForeignKey("production_drafts.id"), nullable=False),
    Column("operation_id", String, ForeignKey("draft_operations.id"), nullable=False),
    Column("actor_user_id", String, ForeignKey("users.id"), nullable=False, index=True),
    Column("project_id", String, ForeignKey("projects.id"), nullable=False, index=True),
    Column("draft_revision", Integer, nullable=False),
    Column("stream_key", String, nullable=False),
    Column("destination_snapshot", JSON, nullable=False),
    Column("effective_config_id", Integer, ForeignKey("effective_configs.id"), nullable=False),
    Column("cost_preview_id", String, ForeignKey("draft_cost_previews.id"), nullable=False),
    Column("max_authorized_cost_cents", Integer, nullable=False),
    Column("approval_snapshot", JSON, nullable=False),
    Column("rights_snapshot", JSON, nullable=False),
    Column("video_id", String, ForeignKey("videos.id"), nullable=False),
    _ts("created_at", nullable=False, default=_now),
    UniqueConstraint("draft_id", name="uq_production_start_draft"),
    UniqueConstraint("operation_id", name="uq_production_start_operation"),
    UniqueConstraint("video_id", name="uq_production_start_video"),
)

# Append-only. Never UPDATE. This table is the feedback-loop corpus.
script_versions = Table(
    "script_versions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("video_id", String, ForeignKey("videos.id"), nullable=False, index=True),
    Column("n", Integer, nullable=False),                     # 1,2,3...
    Column("source", String, nullable=False),                 # ai_draft|human_edit|ai_revision
    Column("body", Text, nullable=False),
    Column("hook", Text),
    Column("beats", JSON),                                    # skeleton, for Gate 2 variety view
    Column("word_count", Integer),
    Column("est_duration_s", Float),
    Column("prompt_version_id", Integer, ForeignKey("prompt_versions.id")),
    Column("example_ids", JSON),                              # which few-shots were sampled
    Column("human_note", Text),                               # your Gate 2 markup rationale
    Column("cost_cents", Float, nullable=False, default=0.0),
    _ts("created_at", nullable=False, default=_now),
    UniqueConstraint("video_id", "n", name="uq_script_version"),
)

# One row per checkable claim -- not a blob. Lets Gate 2 render a checklist and
# lets you later ask which topics produce the most unsupported claims.
fact_checks = Table(
    "fact_checks",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("script_version_id", Integer, ForeignKey("script_versions.id"),
           nullable=False, index=True),
    Column("claim", Text, nullable=False),
    Column("verdict", String, nullable=False),   # supported|disputed|unsupported|unverifiable
    Column("confidence", Float),
    Column("evidence", Text),
    Column("sources", JSON),
    Column("human_override", String),            # you can overrule the checker
    _ts("created_at", nullable=False, default=_now),
)

# A shot is niche-agnostic: the Renderer decides what it looks like.
shots = Table(
    "shots",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("video_id", String, ForeignKey("videos.id"), nullable=False, index=True),
    Column("idx", Integer, nullable=False),
    Column("narration_start_s", Float),
    Column("narration_end_s", Float),
    Column("intent", Text, nullable=False),      # what this shot must communicate
    Column("visual_prompt", Text),
    Column("motion", JSON),                      # {"kind":"ken_burns","from":[...],"to":[...]}
    Column("asset_id", Integer),
    UniqueConstraint("video_id", "idx", name="uq_shot_idx"),
)

assets = Table(
    "assets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("video_id", String, ForeignKey("videos.id"), nullable=False, index=True),
    Column("kind", String, nullable=False),      # voice|image|music|render|caption_track
    Column("uri", String, nullable=False),       # r2://bucket/key
    Column("provider", String),
    Column("model_id", String),                  # pin it: vendors deprecate voices/models
    Column("provider_ref", String),              # voice_id, seed, generation id
    Column("params", JSON),
    Column("duration_s", Float),
    Column("bytes", Integer),
    Column("cost_cents", Float, nullable=False, default=0.0),
    _ts("created_at", nullable=False, default=_now),
)

# --------------------------------------------------------------------------
# Distribution & measurement
# --------------------------------------------------------------------------

publications = Table(
    "publications",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False, index=True),
    Column("video_id", String, ForeignKey("videos.id"), nullable=False, index=True),
    Column("platform", String, nullable=False),       # youtube|instagram
    Column("operation_id", String, nullable=False, unique=True),
    Column("operation_marker", String, nullable=False, unique=True),
    Column("state", String, nullable=False),
    Column("attempt_count", Integer, nullable=False, default=0),
    Column("quota_units_estimated", Integer, nullable=False, default=0),
    _ts("upload_started_at"),
    _ts("last_attempt_at"),
    _ts("reconciled_at"),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    Column("ambiguity_code", String),
    Column("upload_lease_token", String),
    Column("platform_video_id", String),
    Column("url", String),
    Column("title", Text),
    Column("caption", Text),
    Column("hashtags", JSON),
    Column("caption_style", String),
    # Platform-level variants live here; content-level variants live on videos.
    Column("experiment_id", String, ForeignKey("experiments.id")),
    Column("variant_key", String),
    Column("ai_disclosure_set", Boolean, nullable=False, default=False),
    _ts("scheduled_for"),
    _ts("published_at"),
    Column("last_error", Text),
    CheckConstraint(
        "state IN ('pending', 'uploading', 'reconciling', 'live', 'failed', "
        "'reconciliation_required', 'removed')",
        name="ck_publication_state",
    ),
    CheckConstraint("attempt_count >= 0", name="ck_publication_attempt_count"),
    CheckConstraint(
        "quota_units_estimated >= 0", name="ck_publication_quota_units"
    ),
    UniqueConstraint("video_id", "platform", name="uq_pub_platform"),
)

publication_attempts = Table(
    "publication_attempts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "publication_id",
        Integer,
        ForeignKey("publications.id"),
        nullable=False,
        index=True,
    ),
    Column("operation_id", String, nullable=False),
    Column("attempt_number", Integer, nullable=False),
    Column("lease_token", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("state", String, nullable=False),
    Column("bytes_confirmed", Integer),
    Column("session_ciphertext", LargeBinary),
    Column("session_nonce", LargeBinary),
    Column("session_key_version", String),
    Column("provider_request_id", String),
    Column("platform_video_id", String),
    Column("quota_units_estimated", Integer, nullable=False, default=0),
    Column("safe_error_code", String),
    _ts("started_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    _ts("completed_at"),
    CheckConstraint("attempt_number > 0", name="ck_publication_attempt_number"),
    CheckConstraint(
        "bytes_confirmed IS NULL OR bytes_confirmed >= 0",
        name="ck_publication_attempt_bytes",
    ),
    CheckConstraint(
        "quota_units_estimated >= 0", name="ck_publication_attempt_quota_units"
    ),
    CheckConstraint(
        "kind IN ('new_upload', 'resume', 'automatic_reconcile', "
        "'operator_reconcile')",
        name="ck_publication_attempt_kind",
    ),
    CheckConstraint(
        "state IN ('started', 'progress', 'succeeded', 'definite_failure', "
        "'ambiguous', 'superseded')",
        name="ck_publication_attempt_state",
    ),
    UniqueConstraint(
        "publication_id", "attempt_number", name="uq_publication_attempt_number"
    ),
)

publication_resolution_events = Table(
    "publication_resolution_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "publication_id",
        Integer,
        ForeignKey("publications.id"),
        nullable=False,
        index=True,
    ),
    Column("prior_operation_id", String, nullable=False),
    Column("replacement_operation_id", String),
    Column("action", String, nullable=False),
    Column("note", Text, nullable=False),
    Column("confirmed_account_id", String, nullable=False),
    _ts("created_at", nullable=False, default=_now),
)

metric_snapshots = Table(
    "metric_snapshots",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("publication_id", Integer, ForeignKey("publications.id"), nullable=False, index=True),
    Column("horizon", String, nullable=False),        # 24h|72h|7d|30d
    _ts("collected_at", nullable=False, default=_now),
    Column("views", Integer),
    Column("impressions", Integer),                   # YT only; CTR denominator
    Column("ctr", Float),                             # the one low-variance A/B metric
    Column("avg_view_duration_s", Float),
    Column("avg_view_pct", Float),
    Column("likes", Integer),
    Column("comments", Integer),
    Column("shares", Integer),
    Column("saves", Integer),
    # Not mapped from Instagram: `follows` is profile-level (IG User insights),
    # not media-level, so it is absent from INSTAGRAM_METRICS. Column stays --
    # another platform may populate it later.
    Column("follows", Integer),
    Column("raw", JSON),
    UniqueConstraint("publication_id", "horizon", name="uq_metric_horizon"),
)

COMMENT_STATES = ("fetched", "drafted", "approved", "rejected", "replied")

# The queue is a state column, not a pipeline the UI has to reconstruct --
# the same choice the video pipeline makes, for the same reason.
#
# `approved` is deliberately distinct from `replied`. Approval is a human
# decision recorded instantly; posting is a durable external call that can fail
# or have an unknown outcome. Collapsing them would make "the member approved"
# and "Instagram accepted" the same fact, and they are not.
instagram_comments = Table(
    "instagram_comments",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("publication_id", Integer, ForeignKey("publications.id"),
           nullable=False, index=True),
    Column("platform_comment_id", String, nullable=False),
    Column("author_username", String),
    Column("text", Text, nullable=False),
    _ts("posted_at", nullable=False),
    Column("state", String, nullable=False, default="fetched"),
    Column("draft_reply", Text),
    Column("approved_reply", Text),
    Column("draft_cost_cents", Float),
    Column("prompt_version_id", Integer, ForeignKey("prompt_versions.id")),
    Column("reply_operation_id", String),
    Column("platform_reply_id", String),
    _ts("replied_at"),
    Column("decided_by", String, ForeignKey("users.id")),
    _ts("decided_at"),
    Column("last_error", String),
    _ts("fetched_at", nullable=False, default=_now),
    _ts("updated_at", nullable=False, default=_now, onupdate=_now),
    CheckConstraint(_in_list("state", COMMENT_STATES), name="ck_comment_state"),
    UniqueConstraint("publication_id", "platform_comment_id",
                     name="uq_comment_platform_id"),
)

# Every human action at every gate. Feeds the feedback loop and answers
# "how much of my time is this system actually costing me".
review_events = Table(
    "review_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("video_id", String, ForeignKey("videos.id"), index=True),
    Column("topic_id", String, ForeignKey("topics.id"), index=True),
    Column("gate", String, nullable=False),           # gate1_topic|gate2_script|gate3_render
    Column("action", String, nullable=False),         # approve|reject|revise|kill
    Column("note", Text),
    Column("seconds_spent", Integer),
    Column("from_state", String),
    Column("to_state", String),
    _ts("created_at", nullable=False, default=_now),
)

# Every cent this system spends, itemised.
#
# A ledger rather than a sum over artifact rows, for two reasons: LLM calls
# produce no artifact row at all (topic proposal, fact-check, shot planning),
# and topic-batch spend is attributed to topics that may be rejected and never
# become videos -- but the money still left the account, on that channel, this
# month. videos.cost_cents is a denormalised cache maintained alongside this.
cost_events = Table(
    "cost_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False, index=True),
    # Null for spend not attributable to one video (e.g. a topic batch).
    Column("video_id", String, ForeignKey("videos.id"), index=True),
    Column("kind", String, nullable=False),      # topic|script|factcheck|voice|image|render
    Column("provider", String, nullable=False),  # anthropic|elevenlabs|replicate|ffmpeg
    Column("cents", Float, nullable=False),
    Column("detail", String),                    # model id, shot index, etc.
    # Returned by the provider on every call and previously discarded. Null
    # for non-LLM spend (voice, image, render) rather than 0, so a NULL never
    # gets mistaken for a call that used zero tokens.
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("model", String),
    _ts("created_at", nullable=False, default=_now, index=True),
)

BUDGET_OVERRUN_KINDS = ("item", "monthly")

# Overruns are events, not state. A row here says "on this date, this limit
# was already exceeded" -- it is not a live comparison, which is why
# limit_cents is stored rather than resolved on read.
budget_overruns = Table(
    "budget_overruns",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("channel_id", String, ForeignKey("channels.id"), nullable=False, index=True),
    Column("video_id", String, ForeignKey("videos.id"), index=True),
    Column("kind", String, nullable=False),
    Column("limit_cents", Integer, nullable=False),
    Column("spent_cents", Integer, nullable=False),
    _ts("detected_at", nullable=False, default=_now),
    _ts("acknowledged_at"),
    Column("acknowledged_by", String, ForeignKey("users.id")),
    CheckConstraint(_in_list("kind", BUDGET_OVERRUN_KINDS), name="ck_budget_overrun_kind"),
)

# A detector can run in both the worker transaction and the claim sweep. The
# partial key leaves monthly events unrestricted while making an item breach a
# single immutable event per video.
Index(
    "uq_budget_overrun_item_video",
    budget_overruns.c.video_id,
    unique=True,
    sqlite_where=budget_overruns.c.kind == "item",
    postgresql_where=budget_overruns.c.kind == "item",
)

# Ops/health view.
worker_runs = Table(
    "worker_runs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("worker", String, nullable=False),
    Column("video_id", String),
    Column("state", String),
    Column("lease_token", String),
    Column("leased_by", String),
    Column("ok", Boolean, nullable=False),
    Column("duration_ms", Integer),
    Column("cost_cents", Float, nullable=False, default=0.0),
    Column("error", Text),
    _ts("started_at", nullable=False, default=_now),
)
