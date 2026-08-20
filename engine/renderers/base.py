"""The engine/niche seam that actually matters.

The brief's seam was `prompts + voice + style + examples`. That holds for
"mythology animation" and shatters for "science infographics", which needs a
different renderer, not a different style string.

Contract: Script -> [Shot] -> Renderer. Shots are niche-agnostic (duration,
narration span, intent). The Renderer decides what a shot looks like. Adding
the infographics niche later is then a new Renderer subclass and a config line,
not a rewrite.

Cost of this abstraction today: this file.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Shot:
    idx: int
    intent: str
    narration_start_s: float
    narration_end_s: float
    visual_prompt: str | None = None
    motion: dict[str, Any] = field(default_factory=dict)
    asset_uri: str | None = None

    @property
    def duration_s(self) -> float:
        return self.narration_end_s - self.narration_start_s


@dataclass
class CaptionWord:
    """From TTS character timestamps -- forced alignment, not ASR.

    You already know the exact text. Transcribing the audio back with Whisper
    introduces errors you do not currently have.
    """
    word: str
    start_s: float
    end_s: float


@dataclass
class RenderRequest:
    video_id: str
    shots: list[Shot]
    voice_uri: str
    captions: list[CaptionWord]
    style: dict[str, Any]
    out_path: Path
    width: int = 1080
    height: int = 1920
    fps: int = 30
    on_progress: Callable[[], None] | None = None


@dataclass
class RenderResult:
    path: Path
    duration_s: float
    cost_cents: float = 0.0


@dataclass
class ShotPlan:
    """Shots plus what it cost to work them out.

    Planning is usually an LLM call, so it is not free. Returning the cost the
    same way RenderResult does keeps it from being silently dropped -- which is
    exactly what happened before: the shot-plan call was billed on every video
    and recorded nowhere at all.
    """

    shots: list[Shot]
    cost_cents: float = 0.0
    # From the planning Completion, so the shot_plan cost event can carry them
    # too. None (not 0) on the no-LLM fallback path, where there is no call.
    input_tokens: int | None = None
    output_tokens: int | None = None
    model: str | None = None


class Renderer(ABC):
    """Implementations: KenBurnsRenderer (history), InfographicRenderer
    (science/tech), RemotionRenderer (if caption styling becomes the lever)."""

    key: str

    @abstractmethod
    def plan_shots(self, script: str, captions: list[CaptionWord],
                   style: dict[str, Any]) -> ShotPlan:
        """Split narration into shots. A renderer knows its own pacing."""

    @abstractmethod
    def render(self, req: RenderRequest) -> RenderResult:
        ...


_REGISTRY: dict[str, type[Renderer]] = {}


def register(cls: type[Renderer]) -> type[Renderer]:
    _REGISTRY[cls.key] = cls
    return cls


def get(key: str) -> Renderer:
    if key not in _REGISTRY:
        raise KeyError(f"no renderer {key!r}; have {sorted(_REGISTRY)}")
    return _REGISTRY[key]()
