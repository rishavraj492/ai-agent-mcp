"""data/state.json: what has been delivered, per ISO week (EC-GML-06, EC-DOC-06).

The MCP server cannot read a Doc or edit/delete a draft, so this file is the only
record of what was already written. It is updated after every step.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from pulse.runs import atomic_write_text

Status = Literal["done", "failed", "unknown"]  # unknown = OUTCOME_UNKNOWN, never auto-retried


class StepState(BaseModel):
    status: Status
    code: str | None = None
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    doc_id: str | None = None      # docs step: which Doc it was appended to
    draft_id: str | None = None    # gmail step


class WeekState(BaseModel):
    pulse_sha256: str
    doc: StepState | None = None
    draft: StepState | None = None


class DeliveryState(BaseModel):
    doc_url: str | None = None
    weeks: dict[str, WeekState] = Field(default_factory=dict)


def state_path(data_dir: Path) -> Path:
    return Path(data_dir) / "state.json"


def load_state(data_dir: Path) -> DeliveryState:
    p = state_path(data_dir)
    if not p.is_file():
        return DeliveryState()
    try:
        return DeliveryState.model_validate_json(p.read_text(encoding="utf-8"))
    except ValueError:
        # Corrupt state: start fresh but keep the bad file for inspection (EC-DOC-05).
        p.replace(p.with_suffix(".corrupt.json"))
        return DeliveryState()


def save_state(data_dir: Path, state: DeliveryState) -> None:
    atomic_write_text(state_path(data_dir), state.model_dump_json(indent=2) + "\n")
