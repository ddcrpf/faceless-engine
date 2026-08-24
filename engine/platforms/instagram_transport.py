"""Transport seam for Instagram Reels publishing.

Reels publishing is a three-step dance rather than an upload: create a media
container from a publicly-fetchable URL, poll it until Meta finishes processing,
then publish the container by ID. The container is the durable handle -- it
lives on Meta's side, which makes it a stronger recovery anchor than YouTube's
resumable session, which lives in our own encrypted blob.

The exception vocabulary is the important part. Reconciliation cannot do its job
unless a failed publish says which of three things happened:

  PublishDefinitelyRejected -- no post exists, and retrying the same container
      will not create one. Safe to fail the video.
  PublishOutcomeUnknown     -- a post may exist. Never retry blindly; the
      container status and the media listing are the evidence.
  InstagramAuthorizationFailed -- the credential is the problem, not the video.

`FakeInstagramTransport` exists so the adapter, the publisher registry, and the
reconciliation strategy are all testable offline, per `make test`'s no-network
rule. Its most important capability is `lose_publish_response`: the post went
out and the caller never learned it did.
"""

from __future__ import annotations

import datetime as dt
import itertools
from enum import Enum
from typing import Protocol, runtime_checkable

from engine import spend

GRAPH_API_VERSION = "v23.0"
#: Instagram Login publishes through graph.instagram.com. graph.facebook.com is
#: the Facebook Login path, which requires a linked Page -- the requirement this
#: integration deliberately avoids. Pointing at the wrong host fails in a way
#: that looks like a rejected token.
GRAPH_API_ROOT = f"https://graph.instagram.com/{GRAPH_API_VERSION}"


class ContainerStatus(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    FINISHED = "FINISHED"
    ERROR = "ERROR"
    EXPIRED = "EXPIRED"
    PUBLISHED = "PUBLISHED"


class InstagramTransportError(RuntimeError):
    pass


class InstagramAuthorizationFailed(InstagramTransportError):
    """The token or account is unusable. Not a fault of the video."""


class PublishDefinitelyRejected(InstagramTransportError):
    """No public post exists and this container cannot produce one."""


class PublishOutcomeUnknown(InstagramTransportError):
    """A public post may exist. Interrogate before retrying, never assume."""


@runtime_checkable
class InstagramTransport(Protocol):
    """Raw Graph API surface. Returns provider dicts; the adapter types them."""

    def account(self, ig_user_id: str) -> dict: ...

    def create_container(
        self,
        ig_user_id: str,
        *,
        video_url: str,
        caption: str,
        is_ai_generated: bool = False,
    ) -> dict: ...

    def container_status(self, container_id: str) -> dict: ...

    def publish(self, ig_user_id: str, *, creation_id: str) -> dict: ...

    def media(self, media_id: str) -> dict: ...

    def recent_media(self, ig_user_id: str, *, limit: int = 25) -> dict: ...

    def media_insights(self, media_id: str, *, metrics: list[str]) -> dict: ...

    def list_comments(self, media_id: str) -> dict: ...

    def comment_replies(self, comment_id: str) -> dict: ...

    def reply_to_comment(self, comment_id: str, *, message: str) -> dict: ...


class FakeInstagramTransport:
    """Deterministic in-memory Graph API. Test double for every offline test.

    `processing_polls` is how many status checks report IN_PROGRESS before the
    container finishes, so polling can be exercised without a real wait.
    """

    def __init__(
        self,
        *,
        ig_user_id: str = "17841400000000000",
        username: str = "testaccount",
        processing_polls: int = 0,
        lose_publish_response: bool = False,
        reports_account_id: str | None = None,
        app_scoped_id: str = "28100000000000000",
        insights: dict[str, int] | None = None,
        comments: dict[str, list[dict]] | None = None,
        lose_reply_response: bool = False,
    ):
        self.ig_user_id = ig_user_id
        self.username = username
        # Instagram Login returns TWO identifiers: `id` is app-scoped and differs
        # per app, while `user_id` is the Instagram professional account id that
        # the dashboard shows and every endpoint path uses. Modelling them as the
        # same value is what let a real identity bug pass the test suite.
        self.app_scoped_id = app_scoped_id
        # The id the API reports back. Defaults to the granted account; set it
        # differently to model stored metadata drifting from reality, which is
        # a mismatch rather than an authorization failure.
        self.reports_account_id = reports_account_id or ig_user_id
        self.lose_publish_response = lose_publish_response
        self._processing_polls = processing_polls
        # Metric name -> value. Absent names are omitted from the response,
        # which is what Instagram does when it has no data for a series.
        self.insights = dict(insights or {})
        # media id -> list of comment dicts in the documented shape.
        self.comments = {k: list(v) for k, v in (comments or {}).items()}
        self.lose_reply_response = lose_reply_response
        self._replies: dict[str, list[dict]] = {}
        self._containers: dict[str, dict] = {}
        self._media: list[dict] = []
        self._ids = itertools.count(1)
        self.calls: list[tuple[str, str]] = []

    # -- test controls ----------------------------------------------------

    def fail_container(self, container_id: str) -> None:
        """Mark a container as having failed Meta-side processing."""
        self._containers[container_id]["status"] = ContainerStatus.ERROR

    @property
    def published_count(self) -> int:
        return len(self._media)

    # -- transport surface ------------------------------------------------

    def account(self, ig_user_id: str) -> dict:
        self.calls.append(("account", ig_user_id))
        if ig_user_id != self.ig_user_id:
            raise InstagramAuthorizationFailed("token does not grant this account")
        return {
            "id": self.app_scoped_id,
            "user_id": self.reports_account_id,
            "username": self.username,
        }

    def create_container(
        self,
        ig_user_id: str,
        *,
        video_url: str,
        caption: str,
        is_ai_generated: bool = False,
    ) -> dict:
        self.calls.append(("create_container", ig_user_id))
        if ig_user_id != self.ig_user_id:
            raise InstagramAuthorizationFailed("token does not grant this account")
        container_id = f"container-{next(self._ids)}"
        self._containers[container_id] = {
            "status": ContainerStatus.IN_PROGRESS,
            "polls_remaining": self._processing_polls,
            "video_url": video_url,
            "caption": caption,
            "is_ai_generated": is_ai_generated,
        }
        return {"id": container_id}

    def container(self, container_id: str) -> dict:
        """Test accessor for what was actually submitted."""
        return self._containers[container_id]

    def container_status(self, container_id: str) -> dict:
        self.calls.append(("container_status", container_id))
        container = self._containers.get(container_id)
        if container is None:
            raise PublishDefinitelyRejected("no such container")
        if container["status"] is ContainerStatus.IN_PROGRESS:
            if container["polls_remaining"] > 0:
                container["polls_remaining"] -= 1
            else:
                container["status"] = ContainerStatus.FINISHED
        return {"id": container_id, "status_code": container["status"].value}

    def publish(self, ig_user_id: str, *, creation_id: str) -> dict:
        self.calls.append(("publish", creation_id))
        if ig_user_id != self.ig_user_id:
            raise InstagramAuthorizationFailed("token does not grant this account")
        container = self._containers.get(creation_id)
        if container is None:
            raise PublishDefinitelyRejected("no such container")
        status = container["status"]
        if status is ContainerStatus.PUBLISHED:
            # Meta consumes the container on publish. This is the property that
            # makes a blind retry safe to refuse rather than duplicate.
            raise PublishDefinitelyRejected("container was already published")
        if status is not ContainerStatus.FINISHED:
            raise PublishDefinitelyRejected(f"container is {status.value}")

        media_id = f"media-{next(self._ids)}"
        # A permalink carries a shortcode, not the media id: the live Reel
        # 18136101949718148 published at /reel/DcXM5_6km4x/. Deriving one from
        # the other here would encode the assumption that produced a stored
        # link that does not resolve.
        shortcode = f"Sc{next(self._ids)}xYz"
        self._media.insert(0, {
            "id": media_id,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            "permalink": f"https://www.instagram.com/reel/{shortcode}/",
        })
        container["status"] = ContainerStatus.PUBLISHED

        if self.lose_publish_response:
            # The post exists; the caller will never see this id.
            raise PublishOutcomeUnknown("publish response was lost")
        return {"id": media_id}

    def media(self, media_id: str) -> dict:
        self.calls.append(("media", media_id))
        for item in self._media:
            if item["id"] == media_id:
                return {"id": media_id, "permalink": item["permalink"]}
        raise PublishDefinitelyRejected("no such media")

    def recent_media(self, ig_user_id: str, *, limit: int = 25) -> dict:
        self.calls.append(("recent_media", ig_user_id))
        if ig_user_id != self.ig_user_id:
            raise InstagramAuthorizationFailed("token does not grant this account")
        return {"data": self._media[:limit]}

    def media_insights(self, media_id: str, *, metrics: list[str]) -> dict:
        self.calls.append(("media_insights", media_id))
        # Documented response shape, not the convenient two-field subset: each
        # series carries `period` and reports its number through BOTH
        # `values[0].value` and `total_value.value`. An absent metric name is
        # omitted from `data` entirely -- Meta returns an empty dataset rather
        # than a zero when it has no data for a series.
        return {
            "data": [
                {
                    "name": name,
                    "period": "lifetime",
                    "values": [{"value": self.insights[name]}],
                    "total_value": {"value": self.insights[name]},
                }
                for name in metrics
                if name in self.insights
            ]
        }

    def list_comments(self, media_id: str) -> dict:
        self.calls.append(("list_comments", media_id))
        return {"data": list(self.comments.get(media_id, []))}

    def comment_replies(self, comment_id: str) -> dict:
        self.calls.append(("comment_replies", comment_id))
        return {"data": list(self._replies.get(comment_id, []))}

    def reply_to_comment(self, comment_id: str, *, message: str) -> dict:
        self.calls.append(("reply_to_comment", comment_id))
        reply_id = f"reply-{next(self._ids)}"
        # Record BEFORE the lost-response branch: the whole point is that the
        # reply is live even when the caller never learns its id.
        self._replies.setdefault(comment_id, []).append({
            "id": reply_id,
            "text": message,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        })
        if self.lose_reply_response:
            raise PublishOutcomeUnknown("reply response was lost")
        return {"id": reply_id}


class GraphTransport:
    """Real Graph API calls.

    Constructing this is treated as intent to spend, exactly as
    `GoogleYouTubeTransport` does: a Reel is a public, irreversible side effect,
    so the guard belongs at construction rather than at the call site.
    """

    def __init__(self, *, access_token: str, ig_user_id: str, timeout_s: float = 60.0):
        spend.assert_live("instagram")
        self._token = access_token
        self.ig_user_id = ig_user_id
        self._timeout_s = timeout_s

    def _request(self, method: str, path: str, **params) -> dict:
        import requests

        params["access_token"] = self._token
        response = requests.request(
            method, f"{GRAPH_API_ROOT}/{path}", params=params, timeout=self._timeout_s
        )
        if response.status_code in (401, 403):
            raise InstagramAuthorizationFailed(
                f"graph api rejected the token ({response.status_code})"
            )
        if response.status_code >= 500 or response.status_code == 429:
            # Server-side or throttled: the outcome of a publish is unknowable.
            raise PublishOutcomeUnknown(f"graph api returned {response.status_code}")
        if not response.ok:
            raise PublishDefinitelyRejected(f"graph api returned {response.status_code}")
        return response.json()

    def account(self, ig_user_id: str) -> dict:
        # `me` rather than the id path: only `me` returns `user_id` alongside the
        # app-scoped `id`, and `user_id` is what identity verification compares.
        return self._request("GET", "me", fields="id,user_id,username")

    def create_container(
        self,
        ig_user_id: str,
        *,
        video_url: str,
        caption: str,
        is_ai_generated: bool = False,
    ) -> dict:
        params = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
        }
        if is_ai_generated:
            # Meta's self-disclosure of AI usage. Omitting it on generated video
            # would contradict the AI-disclosure decision honoured on YouTube.
            params["is_ai_generated"] = "true"
        return self._request("POST", f"{ig_user_id}/media", **params)

    def container_status(self, container_id: str) -> dict:
        return self._request("GET", container_id, fields="id,status_code")

    def publish(self, ig_user_id: str, *, creation_id: str) -> dict:
        return self._request("POST", f"{ig_user_id}/media_publish", creation_id=creation_id)

    def media(self, media_id: str) -> dict:
        return self._request("GET", media_id, fields="id,permalink")

    def recent_media(self, ig_user_id: str, *, limit: int = 25) -> dict:
        return self._request(
            "GET", f"{ig_user_id}/media", fields="id,timestamp,permalink", limit=limit
        )

    def media_insights(self, media_id: str, *, metrics: list[str]) -> dict:
        # Verified against the live API: a wrong metric name returns 400 with
        # the valid set in the message. `saved` is the saves metric; `saves`
        # does not exist.
        #
        # Requires BOTH `instagram_business_basic` AND
        # `instagram_business_manage_insights` on the token. A token missing
        # the latter fails this call even though every metric name is valid --
        # the failure looks like a bad request, not a permissions problem.
        return self._request("GET", f"{media_id}/insights", metric=",".join(metrics))

    def list_comments(self, media_id: str) -> dict:
        # Requires instagram_business_manage_comments in addition to
        # instagram_business_basic. A token without it fails here even though
        # the request itself is well-formed.
        return self._request("GET", f"{media_id}/comments",
                             fields="id,text,timestamp,username")

    def comment_replies(self, comment_id: str) -> dict:
        return self._request("GET", f"{comment_id}/replies",
                             fields="id,text,timestamp")

    def reply_to_comment(self, comment_id: str, *, message: str) -> dict:
        return self._request("POST", f"{comment_id}/replies", message=message)
