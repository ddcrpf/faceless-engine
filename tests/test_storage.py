from engine import storage


def test_s3_client_uses_signature_v4(monkeypatch):
    captured = {}

    def fake_client(service, **kwargs):
        captured.update(service=service, **kwargs)
        return object()

    monkeypatch.setenv("STORAGE_ENDPOINT_URL", "https://example.r2.cloudflarestorage.com")
    monkeypatch.setenv("STORAGE_ACCESS_KEY", "access")
    monkeypatch.setenv("STORAGE_SECRET_KEY", "secret")
    monkeypatch.setattr("boto3.client", fake_client)

    storage._client()

    assert captured["service"] == "s3"
    assert captured["config"].signature_version == "s3v4"


def test_delete_key_uses_configured_bucket_and_server_key(monkeypatch):
    calls = []

    class Client:
        def delete_object(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setenv("STORAGE_BUCKET", "reference-bucket")
    monkeypatch.setattr(storage, "_client", lambda: Client())

    storage.delete_key("drafts/draft-1/references/reference-1")

    assert calls == [
        {
            "Bucket": "reference-bucket",
            "Key": "drafts/draft-1/references/reference-1",
        }
    ]
