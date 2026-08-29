"""Narrow, fail-closed validation for classic-xref PDF uploads."""

from __future__ import annotations

import re

_HEADER = re.compile(rb"^%PDF-(?:1\.[0-7]|2\.0)(?:\r\n|\r|\n)")
_EOF = re.compile(rb"startxref\s+(\d+)\s+%%EOF[\x00\x09\x0a\x0c\x0d\x20]*$")
_OBJECT = re.compile(rb"(?m)^(\d+)\s+(\d+)\s+obj(?:\s|$)")
_NAME = re.compile(rb"/([^\s<>\[\](){}/%]+)")
_FORBIDDEN_NAMES = frozenset(
    {
        b"aa",
        b"embeddedfile",
        b"embeddedfiles",
        b"encrypt",
        b"filespec",
        b"javascript",
        b"js",
        b"launch",
        b"objstm",
        b"openaction",
        b"prev",
        b"richmedia",
        b"xfa",
        b"xref",
    }
)
_POLYGLOT_MARKERS = (b"PK\x03\x04", b"\x7fELF", b"#!", b"<html", b"<!doctype")


def valid_pdf(data: bytes) -> bool:
    if not _HEADER.match(data) or _has_unsafe_content(data):
        return False
    eof_match = _EOF.search(data)
    if eof_match is None:
        return False
    xref_offset = int(eof_match.group(1))
    if xref_offset >= len(data) or not data.startswith(b"xref", xref_offset):
        return False
    trailer_offset = data.find(b"trailer", xref_offset + 4)
    if trailer_offset < 0 or trailer_offset > eof_match.start():
        return False
    entries = _parse_xref(data[xref_offset + 4 : trailer_offset])
    if entries is None or not entries:
        return False
    trailer = data[trailer_offset + len(b"trailer") : eof_match.start()]
    root_match = re.search(rb"/Root\s+(\d+)\s+(\d+)\s+R\b", trailer)
    if root_match is None:
        return False
    objects = _object_offsets(data, xref_offset)
    if objects is None or set(objects) != set(entries):
        return False
    for identity, offset in entries.items():
        if objects.get(identity) != offset:
            return False
    root = (int(root_match.group(1)), int(root_match.group(2)))
    return root in objects and _valid_catalog(data, objects[root], xref_offset)


def _has_unsafe_content(data: bytes) -> bool:
    lowered = data.lower()
    if any(marker.lower() in lowered for marker in _POLYGLOT_MARKERS):
        return True
    if b"MZ" in data:
        return True
    for match in _NAME.finditer(data):
        if _decoded_name(match.group(1)).lower() in _FORBIDDEN_NAMES:
            return True
    return False


def _decoded_name(value: bytes) -> bytes:
    return re.sub(
        rb"#([0-9A-Fa-f]{2})",
        lambda match: bytes([int(match.group(1), 16)]),
        value,
    )


def _parse_xref(block: bytes) -> dict[tuple[int, int], int] | None:
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    entries: dict[tuple[int, int], int] = {}
    index = 0
    saw_free_zero = False
    while index < len(lines):
        header = re.fullmatch(rb"(\d+)\s+(\d+)", lines[index])
        if header is None:
            return None
        first, count = map(int, header.groups())
        if count < 1 or count > 100_000 or index + count >= len(lines) + 1:
            return None
        index += 1
        for number in range(first, first + count):
            if index >= len(lines):
                return None
            entry = re.fullmatch(rb"(\d{10})\s+(\d{5})\s+([nf])", lines[index])
            if entry is None:
                return None
            offset, generation, state = entry.groups()
            if state == b"n":
                entries[(number, int(generation))] = int(offset)
            elif number == 0:
                saw_free_zero = True
            index += 1
    return entries if saw_free_zero else None


def _object_offsets(data: bytes, xref_offset: int) -> dict[tuple[int, int], int] | None:
    objects: dict[tuple[int, int], int] = {}
    for match in _OBJECT.finditer(data, 0, xref_offset):
        identity = (int(match.group(1)), int(match.group(2)))
        if identity in objects or data.find(b"endobj", match.end(), xref_offset) < 0:
            return None
        objects[identity] = match.start()
    return objects


def _valid_catalog(data: bytes, offset: int, xref_offset: int) -> bool:
    end = data.find(b"endobj", offset, xref_offset)
    return end > offset and re.search(rb"/Type\s*/Catalog\b", data[offset:end]) is not None


__all__ = ["valid_pdf"]
