"""Validation for stored-only production reference URLs."""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit


class UnsafeReferenceURL(ValueError):
    pass


_HOST_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_LEGACY_IPV4 = re.compile(r"^(?:0[xX][0-9A-Fa-f]+|[0-9]+)(?:\.(?:0[xX][0-9A-Fa-f]+|[0-9]+)){0,3}$")


def validate_reference_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        raise UnsafeReferenceURL from None
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(unicodedata.category(character) in {"Cc", "Cf"} for character in value)
    ):
        raise UnsafeReferenceURL
    try:
        host = hostname.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise UnsafeReferenceURL from None
    if not host or len(host) > 253 or host == "localhost" or host.endswith(".localhost"):
        raise UnsafeReferenceURL
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if _LEGACY_IPV4.fullmatch(host) or any(
            not _HOST_LABEL.fullmatch(label) for label in labels
        ):
            raise UnsafeReferenceURL from None
    else:
        if (
            not address.is_global
            or address.is_multicast
            or address.is_unspecified
            or address.is_reserved
        ):
            raise UnsafeReferenceURL


__all__ = ["UnsafeReferenceURL", "validate_reference_url"]
