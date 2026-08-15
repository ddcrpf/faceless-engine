"""Publishing workers — YouTube + Instagram.

SCHEDULED: immediate pass-through to PUBLISHING.
PUBLISHING: upload render to YouTube (resumable upload) and Instagram (Reels
via Graph API with presigned URL). One publications row per platform.

Credentials from env (never stored in DB):
  YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN
  IG_ACCESS_TOKEN

IG_USER_ID comes from channels.platform_accounts["instagram"]["ig_user_id"]
because it is channel-specific (not a secret).

Instagram long-lived tokens expire at 60 days. Refresh before expiry — the
Ops tab shows PUBLISHING failures which is the signal.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import requests
from sqlalchemy import desc, select

from engine import niche as niche_mod
from engine import schema, storage
from engine.db import tx
from engine.pipeline import transition, worker
from engine.states import State

_IG_GRAPH = "https://graph.instagram.com/v21.0"
_YT_TOKEN_URI = "https://oauth2.googleapis.com/token"


# --------------------------------------------------------------------------
# SCHEDULED — pass-through
# --------------------------------------------------------------------------


@worker(State.SCHEDULED)
def start_publishing(video_id: str) -> None:
    with tx() as conn:
        transition(conn, video_id, State.PUBLISHING)


# --------------------------------------------------------------------------
# PUBLISHING
# --------------------------------------------------------------------------


@worker(State.PUBLISHING)
def publish(video_id: str) -> None:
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
    platforms = cfg["publish"].get("platforms", [])
    ai_disclosure = bool(cfg["publish"].get("ai_disclosure", True))
    title = topic_row.title
    description = _build_description(topic_row.angle, script_row.body)

    with tempfile.TemporaryDirectory() as tmp_str:
        render_path = Path(tmp_str) / "render.mp4"
        storage.download(render_asset.uri, render_path)

        platform_accounts = channel_row.platform_accounts or {}

        for platform in platforms:
            if platform == "youtube":
                yt_cfg = cfg["publish"].get("youtube", {})
                platform_video_id, url = _publish_youtube(
                    render_path,
                    title=title,
                    description=description,
                    category_id=str(yt_cfg.get("category_id", "27")),
                    made_for_kids=bool(yt_cfg.get("made_for_kids", False)),
                    ai_disclosure=ai_disclosure,
                )
                with tx() as conn:
                    conn.execute(
                        schema.publications.insert().values(
                            video_id=video_id,
                            platform="youtube",
                            state="live",
                            platform_video_id=platform_video_id,
                            url=url,
                            title=title,
                            caption=description,
                            ai_disclosure_set=ai_disclosure,
                        )
                    )

            elif platform == "instagram":
                ig_cfg = cfg["publish"].get("instagram", {})
                ig_user_id = platform_accounts.get("instagram", {}).get("ig_user_id", "")
                if not ig_user_id:
                    raise ValueError(
                        "channels.platform_accounts['instagram']['ig_user_id'] not set"
                    )
                caption = _build_ig_caption(title, topic_row.angle)
                presigned = storage.presigned_url(render_asset.uri, expires_s=3600)
                ig_id, ig_url = _publish_instagram(
                    ig_user_id=ig_user_id,
                    video_url=presigned,
                    caption=caption,
                    share_to_feed=bool(ig_cfg.get("share_to_feed", True)),
                )
                with tx() as conn:
                    conn.execute(
                        schema.publications.insert().values(
                            video_id=video_id,
                            platform="instagram",
                            state="live",
                            platform_video_id=ig_id,
                            url=ig_url,
                            title=title,
                            caption=caption,
                            ai_disclosure_set=ai_disclosure,
                        )
                    )

    with tx() as conn:
        transition(conn, video_id, State.PUBLISHED)


# --------------------------------------------------------------------------
# YouTube upload
# --------------------------------------------------------------------------


def _yt_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri=_YT_TOKEN_URI,
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
    )
    creds.refresh(Request())
    return creds


def _publish_youtube(
    video_path: Path,
    *,
    title: str,
    description: str,
    category_id: str,
    made_for_kids: bool,
    ai_disclosure: bool,
) -> tuple[str, str]:
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = _yt_credentials()
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": made_for_kids,
            "containsSyntheticMedia": ai_disclosure,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    vid_id = response["id"]
    url = f"https://www.youtube.com/shorts/{vid_id}"
    return vid_id, url


# --------------------------------------------------------------------------
# Instagram upload
# --------------------------------------------------------------------------


def _ig_token() -> str:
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


def _build_ig_caption(title: str, angle: str) -> str:
    return f"{title}\n\n{angle}\n\n#history #shorts #facts"
