from __future__ import annotations

import base64

import pytest
from sqlalchemy import select

from engine import schema
from engine.credential_crypto import CredentialCipher
from engine.pipeline import LeaseLost, WorkClaim
from engine.platforms.youtube import UploadResult
from engine.platforms.youtube_resumable import (
    UploadOutcomeUnknown,
    UploadSessionInterrupted,
    UploadStillInProgress,
)
from engine.publication_attempts import begin_attempt
from engine.publication_sessions import store_session_uri
from engine.publications import ensure_operation
from engine.reconciliation import (
    DefinitelyAbsent,
    Found,
    Resumable,
    Unresolved,
    reconcile_instagram_publication,
    reconcile_publication,
)
from engine.states import State


def _key() -> str:
    return base64.urlsafe_b64encode(b"r" * 32).decode()


@pytest.fixture()
def cipher():
    return CredentialCipher.from_strings({"v1": _key()}, "v1")


@pytest.fixture()
def interrupted_operation(tmp_db, channel, fake_llm, cipher):
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch("ch1", n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="publishing", lease_token="lease-old", leased_by="ticker-old")
        )
        old_claim = WorkClaim(video_id, State.PUBLISHING, "lease-old", "ticker-old")
        operation = ensure_operation(conn, old_claim, "youtube")
        attempt = begin_attempt(conn, old_claim, operation.id, "new_upload")
        store_session_uri(
            conn,
            old_claim,
            operation.id,
            attempt.id,
            "https://upload.youtube.test/session/secret",
            cipher,
        )
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(lease_token="lease-new", leased_by="ticker-new")
        )
    claim = WorkClaim(video_id, State.PUBLISHING, "lease-new", "ticker-new")
    return operation, claim


class Client:
    def __init__(self, *, probe=None, marker=None):
        self.probe_result = probe
        self.marker_result = marker
        self.calls = []
        self.new_upload_calls = 0

    def probe_upload(self, session_uri, content_length):
        self.calls.append(("probe", content_length))
        if isinstance(self.probe_result, Exception):
            raise self.probe_result
        return self.probe_result

    def find_upload_by_marker(self, marker):
        self.calls.append(("marker", marker))
        if isinstance(self.marker_result, Exception):
            raise self.marker_result
        return self.marker_result

    def start_upload(self, *args, **kwargs):
        self.new_upload_calls += 1
        raise AssertionError("reconciliation must not initiate an upload")


def _reconcile(operation, claim, client, cipher):
    return reconcile_publication(
        operation.id,
        claim=claim,
        client=client,
        cipher=cipher,
        content_length=100,
    )


def test_completed_session_marks_existing_video_live(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation
    client = Client(
        probe=UploadResult("yt-existing", "https://youtube.test/yt-existing")
    )

    result = _reconcile(operation, claim, client, cipher)

    assert result == Found("yt-existing", "https://youtube.test/yt-existing")
    assert client.calls == [("probe", 100)]
    assert client.new_upload_calls == 0
    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.publications)).one()
    assert row.state == "live"
    assert row.platform_video_id == "yt-existing"


def test_active_session_returns_resumable_without_new_upload(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation
    client = Client(probe=UploadStillInProgress(confirmed_bytes=64))

    result = _reconcile(operation, claim, client, cipher)

    assert result == Resumable(confirmed_bytes=64)
    assert client.new_upload_calls == 0
    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.publications)).one()
    assert row.state == "uploading"
    assert row.upload_lease_token is None


def test_expired_session_falls_back_to_exact_marker(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation
    client = Client(
        probe=UploadSessionInterrupted("youtube.session_expired"),
        marker=UploadResult("yt-found", "https://youtube.test/yt-found"),
    )

    result = _reconcile(operation, claim, client, cipher)

    assert result == Found("yt-found", "https://youtube.test/yt-found")
    assert [call[0] for call in client.calls] == ["probe", "marker"]
    assert client.new_upload_calls == 0


@pytest.mark.parametrize(
    "probe",
    [
        UploadSessionInterrupted("youtube.session_expired"),
        UploadOutcomeUnknown("youtube.probe_rejected"),
    ],
)
def test_missing_marker_after_uncertain_probe_requires_human_resolution(
    tmp_db, interrupted_operation, cipher, probe
):
    operation, claim = interrupted_operation
    client = Client(probe=probe, marker=None)

    result = _reconcile(operation, claim, client, cipher)

    assert result == Unresolved("youtube.marker_not_found")
    assert client.new_upload_calls == 0
    with tmp_db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        attempts = conn.execute(
            select(schema.publication_attempts).order_by(
                schema.publication_attempts.c.attempt_number
            )
        ).all()
    assert publication.state == "reconciliation_required"
    assert attempts[-1].state == "ambiguous"


def test_multiple_marker_matches_remain_unresolved(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation
    client = Client(
        probe=UploadSessionInterrupted("youtube.session_expired"),
        marker=UploadOutcomeUnknown("youtube.multiple_marker_matches"),
    )

    result = _reconcile(operation, claim, client, cipher)

    assert result == Unresolved("youtube.multiple_marker_matches")
    assert client.new_upload_calls == 0


def test_missing_session_uses_marker_without_probing(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation
    with tmp_db.tx() as conn:
        conn.execute(
            schema.publication_attempts.update().values(
                session_ciphertext=None,
                session_nonce=None,
                session_key_version=None,
            )
        )
    client = Client(
        marker=UploadResult("yt-found", "https://youtube.test/yt-found")
    )

    result = _reconcile(operation, claim, client, cipher)

    assert result == Found("yt-found", "https://youtube.test/yt-found")
    assert [call[0] for call in client.calls] == ["marker"]
    assert client.new_upload_calls == 0


def test_unresolved_operation_is_idempotent_without_more_provider_calls(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation
    first_client = Client(
        probe=UploadSessionInterrupted("youtube.session_expired"), marker=None
    )
    assert _reconcile(operation, claim, first_client, cipher) == Unresolved(
        "youtube.marker_not_found"
    )
    second_client = Client()

    result = _reconcile(operation, claim, second_client, cipher)

    assert result == Unresolved("youtube.marker_not_found")
    assert second_client.calls == []
    assert second_client.new_upload_calls == 0


def test_lease_loss_during_probe_cannot_finalize_provider_result(
    tmp_db, interrupted_operation, cipher
):
    operation, claim = interrupted_operation

    class LeaseLosingClient(Client):
        def probe_upload(self, session_uri, content_length):
            with tmp_db.tx() as conn:
                conn.execute(
                    schema.videos.update()
                    .where(schema.videos.c.id == claim.video_id)
                    .values(lease_token="replacement")
                )
            return UploadResult("yt-existing", "https://youtube.test/yt-existing")

    with pytest.raises(LeaseLost):
        _reconcile(operation, claim, LeaseLosingClient(), cipher)

    with tmp_db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
    assert publication.state == "reconciling"
    assert publication.platform_video_id is None


# --------------------------------------------------------------------------
# Instagram
# --------------------------------------------------------------------------
#
# Instagram has no operation marker, so the container is the only evidence.
# What the container says decides whether an outcome is a definite failure the
# pipeline may retry, or a genuine ambiguity a person must resolve. Collapsing
# those two would either manufacture operator work or risk a duplicate post.


@pytest.fixture()
def instagram_operation(tmp_db, channel, fake_llm):
    """An Instagram publication left mid-flight, with a recorded container."""
    from engine.publication_containers import record_container
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch("ch1", n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="publishing", lease_token="lease-1", leased_by="ticker-1")
        )
        claim = WorkClaim(video_id, State.PUBLISHING, "lease-1", "ticker-1")
        operation = ensure_operation(conn, claim, "instagram")
        attempt = begin_attempt(conn, claim, operation.id, "new_upload")
        record_container(conn, claim, operation.id, attempt.id, "container-1")
    return operation, claim


class InstagramClient:
    def __init__(self, *, status, media=None):
        self.status = status
        self.media = media if media is not None else []
        self.publish_calls = 0

    def container_status(self, container_id):
        return self.status

    def find_recent_media(self, limit=25):
        return self.media

    def publish(self, container_id):
        self.publish_calls += 1
        raise AssertionError("reconciliation must not publish")


def _publication(tmp_db):
    with tmp_db.tx() as conn:
        return conn.execute(select(schema.publications)).one()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("ERROR", "instagram.container_error"),
        ("EXPIRED", "instagram.container_expired"),
    ],
)
def test_dead_container_is_a_definite_failure_not_an_operator_question(
    tmp_db, instagram_operation, status, code
):
    operation, claim = instagram_operation
    client = InstagramClient(status=status)

    result = reconcile_instagram_publication(operation.id, claim=claim, client=client)

    assert result == DefinitelyAbsent(code)
    publication = _publication(tmp_db)
    # `failed`, not `reconciliation_required`: no Reel exists, so there is
    # nothing for a person to decide and the normal retry path owns it.
    assert publication.state == "failed"
    assert publication.ambiguity_code is None
    assert client.publish_calls == 0


def test_missing_container_is_a_definite_failure(tmp_db, channel, fake_llm):
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch("ch1", n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="publishing", lease_token="lease-1", leased_by="ticker-1")
        )
        claim = WorkClaim(video_id, State.PUBLISHING, "lease-1", "ticker-1")
        operation = ensure_operation(conn, claim, "instagram")
        begin_attempt(conn, claim, operation.id, "new_upload")

    result = reconcile_instagram_publication(
        operation.id, claim=claim, client=InstagramClient(status="IN_PROGRESS")
    )

    assert result == DefinitelyAbsent("instagram.no_container")
    assert _publication(tmp_db).state == "failed"


def test_definite_failure_allows_a_fresh_upload_attempt(tmp_db, instagram_operation):
    operation, claim = instagram_operation
    reconcile_instagram_publication(
        operation.id, claim=claim, client=InstagramClient(status="ERROR")
    )

    with tmp_db.tx() as conn:
        attempt = begin_attempt(conn, claim, operation.id, "new_upload")

    assert attempt.number == 3
    assert _publication(tmp_db).state == "uploading"


def test_container_still_encoding_escalates_to_the_operator_queue(
    tmp_db, instagram_operation
):
    operation, claim = instagram_operation

    result = reconcile_instagram_publication(
        operation.id, claim=claim, client=InstagramClient(status="IN_PROGRESS")
    )

    assert result == Unresolved("instagram.container_in_progress")
    publication = _publication(tmp_db)
    assert publication.state == "reconciliation_required"
    assert publication.ambiguity_code == "instagram.container_in_progress"


def test_published_container_never_claims_an_unattributable_reel(
    tmp_db, instagram_operation
):
    operation, claim = instagram_operation
    # A Reel the creator posted from another system. Nothing ties it to this
    # operation, so "most recent" is not evidence.
    client = InstagramClient(
        status="PUBLISHED",
        media=[{"id": "unrelated-reel", "permalink": "https://instagram.test/other"}],
    )

    result = reconcile_instagram_publication(operation.id, claim=claim, client=client)

    assert result == Unresolved("instagram.published_media_ambiguous")
    publication = _publication(tmp_db)
    assert publication.state == "reconciliation_required"
    assert publication.platform_video_id is None
    assert publication.url is None


def test_published_container_with_no_media_escalates_as_missing(
    tmp_db, instagram_operation
):
    operation, claim = instagram_operation

    result = reconcile_instagram_publication(
        operation.id, claim=claim, client=InstagramClient(status="PUBLISHED", media=[])
    )

    assert result == Unresolved("instagram.published_media_missing")
    assert _publication(tmp_db).ambiguity_code == "instagram.published_media_missing"


def test_finished_container_is_resumable_without_escalation(
    tmp_db, instagram_operation
):
    operation, claim = instagram_operation

    result = reconcile_instagram_publication(
        operation.id, claim=claim, client=InstagramClient(status="FINISHED")
    )

    assert result == Resumable(0)
    # The container is processed and unconsumed, so publishing it is the next
    # step. Nothing is escalated and nothing is failed.
    publication = _publication(tmp_db)
    assert publication.state == "uploading"
    assert publication.ambiguity_code is None
