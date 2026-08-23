"""Replicate's rate limit is a wait, not a verdict.

The first live visualize pass planned 13 shots, generated 4, and died on
`429 Too Many Requests`. Because the worker re-plans and regenerates every
shot on retry, each attempt re-bought those 4 images and tripped the limit
in the same place -- burning roughly 5.5c per image per attempt while making
no progress at all.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
import requests

from engine import spend
from engine.workers import visualizing


class _Resp:
    def __init__(self, status: int, payload=None, content: bytes = b""):
        self.status_code = status
        self._payload = payload or {}
        self.content = content

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                f"{self.status_code} Client Error", response=self
            )


def test_rate_limited_image_is_retried_after_waiting(monkeypatch):
    """A 429 must cost a pause, not the whole attempt."""
    monkeypatch.setenv("REPLICATE_API_KEY", "fake")
    monkeypatch.setenv(spend.ENV_VAR, "1")
    posts = []
    slept: list[float] = []

    def fake_post(url, **kw):
        posts.append(url)
        if len(posts) == 1:
            return _Resp(429)
        return _Resp(200, {"output": "https://img.example/x.jpg"})

    with patch.object(visualizing.requests, "post", fake_post), \
         patch.object(visualizing.requests, "get",
                      lambda *a, **k: _Resp(200, content=b"jpegbytes")), \
         patch.object(visualizing.time, "sleep", slept.append):
        out = visualizing._generate_image("a prompt", "", seed=1)

    assert out == b"jpegbytes"
    assert len(posts) == 2, "the rate-limited call was never retried"
    assert slept, "retried immediately, which just trips the limit again"


def test_persistent_rate_limit_still_gives_up(monkeypatch):
    """Backoff must stay bounded -- an outage is not something to wait out."""
    monkeypatch.setenv("REPLICATE_API_KEY", "fake")
    monkeypatch.setenv(spend.ENV_VAR, "1")
    posts = []

    def fake_post(url, **kw):
        posts.append(url)
        return _Resp(429)

    with patch.object(visualizing.requests, "post", fake_post), \
         patch.object(visualizing.time, "sleep", lambda _s: None):
        with pytest.raises(requests.HTTPError):
            visualizing._generate_image("a prompt", "", seed=1)

    assert len(posts) == visualizing.IMAGE_ATTEMPTS
