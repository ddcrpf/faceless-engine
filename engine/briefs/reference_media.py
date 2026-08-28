"""Bounded structural checks for directly uploaded draft references."""

from __future__ import annotations

import struct
import zlib


class UnsupportedReferenceMedia(ValueError):
    pass


_SAFE_GENERIC_MEDIA_TYPES = frozenset({"", "application/octet-stream"})
_MEDIA_TYPE_ALIASES = {
    "image/jpeg": frozenset({"image/jpeg", "image/jpg"}),
    "image/png": frozenset({"image/png"}),
    "image/webp": frozenset({"image/webp"}),
    "audio/mpeg": frozenset({"audio/mpeg", "audio/mp3"}),
    "audio/wav": frozenset({"audio/wav", "audio/wave", "audio/x-wav"}),
    "video/mp4": frozenset({"video/mp4"}),
    "application/pdf": frozenset({"application/pdf"}),
}


def detect_reference_media(data: bytes) -> str:
    validators = (
        ("image/jpeg", _valid_jpeg),
        ("image/png", _valid_png),
        ("image/webp", _valid_webp),
        ("audio/mpeg", _valid_mp3),
        ("audio/wav", _valid_wav),
        ("video/mp4", _valid_mp4),
        ("application/pdf", _valid_pdf),
    )
    for media_type, validator in validators:
        if validator(data):
            return media_type
    raise UnsupportedReferenceMedia


def validate_claimed_media_type(claimed: str | None, detected: str) -> None:
    normalized = (claimed or "").split(";", 1)[0].strip().lower()
    if normalized in _SAFE_GENERIC_MEDIA_TYPES:
        return
    if normalized not in _MEDIA_TYPE_ALIASES[detected]:
        raise UnsupportedReferenceMedia


def _valid_jpeg(data: bytes) -> bool:
    if len(data) < 8 or not data.startswith(b"\xff\xd8"):
        return False
    offset = 2
    while offset < len(data):
        marker_start = offset
        if data[offset] != 0xFF:
            return False
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            return False
        marker = data[offset]
        offset += 1
        if marker == 0xD9:
            return offset == len(data)
        if marker == 0x00:
            return False
        if marker in {*range(0xD0, 0xD8), 0x01}:
            continue
        if offset + 2 > len(data):
            return False
        length = struct.unpack(">H", data[offset : offset + 2])[0]
        if length < 2 or offset + length > len(data):
            return False
        offset += length
        if marker == 0xDA:
            offset = _scan_jpeg_entropy(data, offset)
            if offset < 0:
                return False
        if offset <= marker_start:
            return False
    return False


def _scan_jpeg_entropy(data: bytes, offset: int) -> int:
    while offset + 1 < len(data):
        marker = data.find(b"\xff", offset)
        if marker < 0 or marker + 1 >= len(data):
            return -1
        following = data[marker + 1]
        if following == 0x00 or following in range(0xD0, 0xD8):
            offset = marker + 2
            continue
        return marker
    return -1


def _valid_png(data: bytes) -> bool:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    offset = 8
    kinds: list[bytes] = []
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        end = offset + 12 + length
        if end > len(data):
            return False
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        expected_crc = struct.unpack(">I", data[offset + 8 + length : end])[0]
        if zlib.crc32(kind + payload) & 0xFFFFFFFF != expected_crc:
            return False
        kinds.append(kind)
        if kind == b"IHDR":
            if length != 13:
                return False
            width, height = struct.unpack(">II", payload[:8])
            if width == 0 or height == 0:
                return False
        offset = end
        if kind == b"IEND":
            break
    return (
        offset == len(data)
        and kinds[:1] == [b"IHDR"]
        and b"IDAT" in kinds
        and kinds[-1:] == [b"IEND"]
    )


def _valid_webp(data: bytes) -> bool:
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    declared = struct.unpack("<I", data[4:8])[0]
    if declared + 8 != len(data):
        return False
    offset = 12
    first_kind = None
    while offset + 8 <= len(data):
        kind = data[offset : offset + 4]
        length = struct.unpack("<I", data[offset + 4 : offset + 8])[0]
        if first_kind is None:
            first_kind = kind
        offset += 8 + length + (length % 2)
        if offset > len(data):
            return False
    return offset == len(data) and first_kind in {b"VP8 ", b"VP8L", b"VP8X"}


def _valid_mp3(data: bytes) -> bool:
    offset = 0
    if data.startswith(b"ID3"):
        if len(data) < 10 or any(byte & 0x80 for byte in data[6:10]):
            return False
        shifts = (21, 14, 7, 0)
        tag_size = sum(
            byte << shift
            for byte, shift in zip(data[6:10], shifts, strict=True)
        )
        offset = 10 + tag_size
    saw_frame = False
    while offset < len(data):
        if len(data) - offset == 128 and data[offset : offset + 3] == b"TAG":
            return saw_frame
        frame_length = _mp3_frame_length(data, offset)
        if frame_length is None or offset + frame_length > len(data):
            return False
        saw_frame = True
        offset += frame_length
    return saw_frame


def _mp3_frame_length(data: bytes, offset: int) -> int | None:
    if len(data) < offset + 4:
        return None
    header = int.from_bytes(data[offset : offset + 4], "big")
    version = (header >> 19) & 0b11
    layer = (header >> 17) & 0b11
    bitrate_index = (header >> 12) & 0b1111
    sample_rate_index = (header >> 10) & 0b11
    if (
        header >> 21 != 0x7FF
        or version == 0b01
        or layer != 0b01
        or bitrate_index in {0, 0b1111}
        or sample_rate_index == 0b11
    ):
        return None
    if version == 0b11:
        bitrates = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
        sample_rates = (44_100, 48_000, 32_000)
        coefficient = 144
    else:
        bitrates = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        base_rates = (22_050, 24_000, 16_000)
        sample_rates = tuple(rate // 2 for rate in base_rates) if version == 0 else base_rates
        coefficient = 72
    padding = (header >> 9) & 1
    units = coefficient * bitrates[bitrate_index] * 1_000
    return units // sample_rates[sample_rate_index] + padding


def _valid_wav(data: bytes) -> bool:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return False
    if struct.unpack("<I", data[4:8])[0] + 8 != len(data):
        return False
    offset = 12
    saw_fmt = False
    saw_data = False
    while offset + 8 <= len(data):
        kind = data[offset : offset + 4]
        length = struct.unpack("<I", data[offset + 4 : offset + 8])[0]
        end = offset + 8 + length
        if end > len(data):
            return False
        saw_fmt |= kind == b"fmt " and length >= 16
        saw_data |= kind == b"data"
        offset = end + (length % 2)
    return offset == len(data) and saw_fmt and saw_data


def _valid_mp4(data: bytes) -> bool:
    offset = 0
    saw_ftyp = False
    while offset + 8 <= len(data):
        size = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        if size == 1:
            if offset + 16 > len(data):
                return False
            size = struct.unpack(">Q", data[offset + 8 : offset + 16])[0]
        if size < 8 or offset + size > len(data):
            return False
        if kind == b"ftyp":
            saw_ftyp = size >= 16
        offset += size
    return offset == len(data) and saw_ftyp


def _valid_pdf(data: bytes) -> bool:
    if not data.startswith(b"%PDF-"):
        return False
    marker = data.rfind(b"%%EOF")
    return marker >= 8 and not data[marker + 5 :].strip(b"\x00\t\r\n\x0c ")


__all__ = [
    "UnsupportedReferenceMedia",
    "detect_reference_media",
    "validate_claimed_media_type",
]
