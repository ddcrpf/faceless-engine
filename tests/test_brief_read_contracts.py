"""Two read contracts a draft could not answer before.

A reloaded brief must be able to show the references it actually holds, and the
review step must be able to state the internal experiment authorization instead
of borrowing the project's monthly budget and calling it a campaign figure.

Both are membership-scoped and safe: the reference listing returns the opaque
identifier a deletion needs and never a storage key, and the experiment
projection carries names, units, and a dated conversion basis that cannot be
mistaken for the monthly budget.
"""

from __future__ import annotations

import struct
import zlib

import pytest

pytest_plugins = ("tests.brief_api_fixtures",)


def _png_bytes() -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    return (
        signature
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\0\0\0\0"))
        + chunk(b"IEND", b"")
    )


def _become(monkeypatch, user_id):
    from api import auth
    from engine.authentication import CurrentUser

    monkeypatch.setattr(
        auth, "dev_current_user",
        lambda: CurrentUser(id=user_id, email=f"{user_id}@example.com", display_name=None),
    )


def _add_url_reference(api, draft, *, key="listed-url"):
    return api.post(
        f"/api/drafts/{draft}/references",
        headers={"Idempotency-Key": key},
        json={
            "expected_revision": 1,
            "source_kind": "url",
            "source_value": "https://example.org/archive",
            "intended_use": "inspiration_only",
            "rights_status": "creator_declared",
        },
    )


# ---------------------------------------------------------------------------
# A draft's persisted references
# ---------------------------------------------------------------------------


def test_a_reloaded_draft_can_read_the_references_it_holds(api, draft):
    added = _add_url_reference(api, draft)
    assert added.status_code == 201, added.text
    uploaded = api.post(
        f"/api/drafts/{draft}/references/upload",
        headers={"Idempotency-Key": "listed-upload"},
        data={
            "expected_revision": "2",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": ("source.png", _png_bytes(), "image/png")},
    )
    assert uploaded.status_code == 201, uploaded.text

    listed = api.get(f"/api/drafts/{draft}/references")

    assert listed.status_code == 200, listed.text
    references = listed.json()["references"]
    assert len(references) == 2
    kinds = {item["source"]["kind"] for item in references}
    assert kinds == {"url", "upload"}
    by_kind = {item["source"]["kind"]: item for item in references}
    assert by_kind["url"]["source"]["value"] == "https://example.org/archive"
    assert by_kind["url"]["may_publish"] is False
    assert by_kind["upload"]["may_publish"] is True
    # The identifier a deletion needs, and nothing that names storage.
    assert by_kind["upload"]["id"] == uploaded.json()["reference"]["id"]
    assert "value" not in by_kind["upload"]["source"]


def test_the_reference_listing_never_returns_a_storage_key(api, draft):
    api.post(
        f"/api/drafts/{draft}/references/upload",
        headers={"Idempotency-Key": "safe-upload"},
        data={"expected_revision": "1", "intended_use": "inspiration_only"},
        files={"file": ("source.png", _png_bytes(), "image/png")},
    )

    body = api.get(f"/api/drafts/{draft}/references").text

    for needle in ("storage_uri", "s3://", "draft-references/", "file://", "/tmp/"):
        assert needle not in body, needle


def test_a_listed_reference_identifier_is_the_one_deletion_accepts(api, draft):
    _add_url_reference(api, draft)
    reference_id = api.get(f"/api/drafts/{draft}/references").json()["references"][0]["id"]

    removed = api.request(
        "DELETE",
        f"/api/drafts/{draft}/references/{reference_id}",
        headers={"Idempotency-Key": "listed-remove"},
        json={"expected_revision": 2},
    )

    assert removed.status_code == 200, removed.text
    assert api.get(f"/api/drafts/{draft}/references").json()["references"] == []


def test_a_draft_with_no_references_lists_none_rather_than_failing(api, draft):
    listed = api.get(f"/api/drafts/{draft}/references")

    assert listed.status_code == 200
    assert listed.json() == {"references": []}


def test_a_non_member_cannot_list_a_drafts_references(api, draft, monkeypatch):
    _add_url_reference(api, draft)
    _become(monkeypatch, "outsider")

    assert api.get(f"/api/drafts/{draft}/references").status_code == 404


def test_listing_references_requires_authentication(api, draft, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    assert api.get(f"/api/drafts/{draft}/references").status_code == 401


# ---------------------------------------------------------------------------
# The internal experiment authorization
# ---------------------------------------------------------------------------


def _spend(channel_id: str, *, video_id: str | None, cents: float, from_draft: bool):
    """Record provider spend, either inside the internal experiment or outside it."""
    from engine import cost, db, schema

    with db.tx() as conn:
        if video_id is not None:
            conn.execute(
                schema.topics.insert().values(
                    id=f"topic-{video_id}", channel_id=channel_id, batch_id="b1",
                    title="त", angle="a", form_key="explainer",
                )
            )
            draft_id = None
            if from_draft:
                draft_id = f"draft-for-{video_id}"
                conn.execute(
                    schema.production_drafts.insert().values(
                        id=draft_id, project_id="project-1",
                        created_by_user_id="dev-user", revision=1, status="editable",
                    )
                )
            conn.execute(
                schema.videos.insert().values(
                    id=video_id, channel_id=channel_id, topic_id=f"topic-{video_id}",
                    state="scripting", form_key="explainer",
                    production_draft_id=draft_id,
                )
            )
        cost.record(
            conn, channel_id=channel_id, video_id=video_id,
            kind="script", provider="anthropic", cents=cents,
        )


def test_the_internal_experiment_projection_names_its_own_limits(api, draft):
    response = api.get(f"/api/drafts/{draft}/internal-experiment")

    assert response.status_code == 200, response.text
    body = response.json()["internal_experiment"]
    assert body["applies"] is True
    assert body["resets_monthly"] is False
    assert body["total_authorization_inr"] == 3_000
    assert body["single_video_pause_inr"] == 750
    assert body["experiment_spent_inr"] == 0
    assert body["experiment_remaining_inr"] == 3_000
    # The ledger the providers actually bill against, under one stated basis.
    assert body["total_authorization_usd_cents"] > 0
    assert body["single_video_pause_usd_cents"] > 0
    assert body["experiment_spent_usd_cents"] == 0
    assert body["experiment_remaining_usd_cents"] == body["total_authorization_usd_cents"]
    assert body["conversion_basis"]["as_of"] == "2026-08-29"
    assert body["conversion_basis"]["inr_per_usd"] > 0


def test_the_experiment_projection_cannot_be_read_as_the_monthly_budget(api, draft):
    experiment = api.get(f"/api/drafts/{draft}/internal-experiment").json()[
        "internal_experiment"
    ]
    monthly = api.post(f"/api/drafts/{draft}/preview").json()["budget"]

    # No shared field name, in either direction: a client cannot show one
    # figure where the other belongs by reading the wrong key.
    assert set(experiment) & set(monthly) == set()
    assert [key for key in experiment if "monthly" in key] == ["resets_monthly"]


def test_the_experiment_counts_only_internal_brief_production_spend(api, draft):
    _spend("ch1", video_id="video-brief", cents=100.0, from_draft=True)
    _spend("ch1", video_id="video-legacy", cents=500.0, from_draft=False)
    _spend("ch1", video_id=None, cents=90.0, from_draft=False)

    body = api.get(f"/api/drafts/{draft}/internal-experiment").json()["internal_experiment"]

    assert body["experiment_spent_usd_cents"] == 100
    assert (
        body["experiment_remaining_usd_cents"]
        == body["total_authorization_usd_cents"] - 100
    )


def test_the_experiment_remaining_never_reports_a_negative_authorization(api, draft):
    _spend("ch1", video_id="video-over", cents=1_000_000.0, from_draft=True)

    body = api.get(f"/api/drafts/{draft}/internal-experiment").json()["internal_experiment"]

    assert body["experiment_remaining_usd_cents"] == 0
    assert body["experiment_remaining_inr"] == 0


def test_a_non_member_cannot_read_the_internal_experiment(api, draft, monkeypatch):
    _become(monkeypatch, "outsider")

    assert api.get(f"/api/drafts/{draft}/internal-experiment").status_code == 404


def test_the_experiment_projection_requires_authentication(api, draft, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    assert api.get(f"/api/drafts/{draft}/internal-experiment").status_code == 401


@pytest.mark.parametrize(
    "needle",
    ("ciphertext", "nonce", "Traceback", "sqlalchemy", "ch1", "eleven_multilingual"),
)
def test_the_new_read_routes_carry_no_internals(api, draft, needle):
    _add_url_reference(api, draft)

    for path in (
        f"/api/drafts/{draft}/references",
        f"/api/drafts/{draft}/internal-experiment",
    ):
        assert needle not in api.get(path).text, path
