"""Background pipeline job for the admin trigger (Railway cron -> POST /api/admin/run)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass
class JobState:
    running: bool = False
    run_id: str | None = None
    stage: str | None = None
    status: str = "idle"          # idle | running | ok | failed
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None


class JobManager:
    def __init__(self) -> None:
        self.state = JobState()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return asdict(self.state)

    def start(self, run_id: str, work: Callable[[Callable[[str, str], None]], Any]) -> bool:
        """Start `work(on_stage)` in a thread. False if a job is already running."""
        with self.lock:
            if self.state.running:
                return False
            self.state = JobState(running=True, run_id=run_id, status="running",
                                  started_at=datetime.now(UTC).isoformat())

        def on_stage(stage: str, status: str) -> None:
            with self.lock:
                self.state.stage = stage

        def target() -> None:
            status, error = "failed", None
            try:
                result = work(on_stage)
                status = getattr(result, "status", "ok")
                failed = [s for s in getattr(result, "stages", []) if s.status == "failed"]
                if failed:
                    error = f"{failed[0].stage}: {failed[0].error}"
            except Exception as e:  # noqa: BLE001 - surface any failure in the status
                error = f"{type(e).__name__}: {e}"[:500]
            with self.lock:
                self.state.running = False
                self.state.status = status
                self.state.error = error
                self.state.finished_at = datetime.now(UTC).isoformat()

        self.thread = threading.Thread(target=target, name="pulse-pipeline", daemon=True)
        self.thread.start()
        return True
