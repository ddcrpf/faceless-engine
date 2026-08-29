from __future__ import annotations

import pytest
from sqlalchemy import func, select

from engine import schema
from tests.brief_reference_helpers import (
    reference_body as _reference_body,
)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:password@example.com/private",
        "https://localhost/internal",
        "https://[::1]/internal",
        "https://[fc00::1]/internal",
        "https://[fe80::1]/internal",
        "https://[2001:db8::1]/reserved",
        "https://10.0.0.1/internal",
        "https://172.16.0.1/internal",
        "https://192.168.1.1/internal",
        "https://0.0.0.0/internal",
        "https://224.0.0.1/multicast",
        "https://2130706433/internal",
        "https://127.1/internal",
        "https://[::ffff:127.0.0.1]/internal",
        "https://bad_host.example/source",
        "https://example.com:invalid/source",
        "https:///missing-host",
    ],
)
def test_unsafe_reference_urls_are_rejected(client_and_draft, url):
    client, draft_id, _ = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": f"unsafe-{abs(hash(url))}"},
        json=_reference_body(source_kind="url", source_value=url),
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "This reference URL is not allowed."}


def test_url_is_stored_without_network_fetch(client_and_draft, monkeypatch):
    client, draft_id, _ = client_and_draft

    def deny_network(*args, **kwargs):
        raise AssertionError("reference URLs must never be fetched")

    monkeypatch.setattr("requests.get", deny_network)
    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "safe-url"},
        json=_reference_body(
            source_kind="url",
            source_value="https://archive.example/public-domain?id=7",
            intended_use="public_domain",
            rights_status="public_domain",
        ),
    )

    assert response.status_code == 201
    assert response.json()["reference"]["source"] == {
        "kind": "url",
        "value": "https://archive.example/public-domain?id=7",
    }
    assert response.json()["reference"]["may_publish"] is True


def test_inspiration_only_reference_cannot_be_marked_publishable(client_and_draft):
    client, draft_id, _ = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "reference-1"},
        json=_reference_body(may_publish=True),
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Publication use must match the selected rights intent."}


@pytest.mark.parametrize(
    ("intended_use", "rights_status", "may_publish"),
    [
        ("inspiration_only", "creator_declared", False),
        ("creator_owned", "creator_declared", True),
        ("licensed", "licensed", True),
        ("public_domain", "public_domain", True),
        ("rights_review_required", None, False),
    ],
)
def test_exact_rights_intents_derive_publishability(
    client_and_draft, intended_use, rights_status, may_publish
):
    client, draft_id, _ = client_and_draft
    body = _reference_body(intended_use=intended_use, rights_status=rights_status)

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": f"rights-{intended_use}"},
        json=body,
    )

    assert response.status_code == 201
    reference = response.json()["reference"]
    assert reference["intended_use"] == intended_use
    assert reference["may_publish"] is may_publish
    assert "storage_uri" not in reference


def test_reference_replay_and_stale_revision_do_not_duplicate_metadata(client_and_draft):
    client, draft_id, _ = client_and_draft
    headers = {"Idempotency-Key": "same-reference"}
    body = _reference_body()

    first = client.post(f"/api/drafts/{draft_id}/references", headers=headers, json=body)
    replay = client.post(f"/api/drafts/{draft_id}/references", headers=headers, json=body)
    stale = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "stale-reference"},
        json=_reference_body(display_name="Stale"),
    )

    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert stale.status_code == 409
    assert stale.json()["detail"]["message"] == "Draft changed elsewhere."
    assert stale.json()["detail"]["latest_revision"] == 2
    from engine.db import tx

    with tx() as conn:
        reference_count = conn.execute(
            select(func.count()).select_from(schema.production_draft_references)
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.operation_key == "same-reference")
        ).scalar_one()
        revision = conn.execute(
            select(schema.production_drafts.c.revision).where(
                schema.production_drafts.c.id == draft_id
            )
        ).scalar_one()

    assert reference_count == 1
    assert operation_count == 1
    assert revision == 2


def test_reference_operation_key_cannot_be_reused_with_different_content(client_and_draft):
    client, draft_id, _ = client_and_draft
    headers = {"Idempotency-Key": "reference-conflict"}
    first = client.post(
        f"/api/drafts/{draft_id}/references",
        headers=headers,
        json=_reference_body(),
    )
    conflict = client.post(
        f"/api/drafts/{draft_id}/references",
        headers=headers,
        json=_reference_body(source_value="Different content"),
    )

    assert first.status_code == 201
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "This operation key is already in use."}


def test_non_member_cannot_discover_or_mutate_reference(client_and_draft, monkeypatch):
    client, draft_id, _ = client_and_draft
    from api import auth
    from engine.authentication import CurrentUser

    monkeypatch.setattr(
        auth,
        "dev_current_user",
        lambda: CurrentUser(id="outsider", email="outsider@example.com", display_name=None),
    )
    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "outsider-reference"},
        json=_reference_body(),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Draft not found."}


def test_reference_routes_require_authentication(client_and_draft, monkeypatch):
    client, draft_id, _ = client_and_draft
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "unauthenticated-reference"},
        json=_reference_body(),
    )

    assert response.status_code == 401


def test_remove_is_revision_safe_replayable_and_does_not_expose_storage_key(client_and_draft):
    client, draft_id, _ = client_and_draft
    added = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "add-remove"},
        json=_reference_body(),
    ).json()
    reference_id = added["reference"]["id"]
    headers = {"Idempotency-Key": "remove-reference"}

    removed = client.request(
        "DELETE",
        f"/api/drafts/{draft_id}/references/{reference_id}",
        headers=headers,
        json={"expected_revision": 2},
    )
    replay = client.request(
        "DELETE",
        f"/api/drafts/{draft_id}/references/{reference_id}",
        headers=headers,
        json={"expected_revision": 2},
    )

    assert removed.status_code == 200
    assert replay.json() == removed.json()
    assert removed.json() == {"removed": True, "draft_revision": 3}


def test_missing_reference_removal_rolls_back_revision(client_and_draft):
    client, draft_id, _ = client_and_draft

    response = client.request(
        "DELETE",
        f"/api/drafts/{draft_id}/references/missing",
        headers={"Idempotency-Key": "remove-missing"},
        json={"expected_revision": 1},
    )

    assert response.status_code == 404
    from engine.db import tx

    with tx() as conn:
        revision = conn.execute(
            select(schema.production_drafts.c.revision).where(
                schema.production_drafts.c.id == draft_id
            )
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.operation_key == "remove-missing")
        ).scalar_one()

    assert revision == 1
    assert operation_count == 0
