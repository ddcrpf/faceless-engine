"""Fail-closed structural validation for uploaded ISO BMFF media."""

from __future__ import annotations

import struct

_MAX_BOXES = 4_096
_MEDIA_HANDLERS = frozenset({b"vide", b"soun"})
_COMMON_BRANDS = frozenset({b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"qt  "})


def valid_mp4(data: bytes) -> bool:
    try:
        top_level = _parse_boxes(data, 0, len(data))
    except ValueError:
        return False
    if not top_level or top_level[0][0] != b"ftyp":
        return False
    ftyp = _payload(data, top_level[0])
    if not _valid_ftyp(ftyp):
        return False
    moov_boxes = [box for box in top_level if box[0] == b"moov"]
    media_data = [box for box in top_level if box[0] == b"mdat"]
    return (
        len(moov_boxes) == 1
        and bool(media_data)
        and any(end > start for _, start, end in media_data)
        and _valid_moov(data, moov_boxes[0])
    )


def _parse_boxes(data: bytes, start: int, end: int) -> list[tuple[bytes, int, int]]:
    boxes = []
    offset = start
    while offset < end:
        if len(boxes) >= _MAX_BOXES or offset + 8 > end:
            raise ValueError
        size = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        header_size = 8
        if size == 0:
            raise ValueError
        if size == 1:
            if offset + 16 > end:
                raise ValueError
            size = struct.unpack(">Q", data[offset + 8 : offset + 16])[0]
            header_size = 16
        if size < header_size or size > end - offset:
            raise ValueError
        box_end = offset + size
        boxes.append((kind, offset + header_size, box_end))
        offset = box_end
    if offset != end:
        raise ValueError
    return boxes


def _valid_ftyp(payload: bytes) -> bool:
    if len(payload) < 8 or len(payload) % 4:
        return False
    brands = {payload[:4], *(payload[index : index + 4] for index in range(8, len(payload), 4))}
    return bool(brands & _COMMON_BRANDS)


def _valid_moov(data: bytes, moov: tuple[bytes, int, int]) -> bool:
    try:
        children = _parse_boxes(data, moov[1], moov[2])
    except ValueError:
        return False
    tracks = [box for box in children if box[0] == b"trak"]
    return bool(tracks) and all(_valid_track(data, track) for track in tracks)


def _valid_track(data: bytes, track: tuple[bytes, int, int]) -> bool:
    try:
        children = _parse_boxes(data, track[1], track[2])
    except ValueError:
        return False
    media = [box for box in children if box[0] == b"mdia"]
    return len(media) == 1 and _valid_media(data, media[0])


def _valid_media(data: bytes, media: tuple[bytes, int, int]) -> bool:
    try:
        children = _parse_boxes(data, media[1], media[2])
    except ValueError:
        return False
    headers = [box for box in children if box[0] == b"hdlr"]
    metadata = [box for box in children if box[0] == b"mdhd"]
    return (
        len(headers) == 1
        and len(metadata) == 1
        and _valid_handler(_payload(data, headers[0]))
        and _valid_media_header(_payload(data, metadata[0]))
    )


def _valid_handler(payload: bytes) -> bool:
    return len(payload) >= 24 and payload[0] == 0 and payload[8:12] in _MEDIA_HANDLERS


def _valid_media_header(payload: bytes) -> bool:
    if len(payload) < 24:
        return False
    version = payload[0]
    if version == 0:
        timescale = struct.unpack(">I", payload[12:16])[0]
        duration = struct.unpack(">I", payload[16:20])[0]
    elif version == 1 and len(payload) >= 36:
        timescale = struct.unpack(">I", payload[20:24])[0]
        duration = struct.unpack(">Q", payload[24:32])[0]
    else:
        return False
    return timescale > 0 and duration > 0


def _payload(data: bytes, box: tuple[bytes, int, int]) -> bytes:
    return data[box[1] : box[2]]


__all__ = ["valid_mp4"]
