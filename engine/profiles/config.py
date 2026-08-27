from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


class ProfileError(Exception):
    pass


def canonical_hash(cfg: dict[str, Any]) -> str:
    """Hash of the semantic content, stable across key ordering and whitespace."""
    blob = json.dumps(cfg, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class EffectiveConfig:
    """One item's flattened configuration.

    `sources` maps a dotted field path to the layer that supplied it. The API
    returns it so every control in the settings UI can show where its value
    came from; without that a four-level hierarchy is unreadable.
    """

    project_id: str
    raw: dict[str, Any]
    content_hash: str
    sources: dict[str, str]

    def __getitem__(self, k: str) -> Any:
        return self.raw[k]

    def get(self, k: str, default: Any = None) -> Any:
        return self.raw.get(k, default)

    @property
    def forms(self) -> list[dict[str, Any]]:
        """Forms available for rotation. Disabled entries are excluded."""
        return [f for f in self.raw["forms"] if f.get("enabled", True)]

    @property
    def gate3_required(self) -> bool:
        return bool(self.raw["review"].get("gate3_required", False))

    def form(self, form_key: str) -> dict[str, Any]:
        """Look up any form by key, including disabled ones.

        A video already pinned to a form must still resolve it after someone
        disables that form for future rotations.
        """
        for f in self.raw["forms"]:
            if f["key"] == form_key:
                return f
        raise ProfileError(f"unknown form_key {form_key!r} in project {self.project_id!r}")

    def renderer(self) -> str:
        return self.raw["render"]["renderer"]
