"""Instagram Reels client.

Mirrors `YouTubeClient`: resolve a channel-scoped credential, verify the
authenticated account before doing anything public, then perform the platform
side effect. AGENTS.md decision 11 is the rule being honoured -- a token that
resolves to some other account must never be allowed to post.

Publishing a Reel is three steps rather than an upload. The container returned
by step one is the durable handle, and it is what reconciliation interrogates
after a lost response, so callers must persist it before calling `publish`.

This module deliberately never converts `PublishOutcomeUnknown` into a failure.
Reporting "failed" for a Reel that actually posted is exactly how a retry
creates a duplicate.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from engine.credentials import CredentialService, InstagramCredential
from engine.platforms.instagram_transport import (
    ContainerStatus,
    GraphTransport,
    PublishDefinitelyRejected,
)


@dataclass(frozen=True)
class VerifiedInstagramIdentity:
    account_id: str
    username: str


@dataclass(frozen=True)
class PublishedReel:
    platform_video_id: str
    url: str


class InstagramCredentialError(RuntimeError):
    """The stored credential cannot be used."""


class InstagramIdentityMismatch(RuntimeError):
    """The token authenticates a different account than the one registered."""


class InstagramClient:
    #: Meta's documented guidance: query a container's status once per minute,
    #: for no more than five minutes. Polling harder wastes rate limit without
    #: making Meta's encoder finish sooner.
    POLL_INTERVAL_S = 60
    POLL_LIMIT = 5

    def __init__(
        self,
        channel_id: str,
        credential: InstagramCredential,
        service: CredentialService,
        transport,
    ):
        self.channel_id = channel_id
        self.credential = credential
        self._service = service
        self._transport = transport
        self._identity: VerifiedInstagramIdentity | None = None

    @classmethod
    def for_channel(
        cls,
        channel_id: str,
        *,
        service: CredentialService | None = None,
        transport=None,
    ) -> InstagramClient:
        credential_service = service or CredentialService()
        credential = credential_service.get_instagram(channel_id)
        platform_transport = transport or GraphTransport(
            access_token=credential.access_token, ig_user_id=credential.account_id
        )
        return cls(channel_id, credential, credential_service, platform_transport)

    @property
    def account_id(self) -> str:
        return self.credential.account_id

    def verify_identity(self) -> VerifiedInstagramIdentity:
        if self._identity is not None:
            return self._identity
        raw = self._transport.account(self.credential.account_id)
        # `user_id` is the Instagram professional account id. `id` is app-scoped
        # and never equals it, so comparing `id` rejects every valid token.
        verified_id = str(raw.get("user_id") or raw.get("id", ""))
        if not verified_id:
            raise InstagramCredentialError("instagram identity was unavailable")
        if verified_id != self.credential.account_id:
            raise InstagramIdentityMismatch(
                "instagram token authenticates a different account"
            )
        identity = VerifiedInstagramIdentity(
            account_id=verified_id, username=str(raw.get("username", ""))
        )
        self._service.mark_verified(
            self.channel_id,
            "instagram",
            account_id=identity.account_id,
            account_handle=identity.username,
            scopes=list(self.credential.scopes),
        )
        self._identity = identity
        return identity

    def create_container(
        self, *, video_url: str, caption: str, is_ai_generated: bool = False
    ) -> str:
        """Step one. Persist the returned id before publishing."""
        raw = self._transport.create_container(
            self.credential.account_id,
            video_url=video_url,
            caption=caption,
            is_ai_generated=is_ai_generated,
        )
        container_id = str(raw.get("id", ""))
        if not container_id:
            raise PublishDefinitelyRejected("instagram returned no container id")
        return container_id

    def container_status(self, container_id: str) -> str:
        return str(self._transport.container_status(container_id)["status_code"])

    def await_container(self, container_id: str, *, sleep=time.sleep) -> None:
        """Step two. Block until Meta finishes processing, or fail definitively.

        An ERROR or EXPIRED container will never publish, so it is a definite
        rejection rather than an unknown outcome -- no post exists and no retry
        of this container can create one.
        """
        for _ in range(self.POLL_LIMIT):
            status = self.container_status(container_id)
            if status == ContainerStatus.FINISHED.value:
                return
            if status == ContainerStatus.PUBLISHED.value:
                return
            if status in (ContainerStatus.ERROR.value, ContainerStatus.EXPIRED.value):
                raise PublishDefinitelyRejected(f"instagram container is {status}")
            sleep(self.POLL_INTERVAL_S)
        raise PublishDefinitelyRejected("instagram container did not finish processing")

    def publish(self, container_id: str) -> PublishedReel:
        """Step three. `PublishOutcomeUnknown` propagates by design."""
        raw = self._transport.publish(
            self.credential.account_id, creation_id=container_id
        )
        media_id = str(raw.get("id", ""))
        if not media_id:
            raise PublishDefinitelyRejected("instagram returned no media id")
        return PublishedReel(platform_video_id=media_id, url=self._permalink(media_id))

    def _permalink(self, media_id: str) -> str:
        """The canonical URL, read from the API rather than assembled.

        A permalink carries a shortcode: media 18136101949718148 lives at
        /reel/DcXM5_6km4x/, so a URL built from the id does not resolve.

        Best-effort by design. The Reel is already public by the time this
        runs, so a failed lookup must not turn a successful publish into a
        failure -- fall back to the built URL, which is wrong but harmless,
        and let reconciliation correct it from the media listing.
        """
        try:
            permalink = str(self._transport.media(media_id).get("permalink", ""))
        except Exception:  # noqa: BLE001 - never fail an already-live publish
            permalink = ""
        return permalink or f"https://www.instagram.com/reel/{media_id}/"

    def media_insights(self, media_id: str, *, metrics: list[str]) -> dict:
        """Read-only. No spend, no public side effect."""
        return self._transport.media_insights(media_id, metrics=metrics)

    def find_recent_media(self, limit: int = 25) -> list[dict]:
        """Recovery aid: the media listing is how a lost publish is resolved."""
        return list(
            self._transport.recent_media(self.credential.account_id, limit=limit).get(
                "data", []
            )
        )

    def list_comments(self, media_id: str) -> list[dict]:
        return list(self._transport.list_comments(media_id).get("data", []))

    def comment_replies(self, comment_id: str) -> list[dict]:
        return list(self._transport.comment_replies(comment_id).get("data", []))

    def reply_to_comment(self, comment_id: str, *, message: str) -> str:
        """Returns the platform reply id. PublishOutcomeUnknown propagates."""
        raw = self._transport.reply_to_comment(comment_id, message=message)
        reply_id = str(raw.get("id", ""))
        if not reply_id:
            raise PublishDefinitelyRejected("instagram returned no reply id")
        return reply_id
