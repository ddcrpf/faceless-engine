"""The creator-facing slice of a resolved configuration.

A resolved profile is the workers' input. It carries prompt bodies, provider
model ids, fact-check tool definitions, and renderer parameters -- none of which
belong in a product contract, and several of which are read by nothing at all.

The allowlists below are explicit paths, never prefixes. A wildcard over a group
would be wrong in both directions: `voice.settings` mixes a creator's pacing
choice with provider-tuned numbers, and `review` mixes approval policy with
system scheduling. Enumerating is the point.

The boundary holds on write as well as read. A read-only projection would leave
the API able to store a prompt body it refuses to echo back.
"""

from __future__ import annotations

from typing import Any

from engine.profiles.config import ProfileError

#: Fields a creator may read and edit, as exact dotted paths. `forms` entries
#: are addressed as `forms.<key>.<field>`, matching the attribution paths
#: `merge._claim_children` produces.
WRITABLE: frozenset[str] = frozenset(
    {
        "forms.description",
        "forms.enabled",
        # Script length. The rest of `prompts` is prompt bodies and sampling
        # parameters.
        "prompts.target_words",
        "production.language_pack",
        "production.register",
        "production.script_presentation",
        "production.recipe_key",
        "production.target_duration_s",
        "production.hook_enabled",
        "voice.settings.speed",
        # The only caption fields the renderer actually reads.
        "render.captions.size_px",
        "render.captions.safe_area_bottom_pct",
        "render.music.enabled",
        "render.music.gain_db",
        "review.gate3_required",
        "review.fact_check_blocks_approval",
        "publish.hashtags",
        "publish.ai_disclosure",
        "publish.youtube.made_for_kids",
    }
)

#: Readable but never writable. `forms.key` is how an entry is addressed; a
#: creator renames the description, not the identity.
READ_ONLY: frozenset[str] = frozenset({"forms.key"})

READABLE: frozenset[str] = WRITABLE | READ_ONLY

#: Product names for the paths above, used when refusing a write. A creator
#: should be told which setting was rejected, not which key.
_FIELD_NAMES: dict[str, str] = {
    "prompts": "script and prompt instructions",
    "voice": "narrator and voice provider settings",
    "visual": "visual provider and style instructions",
    "render": "rendering and output settings",
    "review": "review and approval settings",
    "publish": "publishing settings",
    "forms": "story structures",
    "factcheck_tools": "fact-checking tools",
    "niche_key": "the legacy configuration key",
    "display_name": "the configuration name",
}


def _field_name(path: str) -> str:
    return _FIELD_NAMES.get(path.split(".", 1)[0], path.split(".", 1)[0])


_FORM_FIELDS = tuple(
    sorted(path.split(".", 1)[1] for path in READABLE if path.startswith("forms."))
)


def _project_forms(forms: Any) -> list[dict[str, Any]]:
    """Reduce each structural form to what a creator chooses about it."""
    if not isinstance(forms, list):
        return []
    return [
        {field: entry[field] for field in _FORM_FIELDS if field in entry}
        for entry in forms
        if isinstance(entry, dict)
    ]


def _project_tree(value: Any, prefix: str) -> Any:
    """Keep only allowlisted leaves, dropping groups that end up empty."""
    if prefix == "forms":
        return _project_forms(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, inner in value.items():
            path = f"{prefix}.{key}" if prefix else key
            if path in READABLE:
                out[key] = inner
                continue
            projected = _project_tree(inner, path)
            # `forms` projects to a list; every other group to a dict. Either
            # way an empty result means the group had nothing creator-facing in
            # it, and an empty group is noise in the response.
            if projected:
                out[key] = projected
        return out
    return {}


def project_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """The creator-visible configuration."""
    return _project_tree(raw, "")


def is_creator_visible(path: str) -> bool:
    """Whether a dotted path names something a creator can see."""
    if path in READABLE:
        return True
    # `forms.<key>` and `forms.<key>.<field>`: an entry is attributable when the
    # field it names is one a creator can see.
    parts = path.split(".")
    if parts[0] == "forms":
        return len(parts) == 2 or (len(parts) == 3 and f"forms.{parts[2]}" in READABLE)
    return False


def project_sources(sources: dict[str, str]) -> dict[str, str]:
    """Attribution for exactly the paths `project_settings` returns."""
    return {
        path: layer
        for path, layer in sources.items()
        if is_creator_visible(path)
    }


def _walk_written_paths(value: Any, prefix: str) -> list[str]:
    if prefix == "forms":
        if not isinstance(value, list):
            return ["forms"]
        paths = []
        for entry in value:
            if not isinstance(entry, dict):
                return ["forms"]
            paths.extend(f"forms.{field}" for field in entry)
        return paths
    if isinstance(value, dict) and value:
        paths = []
        for key, inner in value.items():
            paths.extend(_walk_written_paths(inner, f"{prefix}.{key}" if prefix else key))
        return paths
    return [prefix] if prefix else []


def reject_internal_paths(groups: dict[str, Any]) -> None:
    """Refuse a request that writes outside the creator contract.

    Applies to request bodies only. Stored versions may legitimately contain
    internal paths -- the YAML importer writes them -- so restoring or
    duplicating a version must not be filtered through this.
    """
    # `forms.key` is accepted even though it is read-only: an entry has to name
    # itself to be addressable, and `merge._merge_keyed` requires it. It selects
    # which form is being edited rather than changing anything.
    accepted = WRITABLE | {"forms.key"}
    refused = sorted(
        {path for path in _walk_written_paths(groups, "") if path not in accepted}
    )
    if not refused:
        return
    names = sorted({_field_name(path) for path in refused})
    raise ProfileError(
        f"{names[0].capitalize()} cannot be changed here."
        if len(names) == 1
        else "These settings cannot be changed here: " + ", ".join(names) + "."
    )
