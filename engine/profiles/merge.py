"""Pure layer merge. No database, no I/O.

Merge rules, from the design doc:
  scalars and prompt bodies  child wins
  dicts                      deep merge key by key
  keyed lists (forms)        merge by key: add, edit, or disable an entry
  plain lists                replace wholesale

`forms` merging by key is load-bearing rather than a convenience. A blind
replace at stream scope could silently drop a project below three structural
forms, which is the condition YouTube's inauthentic-content guidance treats as
ineligible for monetization.
"""

from __future__ import annotations

import copy
from typing import Any

from engine.profiles.config import ProfileError

# Dotted path -> the field that identifies an entry.
KEYED_LISTS = {"forms": "key"}


def merge_layers(
    layers: list[tuple[str, dict[str, Any]]],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Flatten ordered layers, lowest precedence first.

    Returns the merged config and a map of dotted path -> the layer that last
    wrote that path.
    """
    merged: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for name, partial in layers:
        _merge_into(merged, partial or {}, sources, name, prefix="")
    return merged, sources


def _merge_into(
    dst: dict[str, Any],
    src: dict[str, Any],
    sources: dict[str, str],
    layer: str,
    *,
    prefix: str,
) -> None:
    for key, value in src.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _merge_into(dst[key], value, sources, layer, prefix=f"{path}.")
        elif path in KEYED_LISTS and isinstance(value, list) and isinstance(dst.get(key), list):
            dst[key] = _merge_keyed(dst[key], value, KEYED_LISTS[path])
            # The collection itself keeps the layer that supplied it. Only the
            # entries this layer actually touched change hands -- a stream that
            # edits one form must not be shown as the source of the others.
            _claim_children(sources, path, value, layer)
        else:
            dst[key] = copy.deepcopy(value)
            _claim(sources, path, value, layer)


def _claim(sources: dict[str, str], path: str, value: Any, layer: str) -> None:
    """Attribute a path, and every path beneath it when a whole subtree lands."""
    sources[path] = layer
    _claim_children(sources, path, value, layer)


def _claim_children(sources: dict[str, str], path: str, value: Any, layer: str) -> None:
    """Attribute everything under `path`, entry by entry for keyed lists.

    Keyed lists merge per entry, so attribution has to be per entry too, keyed
    on the entry's identity rather than its index: `forms.<key>.<field>`. Index
    paths would be meaningless the moment a layer adds a form.
    """
    if isinstance(value, dict):
        for k, v in value.items():
            _claim(sources, f"{path}.{k}", v, layer)
    elif path in KEYED_LISTS and isinstance(value, list):
        key_field = KEYED_LISTS[path]
        for entry in value:
            if isinstance(entry, dict) and entry.get(key_field) is not None:
                _claim(sources, f"{path}.{entry[key_field]}", entry, layer)


def _merge_keyed(
    base: list[dict[str, Any]], override: list[dict[str, Any]], key_field: str
) -> list[dict[str, Any]]:
    out = [dict(entry) for entry in base]
    index = {entry.get(key_field): i for i, entry in enumerate(out)}
    for entry in override:
        identity = entry.get(key_field)
        if identity is None:
            raise ProfileError(f"form entry needs a {key_field!r}: {entry!r}")
        if identity in index:
            out[index[identity]].update(copy.deepcopy(entry))
        else:
            index[identity] = len(out)
            out.append(copy.deepcopy(entry))
    return out
