from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.app import app
from api.upload_boundary import DEFAULT_MAXIMUM_BODY_BYTES

_ALLOWED_ORIGIN = "http://localhost:5173"
_DISALLOWED_ORIGIN = "https://untrusted.example"


@pytest.mark.parametrize("boundary_status", [401, 422])
def test_allowed_frontend_origin_receives_cors_on_boundary_errors(monkeypatch, boundary_status):
    response = _boundary_response(monkeypatch, boundary_status, _ALLOWED_ORIGIN)

    assert response.status_code == boundary_status
    assert response.headers["access-control-allow-origin"] == _ALLOWED_ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"


@pytest.mark.parametrize("boundary_status", [401, 422])
def test_unallowed_origin_receives_no_cors_credentials(monkeypatch, boundary_status):
    response = _boundary_response(monkeypatch, boundary_status, _DISALLOWED_ORIGIN)

    assert response.status_code == boundary_status
    assert "access-control-allow-origin" not in response.headers


def _boundary_response(monkeypatch, status: int, origin: str):
    headers = {"Origin": origin}
    if status == 401:

        def reject_session(*, engine_session):
            raise HTTPException(401, "Not authenticated")

        monkeypatch.setattr("api.upload_boundary.auth.require_current_user", reject_session)
    else:
        monkeypatch.setattr(
            "api.upload_boundary.auth.require_current_user",
            lambda *, engine_session: object(),
        )
        headers["Content-Length"] = str(DEFAULT_MAXIMUM_BODY_BYTES + 1)
    with TestClient(app, raise_server_exceptions=True) as client:
        return client.post(
            "/api/drafts/not-disclosed/references/upload",
            headers=headers,
            content=b"bounded",
        )
