"""End-to-end weekly run: ingest -> clean -> theme -> select -> compose (-> deliver).

- One run per ISO week at a time: a lock file in the run folder (EC-ORC-01). A lock
  older than `run.stale_lock_hours` is treated as left over from a crash.
- The run id is fixed at the start (EC-ORC-03, EC-ORC-04); each stage writes its files
  atomically, so `from_stage` can resume after a failure (EC-ORC-02).
- The config used is saved next to the outputs (EC-ORC-07), and `run_log.json` records
  timings, counts, token usage and errors — never review text.
- Delivery is off by default: a person clicks "Add to Doc" / "Create Gmail draft".
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from pulse.config import Env, Settings
from pulse.llm import LLM
from pulse.runs import RunFolder, atomic_write_text, run_id_for

log = logging.getLogger("pulse.pipeline")

STAGES = ["ingest", "clean", "theme", "select", "compose"]


class PipelineError(RuntimeError):
    pass


class RunLocked(PipelineError):
    pass


@dataclass
class StageResult:
    stage: str
    status: str               # ok | failed | skipped
    seconds: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class RunLog:
    run_id: str
    started_at: str
    finished_at: str | None = None
    status: str = "running"   # running | ok | failed
    stages: list[StageResult] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "started_at": self.started_at,
            "finished_at": self.finished_at, "status": self.status,
            "stages": [vars(s) for s in self.stages], "usage": self.usage,
        }


class RunLock:
    """`<run folder>/.lock` holding pid + start time. Only age decides staleness:
    checking whether a pid is alive is not portable (os.kill on Windows terminates)."""

    def __init__(self, run: RunFolder, stale_hours: float):
        self.path = run.root / ".lock"
        self.stale = timedelta(hours=stale_hours)

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                info = json.loads(self.path.read_text(encoding="utf-8"))
                started = datetime.fromisoformat(info["started_at"])
            except (ValueError, KeyError, OSError):
                started = datetime.min.replace(tzinfo=UTC)
            if datetime.now(UTC) - started < self.stale:
                raise RunLocked(f"a run for this week is already in progress "
                                f"(started {started:%H:%M} UTC)")
            log.warning("removing a stale lock from %s", started.isoformat())
            self.path.unlink(missing_ok=True)
        payload = json.dumps({"pid": os.getpid(), "started_at": datetime.now(UTC).isoformat()})
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as e:
            raise RunLocked("a run for this week is already in progress") from e
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)

    def release(self) -> None:
        self.path.unlink(missing_ok=True)

    def held(self) -> bool:
        return self.path.exists()


def _counts(stage: str, result: Any) -> dict[str, Any]:
    """Small, content-free summary per stage for run_log.json."""
    if stage == "ingest":
        return {"reviews": result.summary.get("total_reviews")}
    if stage == "clean":
        return {"clean_reviews": result.summary.get("clean_reviews"),
                "redacted": result.summary.get("redacted_reviews")}
    if stage == "theme":
        return {"themes": len(result.themes.themes),
                "other_share": result.themes.other_share,
                "rediscovered": bool(result.discovered_because)}
    if stage == "select":
        return {"top_themes": [t.id for t in result.selection.top_themes],
                "quotes": len(result.selection.quotes)}
    if stage == "compose":
        return {"attempts": result.attempts, "empty_week": result.empty,
                "passed": all(c.ok for c in result.checks if c.hard)}
    return {}


def run_pipeline(
    settings: Settings,
    env: Env,
    *,
    run_id: str | None = None,
    from_stage: str = "ingest",
    to_stage: str = "compose",
    from_csv: Path | None = None,
    rediscover: bool = False,
    check_agreement: bool = True,
    deliver_empty: bool | None = None,
    llm: LLM | None = None,
    stage_runners: dict[str, Callable[..., Any]] | None = None,
    on_stage: Callable[[str, str], None] | None = None,
) -> RunLog:
    if from_stage not in STAGES or to_stage not in STAGES:
        raise PipelineError(f"stages are {STAGES}")
    first, last = STAGES.index(from_stage), STAGES.index(to_stage)
    if first > last:
        raise PipelineError("from_stage comes after to_stage")

    run = RunFolder(env.data_dir, run_id or run_id_for()).ensure()
    lock = RunLock(run, settings.run.stale_lock_hours)
    lock.acquire()
    llm = llm or LLM(settings.llm)
    runners = stage_runners or _default_runners(settings, env, run, llm, from_csv=from_csv,
                                                rediscover=rediscover,
                                                check_agreement=check_agreement,
                                                deliver_empty=deliver_empty)
    rlog = RunLog(run_id=run.run_id, started_at=datetime.now(UTC).isoformat())
    try:
        atomic_write_text(run.root / "config.snapshot.yaml",
                          yaml.safe_dump(settings.model_dump(mode="json"), sort_keys=False))
        for i, stage in enumerate(STAGES):
            if not first <= i <= last:
                rlog.stages.append(StageResult(stage, "skipped"))
                continue
            if on_stage:
                on_stage(stage, "running")
            log.info("stage %s: started", stage)
            t0 = time.monotonic()
            try:
                result = runners[stage]()
            except Exception as e:  # noqa: BLE001 - record any failure, then stop
                rlog.stages.append(StageResult(stage, "failed", round(time.monotonic() - t0, 1),
                                               error=f"{type(e).__name__}: {e}"[:500]))
                rlog.status = "failed"
                log.error("stage %s: failed: %s", stage, type(e).__name__)
                if on_stage:
                    on_stage(stage, "failed")
                break
            rlog.stages.append(StageResult(stage, "ok", round(time.monotonic() - t0, 1),
                                           _counts(stage, result)))
            log.info("stage %s: done in %.0fs", stage, rlog.stages[-1].seconds)
            if on_stage:
                on_stage(stage, "ok")
        else:
            rlog.status = "ok"
    finally:
        rlog.finished_at = datetime.now(UTC).isoformat()
        rlog.usage = llm.usage.to_dict(settings.llm.model)
        run.write_json("run_log", rlog.to_dict())
        lock.release()
    return rlog


def _default_runners(settings: Settings, env: Env, run: RunFolder, llm: LLM, **opts: Any
                     ) -> dict[str, Callable[[], Any]]:
    from pulse.clean.runner import run_clean
    from pulse.compose.runner import run_compose
    from pulse.ingest.runner import run_ingest
    from pulse.select.runner import run_select
    from pulse.theme.runner import run_theme

    return {
        "ingest": lambda: run_ingest(settings, run, from_csv=opts["from_csv"]),
        "clean": lambda: run_clean(settings, run),
        "theme": lambda: run_theme(settings, run, env.data_dir, llm,
                                   rediscover=opts["rediscover"],
                                   check_agreement=opts["check_agreement"]),
        "select": lambda: run_select(settings, run, llm),
        "compose": lambda: run_compose(settings, run, llm, deliver_empty=opts["deliver_empty"]),
    }
