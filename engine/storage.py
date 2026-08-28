"""Object storage abstraction over MinIO (S3-compatible).

Workers upload assets here and store the URI in the assets table.
The presigned_url() function produces temporary public URLs for:
  - st.audio() / st.video() in the Streamlit dashboard
  - Instagram Graph API video pull (requires a public URL)

Env vars:
  STORAGE_ENDPOINT_URL  — MinIO internal endpoint, e.g. http://minio:9000
  STORAGE_PUBLIC_URL    — public endpoint for presigned URLs (defaults to endpoint)
  STORAGE_ACCESS_KEY
  STORAGE_SECRET_KEY
  STORAGE_BUCKET        — default "engine"
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse


def _client(*, public: bool = False):
    import boto3
    from botocore.config import Config

    endpoint = os.environ["STORAGE_ENDPOINT_URL"]
    if public:
        endpoint = os.environ.get("STORAGE_PUBLIC_URL", endpoint)
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["STORAGE_ACCESS_KEY"],
        aws_secret_access_key=os.environ["STORAGE_SECRET_KEY"],
        region_name="us-east-1",  # MinIO ignores this but boto3 requires it
        config=Config(signature_version="s3v4"),
    )


def _bucket() -> str:
    return os.environ.get("STORAGE_BUCKET", "engine")


def _parse_uri(uri: str) -> tuple[str, str]:
    """Parse "s3://bucket/key" -> (bucket, key)."""
    p = urlparse(uri)
    return p.netloc, p.path.lstrip("/")


def upload(local_path: Path, key: str) -> str:
    """Upload a file and return its URI: "s3://bucket/key"."""
    bucket = _bucket()
    _client().upload_file(str(local_path), bucket, key)
    return f"s3://{bucket}/{key}"


def delete(uri: str) -> None:
    """Delete one object by its server-generated storage URI."""
    bucket, key = _parse_uri(uri)
    _client().delete_object(Bucket=bucket, Key=key)


def delete_key(key: str) -> None:
    """Delete one object by a server-generated key."""
    _client().delete_object(Bucket=_bucket(), Key=key)


def download(uri: str, dest: Path) -> None:
    """Download a URI to a local path."""
    bucket, key = _parse_uri(uri)
    _client().download_file(bucket, key, str(dest))


def presigned_url(uri: str, expires_s: int = 3600) -> str:
    """Return a time-limited public URL for the given asset URI."""
    bucket, key = _parse_uri(uri)
    return _client(public=True).generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=expires_s,
    )


class FakeStorage:
    """In-memory storage for tests. Injected via module-level patch."""

    def __init__(self) -> None:
        self._store: dict[str, bytes] = {}

    def upload(self, local_path: Path, key: str) -> str:
        self._store[key] = local_path.read_bytes()
        return f"s3://fake/{key}"

    def download(self, uri: str, dest: Path) -> None:
        _, key = _parse_uri(uri)
        dest.write_bytes(self._store[key])

    def delete(self, uri: str) -> None:
        _, key = _parse_uri(uri)
        self._store.pop(key, None)

    def delete_key(self, key: str) -> None:
        self._store.pop(key, None)

    def presigned_url(self, uri: str, expires_s: int = 3600) -> str:
        return f"https://fake.example.com/{uri}"
