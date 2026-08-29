from __future__ import annotations

import struct

import pytest

from engine.briefs.reference_media import (
    UnsupportedReferenceMedia,
    detect_reference_media,
)
from tests.reference_fixtures import mp4_bytes, pdf_bytes


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def test_structurally_credible_mp4_is_accepted():
    assert detect_reference_media(mp4_bytes()) == "video/mp4"


def test_mp4_extended_box_size_is_parsed_without_trusting_32_bit_size():
    content = mp4_bytes()
    mdat_start = content.rfind(b"mdat") - 4
    extended_mdat = struct.pack(">I4sQ", 1, b"mdat", 20) + content[mdat_start + 8 :]

    assert detect_reference_media(content[:mdat_start] + extended_mdat) == "video/mp4"


@pytest.mark.parametrize(
    "content",
    [
        _box(b"ftyp", b"isom\x00\x00\x00\x00isom"),
        _box(b"ftyp", b"isom\x00\x00\x00\x00isom") + _box(b"moov", b"") + _box(b"mdat", b"data"),
        b"\x00\x00\x00\x00ftypisom",
        b"\x00\x00\x00\x01ftyp\x00\x00\x00\x00\x00\x00\x00\x0cisom",
        mp4_bytes()[:-2],
    ],
)
def test_signature_correct_but_malformed_mp4_is_rejected(content):
    with pytest.raises(UnsupportedReferenceMedia):
        detect_reference_media(content)


def test_structurally_credible_pdf_is_accepted():
    assert detect_reference_media(pdf_bytes()) == "application/pdf"


@pytest.mark.parametrize(
    "content",
    [
        b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n",
        pdf_bytes().replace(b"startxref\n110", b"startxref\n0"),
        pdf_bytes(catalog_extra=b"/OpenAction << /S /JavaScript /JS (x) >> "),
        pdf_bytes(catalog_extra=b"/Launch << /F (payload.exe) >> "),
        pdf_bytes(catalog_extra=b"/Names << /EmbeddedFiles 3 0 R >> "),
        pdf_bytes(catalog_extra=b"/Encrypt 3 0 R "),
        pdf_bytes() + b"PK\x03\x04archive",
        pdf_bytes() + b"MZpayload",
        b"<!DOCTYPE html>" + pdf_bytes(),
    ],
)
def test_signature_correct_but_unsafe_or_malformed_pdf_is_rejected(content):
    with pytest.raises(UnsupportedReferenceMedia):
        detect_reference_media(content)
