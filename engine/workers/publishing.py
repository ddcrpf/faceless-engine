"""Publishing workers — YouTube + Instagram.

SCHEDULED: immediate pass-through to PUBLISHING.
PUBLISHING: upload render to YouTube (resumable upload) and Instagram (Reels
via Graph API with presigned URL). One publications row per platform.

YouTube credentials are encrypted and scoped by channel. Instagram still uses
the workspace IG_ACCESS_TOKEN until its channel-scoped adapter is implemented.

IG_USER_ID comes from channels.platform_accounts["instagram"]["ig_user_id"]
because it is channel-specific (not a secret).

Instagram long-lived tokens expire at 60 days. Refresh before expiry — the
Ops tab shows PUBLISHING failures which is the signal.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import tempfile
import time
import uuid
from pathlib import Path

import requests
from sqlalchemy import desc, select

from engine import niche as niche_mod
from engine import schema, spend, storage
from engine.credentials import CredentialUnavailable
from engine.db import tx
from engine.pipeline import (
    ChannelHoldRequired,
    LeaseLost,
    WorkClaim,
    renew_lease,
    transition,
    worker,
)
from engine.platforms.youtube import (
    UploadMetadata,
    YouTubeClient,
    YouTubeCredentialError,
    YouTubeIdentityMismatch,
)
from engine.states import State


def _renew(claim: WorkClaim) -> None:
    with tx() as conn:
        renew_lease(conn, claim)

log = logging.getLogger(__name__)

_IG_GRAPH = "https://graph.instagram.com/v21.0"


# --------------------------------------------------------------------------
# SCHEDULED — pass-through
# --------------------------------------------------------------------------


@worker(State.SCHEDULED)
def start_publishing(claim: WorkClaim) -> None:
    with tx() as conn:
        transition(conn, claim, State.PUBLISHING)


# --------------------------------------------------------------------------
# PUBLISHING
# --------------------------------------------------------------------------


def _publication_states(conn, video_id: str) -> dict[str, str]:
    """platform -> state, for rows that already exist."""
    p = schema.publications
    rows = conn.execute(
        select(p.c.platform, p.c.state).where(p.c.video_id == video_id)
    ).all()
    return {r.platform: r.state for r in rows}


def _ensure_pending(
    conn, channel_id: str, video_id: str, platforms: list[str]
) -> None:
    """Create a row per platform we intend to publish to, if absent.

    Idempotent: re-running after a partial publish leaves live rows untouched.
    uq_pub_platform (video_id, platform) makes the row the natural per-platform
    record, so nothing else needs to track which half of a publish succeeded.
    """
    existing = set(_publication_states(conn, video_id))
    for platform in platforms:
        if platform in existing:
            continue
        operation_id = str(uuid.uuid4())
        conn.execute(
            schema.publications.insert().values(
                channel_id=channel_id,
                video_id=video_id,
                platform=platform,
                operation_id=operation_id,
                operation_marker=f"faceless-engine-op:{operation_id}",
                state="pending",
            )
        )


def _mark_live(
    conn, video_id: str, platform: str, *,
    platform_video_id: str, url: str, title: str, caption: str, ai_disclosure: bool,
) -> None:
    """Record a successful publish.

    published_at is the column the Production Calendar and the metrics poller
    both read. Nothing wrote it before, so the calendar rendered zero events
    against real data while its tests passed on hand-seeded rows.
    """
    p = schema.publications
    conn.execute(
        p.update()
        .where(p.c.video_id == video_id, p.c.platform == platform)
        .values(
            state="live",
            platform_video_id=platform_video_id,
            url=url,
            title=title,
            caption=caption,
            ai_disclosure_set=ai_disclosure,
            published_at=dt.datetime.now(dt.timezone.utc),
            last_error=None,
        )
    )


def _mark_failed(conn, video_id: str, platform: str, error: str) -> None:
    p = schema.publications
    conn.execute(
        p.update()
        .where(p.c.video_id == video_id, p.c.platform == platform)
        .values(state="failed", last_error=error[:2000])
    )


@worker(State.PUBLISHING)
def publish(claim: WorkClaim) -> None:
    video_id = claim.video_id
    with tx() as conn:
        video_row = conn.execute(
            select(schema.videos.c.channel_id).where(schema.videos.c.id == video_id)
        ).one()
        topic_row = conn.execute(
            select(schema.topics.c.title, schema.topics.c.angle)
            .select_from(
                schema.videos.join(schema.topics, schema.videos.c.topic_id == schema.topics.c.id)
            )
            .where(schema.videos.c.id == video_id)
        ).one()
        script_row = conn.execute(
            select(schema.script_versions.c.body).where(
                schema.script_versions.c.video_id == video_id
            ).order_by(desc(schema.script_versions.c.n)).limit(1)
        ).one()
        render_asset = conn.execute(
            select(schema.assets.c.uri).where(
                schema.assets.c.video_id == video_id,
                schema.assets.c.kind == "render",
            ).order_by(desc(schema.assets.c.created_at)).limit(1)
        ).one()
        channel_row = conn.execute(
            select(schema.channels.c.platform_accounts, schema.channels.c.niche_key)
            .where(schema.channels.c.id == video_row.channel_id)
        ).one()

    cfg = niche_mod.for_channel(video_row.channel_id)
    platforms = list(cfg["publish"].get("platforms", []))
    ai_disclosure = bool(cfg["publish"].get("ai_disclosure", True))
    title = topic_row.title
    description = _build_description(topic_row.angle, script_row.body)

    # One row per platform, up front. This is what makes a retry resumable:
    # the row records that we intend to publish there, so a second attempt can
    # tell "already live" from "never tried" instead of re-uploading blind.
    with tx() as conn:
        _ensure_pending(conn, video_row.channel_id, video_id, platforms)
        already = _publication_states(conn, video_id)

    todo = [p for p in platforms if already.get(p) != "live"]
    for p in platforms:
        if already.get(p) == "live":
            log.info("skipping %s for %s: already live", p, video_id)

    errors: dict[str, str] = {}
    youtube_client = None
    if "youtube" in todo:
        try:
            youtube_client = YouTubeClient.for_channel(video_row.channel_id)
            youtube_client.verify_identity()
        except CredentialUnavailable as exc:
            reason = "credential.revoked" if "revoked" in str(exc) else "credential.missing"
            raise ChannelHoldRequired(video_row.channel_id, reason) from None
        except YouTubeIdentityMismatch:
            raise ChannelHoldRequired(
                video_row.channel_id, "credential.identity_mismatch"
            ) from None
        except YouTubeCredentialError:
            raise ChannelHoldRequired(video_row.channel_id, "credential.error") from None

    if todo:
        with tempfile.TemporaryDirectory() as tmp_str:
            render_path = Path(tmp_str) / "render.mp4"
            _renew(claim)
            storage.download(render_asset.uri, render_path)
            platform_accounts = channel_row.platform_accounts or {}

            for platform in todo:
                _renew(claim)
                # Each platform is isolated: one failing must not prevent the
                # others, and must not cost a re-upload on the next attempt.
                try:
                    if platform == "youtube":
                        yt_cfg = cfg["publish"].get("youtube", {})
                        pid, url = _publish_youtube(
                            youtube_client,
                            render_path,
                            title=title,
                            description=description,
                            category_id=str(yt_cfg.get("category_id", "27")),
                            made_for_kids=bool(yt_cfg.get("made_for_kids", False)),
                            ai_disclosure=ai_disclosure,
                            on_progress=lambda: _renew(claim),
                        )
                        caption = description
                    elif platform == "instagram":
                        ig_cfg = cfg["publish"].get("instagram", {})
                        # platform_accounts is free-form JSON; a bare string
                        # here used to raise AttributeError rather than the
                        # intended error, after YouTube had already published.
                        ig_account = platform_accounts.get("instagram")
                        ig_user_id = (
                            ig_account.get("ig_user_id", "")
                            if isinstance(ig_account, dict)
                            else ""
                        )
                        if not ig_user_id:
                            raise ValueError(
                                "channels.platform_accounts['instagram']['ig_user_id'] "
                                "not set"
                            )
                        caption = _build_ig_caption(
                            title, topic_row.angle, cfg["publish"].get("hashtags", [])
                        )
                        presigned = storage.presigned_url(render_asset.uri, expires_s=3600)
                        pid, url = _publish_instagram(
                            ig_user_id=ig_user_id,
                            video_url=presigned,
                            caption=caption,
                            share_to_feed=bool(ig_cfg.get("share_to_feed", True)),
                        )
                    else:
                        raise ValueError(f"unknown platform {platform!r}")
                except LeaseLost:
                    raise
                except Exception as exc:  # noqa: BLE001 - recorded per platform below
                    errors[platform] = f"{type(exc).__name__}: {exc}"
                    log.exception("publish to %s failed for %s", platform, video_id)
                    with tx() as conn:
                        _mark_failed(conn, video_id, platform, errors[platform])
                    continue

                with tx() as conn:
                    _mark_live(
                        conn, video_id, platform,
                        platform_video_id=pid, url=url, title=title,
                        caption=caption, ai_disclosure=ai_disclosure,
                    )

    if errors:
        # Stay in PUBLISHING so the tick loop retries. Platforms already live
        # are skipped above, so the retry only re-attempts what actually failed.
        raise RuntimeError(
            "publish incomplete: " + "; ".join(f"{p}: {e}" for p, e in errors.items())
        )

    with tx() as conn:
        transition(conn, claim, State.PUBLISHED)


# --------------------------------------------------------------------------
# YouTube upload
# --------------------------------------------------------------------------


def _publish_youtube(
    client: YouTubeClient,
    video_path: Path,
    *,
    title: str,
    description: str,
    category_id: str,
    made_for_kids: bool,
    ai_disclosure: bool,
    on_progress=None,
) -> tuple[str, str]:
    result = client.upload(
        video_path,
        UploadMetadata(
            title=title,
            description=description,
            category_id=category_id,
            made_for_kids=made_for_kids,
            ai_disclosure=ai_disclosure,
        ),
        on_progress=on_progress,
    )
    return result.platform_video_id, result.url


# --------------------------------------------------------------------------
# Instagram upload
# --------------------------------------------------------------------------


def _ig_token() -> str:
    spend.assert_live("instagram")
    return os.environ["IG_ACCESS_TOKEN"]


def _publish_instagram(
    *,
    ig_user_id: str,
    video_url: str,
    caption: str,
    share_to_feed: bool,
) -> tuple[str, str]:
    token = _ig_token()

    # Step 1 — create media container
    resp = requests.post(
        f"{_IG_GRAPH}/{ig_user_id}/media",
        params={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": str(share_to_feed).lower(),
            "access_token": token,
        },
        timeout=60,
    )
    resp.raise_for_status()
    creation_id = resp.json()["id"]

    # Step 2 — poll until Instagram finishes processing
    for _ in range(20):
        time.sleep(10)
        status_resp = requests.get(
            f"{_IG_GRAPH}/{creation_id}",
            params={"fields": "status_code", "access_token": token},
            timeout=30,
        )
        status_resp.raise_for_status()
        status_code = status_resp.json().get("status_code", "")
        if status_code == "FINISHED":
            break
        if status_code == "ERROR":
            raise RuntimeError(f"Instagram media processing failed: {status_resp.json()}")
    else:
        raise RuntimeError("Instagram media processing timed out after 200s")

    # Step 3 — publish
    pub_resp = requests.post(
        f"{_IG_GRAPH}/{ig_user_id}/media_publish",
        params={"creation_id": creation_id, "access_token": token},
        timeout=30,
    )
    pub_resp.raise_for_status()
    ig_media_id = pub_resp.json()["id"]

    # Fetch permalink
    permalink_resp = requests.get(
        f"{_IG_GRAPH}/{ig_media_id}",
        params={"fields": "permalink", "access_token": token},
        timeout=30,
    )
    permalink = permalink_resp.json().get("permalink", "")
    return ig_media_id, permalink


# --------------------------------------------------------------------------
# Caption helpers
# --------------------------------------------------------------------------


def _build_description(angle: str, script: str) -> str:
    first_line = script.split("\n")[0][:200]
    return f"{angle}\n\n{first_line}"


def _build_ig_caption(title: str, angle: str, hashtags: list[str] | None = None) -> str:
    """Caption for a Reel.

    Hashtags come from the niche config. They used to be hardcoded to
    "#history #shorts #facts" right here in a worker that is supposed to be
    niche-agnostic -- so the science channel would have published Reels tagged
    #history.
    """
    tags = " ".join(t if t.startswith("#") else f"#{t}" for t in (hashtags or []))
    parts = [title, angle] + ([tags] if tags else [])
    return "\n\n".join(parts)
