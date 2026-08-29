from __future__ import annotations

import pytest

from engine.briefs.reference_urls import UnsafeReferenceURL, validate_reference_url


@pytest.mark.parametrize(
    "url",
    [
        "https://0x7f000001/internal",
        "https://0x7f.0.0.1/internal",
        "https://0177.0.0.1/internal",
        "https://127.0x0.0.1/internal",
        "https://\uff2c\uff2f\uff23\uff21\uff2c\uff28\uff2f\uff33\uff34/internal",
        "https://example.com/\x7fhidden",
        "https://example.com/\x85hidden",
        "https://example.com/\u200dhidden",
        "https://example.com/\u202ehidden",
        "https://100.64.0.1/internal",
        "https://192.0.0.0/internal",
        "https://192.0.2.1/internal",
        "https://198.18.0.1/internal",
    ],
)
def test_ambiguous_and_non_public_urls_are_rejected_without_dns(url):
    with pytest.raises(UnsafeReferenceURL):
        validate_reference_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/reference?id=1",
        "https://b\u00fccher.example/reference",
    ],
)
def test_public_https_hostnames_are_accepted(url):
    validate_reference_url(url)
