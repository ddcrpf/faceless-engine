"""Niche config loading.

Source of truth is YAML in git: diffable, reviewable, rollback-able.
Every use is snapshotted into the DB by content hash, so any historical video
is exactly reproducible. Neither half alone is sufficient (DESIGN.md Part 3).

Workers must never import a niche-specific module. They take a channel_id,
resolve the config, and read fields. That is the entire engine/niche seam.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select

from engine import schema
from engine.db import tx

NICHES_DIR = Path(__file__).resolve().parent.parent / "niches"

REQUIRED_KEYS = {
    "niche_key",
    "display_name",
    "forms",
    "prompts",
    "voice",
    "visual",
    "render",
    "review",
}


class ConfigError(Exception):
    pass


def canonical_hash(cfg: dict[str, Any]) -> str:
    """Hash of the semantic content, stable across key ordering and whitespace."""
    blob = json.dumps(cfg, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class NicheConfig:
    key: str
    raw: dict[str, Any]
    content_hash: str

    def __getitem__(self, k: str) -> Any:
        return self.raw[k]

    def get(self, k: str, default: Any = None) -> Any:
        return self.raw.get(k, default)

    @property
    def forms(self) -> list[dict[str, Any]]:
        return self.raw["forms"]

    @property
    def gate3_required(self) -> bool:
        return bool(self.raw["review"].get("gate3_required", False))

    def form(self, form_key: str) -> dict[str, Any]:
        for f in self.forms:
            if f["key"] == form_key:
                return f
        raise ConfigError(f"unknown form_key {form_key!r} in niche {self.key!r}")

    def renderer(self) -> str:
        """Which Renderer implementation this niche uses.

        This is the seam that lets 'science infographics' exist later without a
        rewrite -- it is a different renderer, not a different style string.
        """
        return self.raw["render"]["renderer"]


def load(niche_key: str, *, niches_dir: Path | None = None) -> NicheConfig:
    root = niches_dir or NICHES_DIR
    path = root / niche_key / "niche.yaml"
    if not path.exists():
        raise ConfigError(f"no niche config at {path}")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    validate(cfg, niche_key)
    return NicheConfig(key=niche_key, raw=cfg, content_hash=canonical_hash(cfg))


def validate(cfg: dict[str, Any], expected_key: str | None = None) -> None:
    missing = REQUIRED_KEYS - set(cfg)
    if missing:
        raise ConfigError(f"niche config missing keys: {sorted(missing)}")
    if expected_key and cfg["niche_key"] != expected_key:
        raise ConfigError(
            f"niche_key {cfg['niche_key']!r} does not match directory {expected_key!r}"
        )
    if not cfg["forms"]:
        raise ConfigError("niche config must define at least one form")
    keys = [f["key"] for f in cfg["forms"]]
    if len(keys) != len(set(keys)):
        raise ConfigError("duplicate form keys")
    if len(keys) < 3:
        # Not arbitrary: fewer than 3 structures and consecutive videos start
        # reading as templated, which is the YPP inauthentic-content trigger.
        raise ConfigError(
            "niche config must define >= 3 forms (anti-template requirement)"
        )
    for kind in ("topic", "script", "factcheck"):
        if kind not in cfg["prompts"]:
            raise ConfigError(f"missing prompt: {kind}")

    # A fact-checker with no tools has no retrieval: it grades from memory and
    # fabricates the `sources` it returns, which is worse than no check at all
    # because the output looks authoritative. Validated rather than defaulted so
    # a new niche cannot ship a blind checker by omission.
    tools = cfg.get("factcheck_tools")
    if not tools:
        raise ConfigError(
            "missing factcheck_tools: the fact-checker needs retrieval, or it "
            "grades claims from memory and invents its sources"
        )
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        raise ConfigError("factcheck_tools must be a list of tool definitions")
    for t in tools:
        if "type" not in t or "name" not in t:
            raise ConfigError(f"factcheck_tools entry needs 'type' and 'name': {t!r}")

    # Placeholders that pass a presence check but fail at call time. voice_id
    # shipped as REPLACE_ME in both niches, so voicing 404'd on every attempt
    # while `engine validate` reported the config fine.
    for section, field in (("voice", "voice_id"), ("voice", "model_id")):
        value = cfg.get(section, {}).get(field)
        if not value:
            raise ConfigError(f"missing {section}.{field}")
        if str(value).strip().upper().startswith("REPLACE_ME"):
            raise ConfigError(
                f"{section}.{field} is still the placeholder {value!r} -- set a real value"
            )


def snapshot(cfg: NicheConfig) -> int:
    """Record this config version in the DB; return its id. Idempotent."""
    t = schema.niche_config_versions
    with tx() as conn:
        row = conn.execute(
            select(t.c.id).where(
                t.c.niche_key == cfg.key, t.c.content_hash == cfg.content_hash
            )
        ).first()
        if row:
            return int(row[0])
        res = conn.execute(
            t.insert().values(
                niche_key=cfg.key, content_hash=cfg.content_hash, config=cfg.raw
            )
        )
        return int(res.inserted_primary_key[0])


def for_channel(channel_id: str) -> NicheConfig:
    """The only lookup a worker is allowed to do."""
    with tx() as conn:
        row = conn.execute(
            select(schema.channels.c.niche_key).where(
                schema.channels.c.id == channel_id
            )
        ).first()
    if not row:
        raise ConfigError(f"unknown channel {channel_id!r}")
    return load(row[0])


def pick_form(cfg: NicheConfig, recent_form_keys: list[str]) -> str:
    """Choose a structural form, avoiding the recent window.

    This is the anti-template mechanism. `cooldown` is how many videos must pass
    before a form may repeat.
    """
    cooldown = int(cfg.raw["review"].get("form_cooldown", 4))
    blocked = set(recent_form_keys[:cooldown])
    pool = [f for f in cfg.forms if f["key"] not in blocked]
    if not pool:  # cooldown longer than the form list; fall back to least-recent
        pool = [f for f in cfg.forms if f["key"] != (recent_form_keys[:1] or [None])[0]]
    weights = [float(f.get("weight", 1.0)) for f in pool]
    return random.choices(pool, weights=weights, k=1)[0]["key"]


def sample_examples(
    niche_key: str, form_key: str, k: int = 3
) -> list[tuple[int, str]]:
    """Random subset of the few-shot pool, biased toward the target form.

    Always sending the same 4 examples is what causes mode collapse; sampling
    keeps the distribution wide as the pool grows from Gate 2 promotions.
    """
    t = schema.script_examples
    with tx() as conn:
        rows = conn.execute(
            select(t.c.id, t.c.body, t.c.form_key, t.c.weight).where(
                t.c.niche_key == niche_key, t.c.active.is_(True)
            )
        ).all()
    if not rows:
        return []
    same = [r for r in rows if r.form_key == form_key]
    other = [r for r in rows if r.form_key != form_key]
    picked: list = []
    if same:
        picked += random.sample(same, k=min(1, len(same)))
    remaining = [r for r in same + other if r not in picked]
    n = min(k - len(picked), len(remaining))
    if n > 0:
        picked += random.choices(
            remaining, weights=[float(r.weight) for r in remaining], k=n
        )
    seen, out = set(), []
    for r in picked:
        if r.id not in seen:
            seen.add(r.id)
            out.append((int(r.id), r.body))
    return out
