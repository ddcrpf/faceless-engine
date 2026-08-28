"""Publishing workers for channel-authorized platforms."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import desc, select

from engine import profiles, schema, storage
from engine.channel_platforms import validate_enabled_platforms
from engine.credential_crypto import load_cipher
from engine.credentials import CredentialUnavailable
from engine.db import tx
from engine.pipeline import (
    ChannelHoldRequired,
    WorkClaim,
    renew_lease,
    transition,
    worker,
)
from engine.platforms.instagram import (
    InstagramClient,
    InstagramCredentialError,
    InstagramIdentityMismatch,
)
from engine.platforms.instagram_transport import (
    InstagramAuthorizationFailed,
    PublishDefinitelyRejected,
    PublishOutcomeUnknown,
)
from engine.platforms.youtube import (
    UploadMetadata,
    YouTubeClient,
    YouTubeCredentialError,
    YouTubeIdentityMismatch,
)
from engine.platforms.youtube_resumable import (
    UploadDefinitelyRejected,
    UploadOutcomeUnknown,
    UploadSessionInterrupted,
    UploadStillInProgress,
    YouTubeAuthorizationFailed,
)
from engine.publication_attempts import (
    begin_attempt,
    mark_definite_failure,
    mark_live,
    mark_reconciling,
)
from engine.publication_containers import load_container, record_container
from engine.publication_progress import record_progress
from engine.publication_sessions import load_session_uri, store_session_uri
from engine.publications import (
    PublicationOperation,
    PublicationState,
    RemotePublication,
    ensure_operation,
)
from engine.reconciliation import (
    DefinitelyAbsent,
    Found,
    Resumable,
    Unresolved,
    reconcile_instagram_publication,
    reconcile_publication,
)
from engine.states import State


def _renew(claim: WorkClaim) -> None:
    with tx() as conn:
        renew_lease(conn, claim)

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


class UnsupportedPlatform(RuntimeError):
    """A channel enabled a platform that has no publisher.

    Raised before any publication row exists, so an unimplemented platform
    cannot leave a half-created operation behind.
    """


@dataclass(frozen=True)
class PublishContext:
    """Everything a platform publisher needs, resolved once by `publish()`.

    The durable-operation lifecycle -- creating it, honouring an already-live
    or reconciliation-required state, and the final transition -- stays in
    `publish()`. A publisher only performs its platform's side effect.
    """

    claim: WorkClaim
    platform: str
    channel_id: str
    video_id: str
    title: str
    description: str
    render_uri: str
    cfg: object
    ai_disclosure: bool
    operation: PublicationOperation


PUBLISHERS: dict[str, Callable[[PublishContext], None]] = {}


def publisher(platform: str):
    """Register the publisher for one platform, mirroring `@worker(State.X)`."""

    def register(fn: Callable[[PublishContext], None]):
        PUBLISHERS[platform] = fn
        return fn

    return register


def resolve_publisher(platform: str) -> Callable[[PublishContext], None]:
    try:
        return PUBLISHERS[platform]
    except KeyError:
        raise UnsupportedPlatform(
            f"no publisher is registered for platform {platform!r}"
        ) from None


def _youtube_client(channel_id: str) -> YouTubeClient:
    try:
        client = YouTubeClient.for_channel(channel_id)
        client.verify_identity()
        return client
    except CredentialUnavailable as exc:
        reason = "credential.revoked" if "revoked" in str(exc) else "credential.missing"
        raise ChannelHoldRequired(channel_id, reason) from None
    except YouTubeIdentityMismatch:
        raise ChannelHoldRequired(channel_id, "credential.identity_mismatch") from None
    except YouTubeCredentialError:
        raise ChannelHoldRequired(channel_id, "credential.error") from None


def _progress_callback(claim, publication_id, attempt_id):
    def progress(confirmed_bytes: int) -> None:
        with tx() as conn:
            renew_lease(conn, claim)
            record_progress(
                conn, claim, publication_id, attempt_id, confirmed_bytes
            )

    return progress


def _session_callback(claim, publication_id, attempt_id, cipher):
    def session(uri: str) -> None:
        with tx() as conn:
            store_session_uri(
                conn, claim, publication_id, attempt_id, uri, cipher
            )

    return session


def _finish_upload_call(claim, operation, attempt, call):
    try:
        result = call()
    except YouTubeAuthorizationFailed:
        raise ChannelHoldRequired(operation.channel_id, "credential.error") from None
    except UploadDefinitelyRejected as exc:
        with tx() as conn:
            mark_definite_failure(
                conn, claim, operation.id, attempt.id, exc.code
            )
        raise RuntimeError(exc.code) from None
    except (UploadSessionInterrupted, UploadOutcomeUnknown) as exc:
        with tx() as conn:
            mark_reconciling(conn, claim, operation.id, attempt.id, exc.code)
        raise RuntimeError(exc.code) from None
    if isinstance(result, UploadStillInProgress):
        with tx() as conn:
            mark_reconciling(
                conn,
                claim,
                operation.id,
                attempt.id,
                "youtube.session_interrupted",
            )
        raise RuntimeError("youtube.session_interrupted")
    with tx() as conn:
        mark_live(
            conn,
            claim,
            operation.id,
            attempt.id,
            RemotePublication(result.platform_video_id, result.url),
        )


def _start_upload(claim, operation, client, render_path, metadata, cipher) -> None:
    with tx() as conn:
        attempt = begin_attempt(conn, claim, operation.id, "new_upload")
    _finish_upload_call(
        claim,
        operation,
        attempt,
        lambda: client.start_upload(
            render_path,
            metadata,
            operation.operation_marker,
            _session_callback(claim, operation.id, attempt.id, cipher),
            _progress_callback(claim, operation.id, attempt.id),
        ),
    )


def _resume_upload(claim, operation, client, render_path, cipher) -> None:
    with tx() as conn:
        source_attempt_id = conn.execute(
            select(schema.publication_attempts.c.id)
            .where(
                schema.publication_attempts.c.publication_id == operation.id,
                schema.publication_attempts.c.operation_id == operation.operation_id,
                schema.publication_attempts.c.session_ciphertext.is_not(None),
            )
            .order_by(desc(schema.publication_attempts.c.attempt_number))
            .limit(1)
        ).scalar_one()
        session_uri = load_session_uri(
            conn, operation.id, source_attempt_id, cipher
        )
        attempt = begin_attempt(conn, claim, operation.id, "resume")
        store_session_uri(
            conn, claim, operation.id, attempt.id, session_uri, cipher
        )
    _finish_upload_call(
        claim,
        operation,
        attempt,
        lambda: client.resume_upload(
            session_uri,
            render_path,
            _progress_callback(claim, operation.id, attempt.id),
        ),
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
            select(schema.channels.c.enabled_platforms)
            .where(schema.channels.c.id == video_row.channel_id)
        ).one()

    cfg = profiles.resolve(video_id)
    platforms = validate_enabled_platforms(cfg, list(channel_row.enabled_platforms or []))
    platform = platforms[0]
    # Resolved before the operation exists, so an unimplemented platform cannot
    # leave a half-created publication row behind.
    platform_publisher = resolve_publisher(platform)

    with tx() as conn:
        operation = ensure_operation(conn, claim, platform)
    if operation.state is PublicationState.LIVE:
        with tx() as conn:
            transition(conn, claim, State.PUBLISHED)
        return
    if operation.state is PublicationState.RECONCILIATION_REQUIRED:
        raise ChannelHoldRequired(
            video_row.channel_id, "publication.reconciliation_required"
        )

    platform_publisher(
        PublishContext(
            claim=claim,
            platform=platform,
            channel_id=video_row.channel_id,
            video_id=video_id,
            title=topic_row.title,
            description=_build_description(topic_row.angle, script_row.body),
            render_uri=render_asset.uri,
            cfg=cfg,
            ai_disclosure=bool(cfg["publish"].get("ai_disclosure", False)),
            operation=operation,
        )
    )

    with tx() as conn:
        transition(conn, claim, State.PUBLISHED)


@publisher("youtube")
def _publish_youtube(context: PublishContext) -> None:
    claim, operation = context.claim, context.operation
    client = _youtube_client(context.channel_id)
    yt_cfg = context.cfg["publish"].get("youtube", {})
    metadata = UploadMetadata(
        title=context.title,
        description=context.description,
        category_id=str(yt_cfg.get("category_id", "27")),
        made_for_kids=bool(yt_cfg.get("made_for_kids", False)),
        ai_disclosure=context.ai_disclosure,
    )
    cipher = load_cipher()
    with tempfile.TemporaryDirectory() as tmp_str:
        render_path = Path(tmp_str) / "render.mp4"
        _renew(claim)
        storage.download(context.render_uri, render_path)
        if operation.state in (
            PublicationState.UPLOADING,
            PublicationState.RECONCILING,
        ):
            result = reconcile_publication(
                operation.id,
                claim=claim,
                client=client,
                cipher=cipher,
                content_length=render_path.stat().st_size,
            )
            if isinstance(result, Unresolved):
                raise ChannelHoldRequired(
                    context.channel_id, "publication.reconciliation_required"
                )
            if isinstance(result, Resumable):
                _resume_upload(claim, operation, client, render_path, cipher)
        else:
            _start_upload(claim, operation, client, render_path, metadata, cipher)



def _build_description(angle: str, script: str) -> str:
    first_line = script.split("\n")[0][:200]
    return f"{angle}\n\n{first_line}"


# --------------------------------------------------------------------------
# Instagram Reels
# --------------------------------------------------------------------------


def _instagram_client(channel_id: str) -> InstagramClient:
    try:
        client = InstagramClient.for_channel(channel_id)
        client.verify_identity()
        return client
    except CredentialUnavailable as exc:
        reason = "credential.revoked" if "revoked" in str(exc) else "credential.missing"
        raise ChannelHoldRequired(channel_id, reason) from None
    except InstagramIdentityMismatch:
        raise ChannelHoldRequired(channel_id, "credential.identity_mismatch") from None
    except (InstagramCredentialError, InstagramAuthorizationFailed):
        raise ChannelHoldRequired(channel_id, "credential.error") from None


def _reel_caption(context: PublishContext) -> str:
    """No operation marker. Design decision 4: the caption is read by humans."""
    return f"{context.title}\n\n{context.description}"


def _create_reel_container(context: PublishContext, client, attempt) -> str:
    """Create the container and persist it before anything can publish.

    The ordering is the safety property: a container recorded after a lost
    publish response would be unrecoverable.
    """
    claim, operation = context.claim, context.operation
    video_url = storage.presigned_url(context.render_uri)
    container_id = client.create_container(
        video_url=video_url,
        caption=_reel_caption(context),
        is_ai_generated=context.ai_disclosure,
    )
    with tx() as conn:
        record_container(conn, claim, operation.id, attempt.id, container_id)
    _renew(claim)
    client.await_container(container_id)
    return container_id


def _finish_reel(context: PublishContext, client, attempt, container_id: str) -> None:
    claim, operation = context.claim, context.operation
    try:
        reel = client.publish(container_id)
    except PublishDefinitelyRejected:
        with tx() as conn:
            mark_definite_failure(
                conn, claim, operation.id, attempt.id, "instagram.rejected"
            )
        raise RuntimeError("instagram.rejected") from None
    except PublishOutcomeUnknown:
        # A Reel may be live. Never retry blindly from here.
        with tx() as conn:
            mark_reconciling(
                conn, claim, operation.id, attempt.id, "instagram.outcome_unknown"
            )
        raise RuntimeError("instagram.outcome_unknown") from None
    with tx() as conn:
        mark_live(
            conn,
            claim,
            operation.id,
            attempt.id,
            RemotePublication(reel.platform_video_id, reel.url),
        )


@publisher("instagram")
def _publish_instagram(context: PublishContext) -> None:
    claim, operation = context.claim, context.operation
    client = _instagram_client(context.channel_id)

    if operation.state in (PublicationState.UPLOADING, PublicationState.RECONCILING):
        result = reconcile_instagram_publication(
            operation.id, claim=claim, client=client
        )
        if isinstance(result, Found):
            return
        if isinstance(result, DefinitelyAbsent):
            # No Reel exists, so this is an ordinary failure, not an operator
            # question. Holding the channel here would turn a retryable attempt
            # into a stuck production nobody is waiting on.
            raise RuntimeError(result.reason)
        if not isinstance(result, Resumable):
            raise ChannelHoldRequired(
                context.channel_id, "publication.reconciliation_required"
            )
        with tx() as conn:
            container_id = load_container(conn, operation.id)
            attempt = begin_attempt(conn, claim, operation.id, "resume")
    else:
        with tx() as conn:
            attempt = begin_attempt(conn, claim, operation.id, "new_upload")
        container_id = _create_reel_container(context, client, attempt)

    _finish_reel(context, client, attempt, container_id)
