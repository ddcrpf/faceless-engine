from __future__ import annotations

import pathlib


def test_music_is_absent_when_no_uri_is_configured(tmp_path):
    from engine.workers.rendering import resolve_music_path

    assert resolve_music_path({"music": {"enabled": True}}, tmp_path) is None


def test_music_is_absent_when_disabled_even_with_a_uri(tmp_path):
    from engine.workers.rendering import resolve_music_path

    cfg = {"music": {"enabled": False, "uri": "r2://bucket/music.mp3"}}
    assert resolve_music_path(cfg, tmp_path) is None


def test_music_is_absent_when_the_music_block_is_missing_entirely(tmp_path):
    from engine.workers.rendering import resolve_music_path

    assert resolve_music_path({}, tmp_path) is None


def test_music_downloads_to_the_work_directory_when_configured(tmp_path, monkeypatch):
    from engine.workers import rendering

    calls = []

    def fake_download(uri, dest):
        calls.append((uri, dest))
        pathlib.Path(dest).write_bytes(b"fake mp3")

    monkeypatch.setattr(rendering.storage, "download", fake_download)

    cfg = {"music": {"enabled": True, "uri": "r2://bucket/music.mp3"}}
    got = rendering.resolve_music_path(cfg, tmp_path)

    assert got is not None
    assert pathlib.Path(got).read_bytes() == b"fake mp3"
    assert calls[0][0] == "r2://bucket/music.mp3"
