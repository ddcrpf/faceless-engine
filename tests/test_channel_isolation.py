"""End-to-end evidence that channel identities and work never cross."""

import base64
import json

import pytest

from engine import pipeline, schema
from engine.authentication import CurrentUser
from engine.credential_crypto import CredentialCipher
from engine.credentials import CredentialService
from engine.platforms.youtube import UploadMetadata, YouTubeClient, YouTubeIdentityMismatch
from engine.states import State
from tests.conftest import own_channel


class Transport:
    def __init__(self, account_id: str):
        self.account_id = account_id
        self.uploads = 0

    def mine_identity(self):
        return {"id": self.account_id, "handle": f"@{self.account_id}"}

    def upload(self, path, metadata, on_progress=None):
        self.uploads += 1
        return {"id": f"video-{self.account_id}", "url": "https://example.invalid/video"}


def test_two_channels_keep_credentials_work_and_history_isolated(tmp_db, monkeypatch, tmp_path):
    key = base64.urlsafe_b64encode(b"i" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    cipher = CredentialCipher.from_strings({"v1": key}, "v1")
    service = CredentialService(cipher)
    with tmp_db.tx() as conn:
        channels = (("alpha", "history-animation"), ("beta", "science-discovery"))
        for channel_id, niche_key in channels:
            conn.execute(schema.channels.insert().values(
                id=channel_id, display_name=channel_id.title(), niche_key=niche_key,
                status="ready", active=True, platform_accounts={},
            ))
            conn.execute(schema.topics.insert().values(
                id=f"topic-{channel_id}", channel_id=channel_id, batch_id="batch",
                title=channel_id, angle="angle", form_key=f"form-{channel_id}",
            ))
            conn.execute(schema.videos.insert().values(
                id=f"video-{channel_id}", channel_id=channel_id,
                topic_id=f"topic-{channel_id}", state=State.SCRIPTING.value,
                form_key=f"form-{channel_id}",
            ))
            own_channel(conn, channel_id)
    service.put_youtube(
        channel_id="alpha", client_id="client-a", client_secret="secret-a",
        refresh_token="refresh-a", project_id="project-a", account_id="UC-A",
    )
    service.put_youtube(
        channel_id="beta", client_id="client-b", client_secret="secret-b",
        refresh_token="refresh-b", project_id="project-b", account_id="UC-B",
    )

    transport_a, transport_b = Transport("UC-A"), Transport("UC-B")
    client_a = YouTubeClient.for_channel("alpha", service=service, transport=transport_a)
    client_b = YouTubeClient.for_channel("beta", service=service, transport=transport_b)
    assert client_a.credential.refresh_token == "refresh-a"
    assert client_b.credential.refresh_token == "refresh-b"
    client_a.upload(tmp_path / "a.mp4", UploadMetadata("a", "a"))
    client_b.upload(tmp_path / "b.mp4", UploadMetadata("b", "b"))
    assert (transport_a.uploads, transport_b.uploads) == (1, 1)

    mismatched = Transport("UC-WRONG")
    with pytest.raises(YouTubeIdentityMismatch):
        YouTubeClient.for_channel("alpha", service=service, transport=mismatched).upload(
            tmp_path / "a.mp4", UploadMetadata("a", "a")
        )
    assert mismatched.uploads == 0

    service.revoke("alpha", "youtube")
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(
            schema.channels.c.id == "alpha"
        ).values(status="paused", active=False))
        claims = pipeline.claim(conn, limit=10, leased_by="isolation-test")
    assert [claim.video_id for claim in claims] == ["video-beta"]
    assert pipeline.recent_form_keys("alpha") == ["form-alpha"]
    assert pipeline.recent_form_keys("beta") == ["form-beta"]

    from api.routes.channels import get_channel

    operator = CurrentUser(id="dev-user", email="dev-user@localhost", display_name=None)
    alpha = get_channel(operator, "alpha")
    beta = get_channel(operator, "beta")
    serialized = json.dumps(alpha)
    assert alpha["credentials"]["youtube"]["account_id"] == "UC-A"
    assert beta["credentials"]["youtube"]["account_id"] == "UC-B"
    secrets = ("secret-a", "secret-b", "refresh-a", "refresh-b")
    assert all(secret not in serialized for secret in secrets)
