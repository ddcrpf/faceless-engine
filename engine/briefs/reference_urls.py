"""Validation for stored-only production reference URLs."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit


class UnsafeReferenceURL(ValueError):
    pass


_HOST_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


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
        or any(ord(character) < 32 for character in value)
    ):
        raise UnsafeReferenceURL
    host = hostname.rstrip(".")
    lowered = host.lower()
    if (
        not host
        or len(host) > 253
        or lowered == "localhost"
        or lowered.endswith(".localhost")
    ):
        raise UnsafeReferenceURL
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise UnsafeReferenceURL from None
        labels = ascii_host.split(".")
        if (
            all(label.isdecimal() for label in labels)
            or any(not _HOST_LABEL.fullmatch(label) for label in labels)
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
