from __future__ import annotations

import struct


def mp4_bytes() -> bytes:
    def box(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", len(payload) + 8, kind) + payload

    ftyp = box(b"ftyp", b"isom\x00\x00\x00\x00isom")
    mdhd = box(
        b"mdhd",
        b"\x00\x00\x00\x00" + struct.pack(">IIII", 0, 0, 1_000, 1) + b"\x00\x00\x00\x00",
    )
    hdlr = box(
        b"hdlr",
        b"\x00\x00\x00\x00" + b"\x00\x00\x00\x00" + b"vide" + b"\x00" * 12 + b"Video\x00",
    )
    moov = box(b"moov", box(b"trak", box(b"mdia", mdhd + hdlr)))
    return ftyp + moov + box(b"mdat", b"\x00\x00\x00\x01")


def pdf_bytes(*, catalog_extra: bytes = b"") -> bytes:
    header = b"%PDF-1.7\n"
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R " + catalog_extra + b">>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Count 0 /Kids [] >>\nendobj\n",
    ]
    offsets = []
    body = header
    for value in objects:
        offsets.append(len(body))
        body += value
    xref_offset = len(body)
    xref = (
        b"xref\n0 3\n"
        b"0000000000 65535 f \n"
        + f"{offsets[0]:010d} 00000 n \n".encode()
        + f"{offsets[1]:010d} 00000 n \n".encode()
    )
    trailer = (
        b"trailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n"
        + str(xref_offset).encode()
        + b"\n%%EOF\n"
    )
    return body + xref + trailer
