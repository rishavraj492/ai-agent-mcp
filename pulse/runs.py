"""Run folders: data/runs/<ISO-week>/ with one file per stage.

All writes are atomic (temp file + rename), so a crash never leaves a
half-written stage file behind (EC-ORC-02).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

M = TypeVar("M", bound=BaseModel)

# Stage name -> file name inside the run folder.
STAGE_FILES: dict[str, str] = {
    "raw": "raw_reviews.jsonl",
    "ingest_summary": "ingest_summary.json",
    "clean": "clean_reviews.jsonl",
    "clean_summary": "clean_summary.json",
    "labeled": "labeled_reviews.jsonl",
    "themes": "themes.json",
    "spotcheck": "theme_spotcheck.md",
    "selection": "selection.json",
    "quote_candidates": "quote_candidates.md",
    "pulse": "pulse.md",
    "pulse_rejected": "pulse_rejected.md",
    "validation": "validation.json",
    "delivery": "delivery.json",
    "run_log": "run_log.json",
}


def run_id_for(day: date | datetime | None = None) -> str:
    """ISO-week run id, e.g. '2026-W49'. Uses isocalendar(), so week 53 / year rollover is
    correct (EC-ORC-04). Computed once at run start and then kept (EC-ORC-03)."""
    if day is None:
        day = datetime.now(UTC)
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class RunFolder:
    def __init__(self, data_dir: Path, run_id: str):
        self.run_id = run_id
        self.root = Path(data_dir) / "runs" / run_id

    def ensure(self) -> RunFolder:
        self.root.mkdir(parents=True, exist_ok=True)
        return self

    def path(self, stage: str) -> Path:
        try:
            return self.root / STAGE_FILES[stage]
        except KeyError:
            raise KeyError(f"unknown stage {stage!r}; known: {sorted(STAGE_FILES)}") from None

    def exists(self, stage: str) -> bool:
        return self.path(stage).is_file()

    # --- text ---
    def write_text(self, stage: str, text: str) -> Path:
        p = self.path(stage)
        atomic_write_text(p, text)
        return p

    def read_text(self, stage: str) -> str:
        return self.path(stage).read_text(encoding="utf-8")

    # --- json ---
    def write_json(self, stage: str, data: BaseModel | dict[str, Any] | list[Any]) -> Path:
        if isinstance(data, BaseModel):
            text = data.model_dump_json(indent=2)
        else:
            text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
        return self.write_text(stage, text + "\n")

    def read_json(self, stage: str, model: type[M] | None = None) -> Any:
        text = self.read_text(stage)
        return model.model_validate_json(text) if model else json.loads(text)

    # --- jsonl ---
    def write_jsonl(self, stage: str, items: Iterable[BaseModel]) -> Path:
        lines = [item.model_dump_json() for item in items]
        return self.write_text(stage, "\n".join(lines) + ("\n" if lines else ""))

    def read_jsonl(self, stage: str, model: type[M]) -> list[M]:
        out: list[M] = []
        for line in self.read_text(stage).splitlines():
            if line.strip():
                out.append(model.model_validate_json(line))
        return out
