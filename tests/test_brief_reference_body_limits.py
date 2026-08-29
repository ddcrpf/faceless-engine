from __future__ import annotations

from tests.brief_reference_helpers import png_bytes, reference_body

MIB = 1024 * 1024


def test_multipart_content_length_is_bounded_before_storage(client_and_draft):
    client, draft_id, fake_storage = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references/upload",
        headers={
            "Idempotency-Key": "oversize-header",
            "Content-Length": str(26 * MIB),
        },
        data={
            "expected_revision": "1",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": ("reference.png", png_bytes(), "image/png")},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The uploaded file is too large."}
    assert fake_storage._store == {}


def test_negative_multipart_content_length_is_rejected(client_and_draft):
    client, draft_id, fake_storage = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references/upload",
        headers={"Idempotency-Key": "negative-size", "Content-Length": "-1"},
        data={
            "expected_revision": "1",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": ("reference.png", png_bytes(), "image/png")},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The upload size is invalid."}
    assert fake_storage._store == {}


def test_idempotency_key_and_bounded_inputs_are_required(client_and_draft):
    client, draft_id, _ = client_and_draft
    missing_key = client.post(f"/api/drafts/{draft_id}/references", json=reference_body())
    too_long = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "x" * 257},
        json=reference_body(),
    )
    huge_description = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "huge-description"},
        json=reference_body(source_value="x" * 10_001),
    )

    assert missing_key.status_code == 422
    assert too_long.status_code == 422
    assert huge_description.status_code == 422
