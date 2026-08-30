"""The creator's brief, as a block the writer can read but not be replaced by.

A production started from a brief carries the creator's own words. They belong
in the writing prompt, but they are context, not output: an existing script is
source material the writer rewrites, and it still goes through the independent
fact-check and review like any other draft. The block says so in the prompt as
well as in the pipeline, because a model handed a finished script will
otherwise return it unchanged.

Pure: it reads a snapshot and returns text.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["BRIEF_END", "BRIEF_START", "writer_context"]

BRIEF_START = "<<<CREATOR BRIEF START>>>"
BRIEF_END = "<<<CREATOR BRIEF END>>>"

#: Bilingual labels: the first production languages are Hindi and Hinglish, and
#: the writer is being asked to work in them.
_FIELDS: tuple[tuple[str, str], ...] = (
    ("core_idea", "मुख्य विचार / Core idea"),
    ("audience_outcome", "दर्शक का परिणाम / Audience outcome"),
    ("angle", "दृष्टिकोण / Angle"),
    ("creator_notes", "निर्माता की टिप्पणी / Creator notes"),
    ("audience_context", "दर्शक संदर्भ / Audience context"),
    ("language_pack", "भाषा / Language pack"),
    ("register", "शैली / Register"),
    ("script_presentation", "लिपि / Script presentation"),
    ("pronunciation_guidance", "उच्चारण मार्गदर्शन / Pronunciation guidance"),
)

_LISTS: tuple[tuple[str, str], ...] = (
    ("key_points", "अवश्य शामिल करें / Must include"),
    ("exclusions", "इनसे बचें / Avoid"),
)

_SOURCE_SCRIPT_LABEL = (
    "स्रोत सामग्री / Source material only -- an earlier script supplied by the "
    "creator. Rewrite it in your own words to the brief above. It has not been "
    "checked and it is not an approved script."
)


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _entries(value: Any) -> list[str]:
    if isinstance(value, str):
        entry = _text(value)
        return [entry] if entry else []
    if isinstance(value, list | tuple):
        return [item for item in (_text(child) for child in value) if item]
    return []


def writer_context(brief_snapshot: Mapping[str, Any] | None) -> str:
    """The creator-brief block, or an empty string when there is no brief."""
    if not isinstance(brief_snapshot, Mapping):
        return ""

    lines: list[str] = []
    title = _text(brief_snapshot.get("working_title"))
    if title:
        lines.append(f"कार्य शीर्षक / Working title: {title}")
    for key, label in _FIELDS:
        value = _text(brief_snapshot.get(key))
        if value:
            lines.append(f"{label}: {value}")
    for key, label in _LISTS:
        entries = _entries(brief_snapshot.get(key))
        if entries:
            lines.append(f"{label}:")
            lines.extend(f"- {entry}" for entry in entries)

    existing = _text(brief_snapshot.get("existing_script"))
    if existing:
        lines.append(_SOURCE_SCRIPT_LABEL)
        lines.append(existing)

    if not lines:
        return ""
    return "\n".join([BRIEF_START, *lines, BRIEF_END])
