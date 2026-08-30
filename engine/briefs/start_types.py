"""Shared result and safe failure types for production starts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


class StartConflict(RuntimeError):
    pass


class StartRetryable(RuntimeError):
    pass


@dataclass(frozen=True)
class StartResult:
    outcome: Literal["started", "checking_outcome", "retry_safe"]
    video_id: str | None
    status: str

    def as_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"outcome": self.outcome, "status": self.status}
        if self.video_id is not None:
            payload["video_id"] = self.video_id
        return payload
