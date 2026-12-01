"""Pipeline orchestrator tests with stand-in stage runners (no network, no LLM)."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from pulse.config import Env, Settings
from pulse.llm import Usage
from pulse.pipeline import STAGES, PipelineError, RunLock, RunLocked, run_pipeline
from pulse.runs import RunFolder


class NoLLM:
    def __init__(self):
        self.usage = Usage()


def runners(calls, fail=None):
    def make(stage):
        def run():
            calls.append(stage)
            if stage == fail:
                raise RuntimeError(f"{stage} broke")
            return SimpleNamespace(
                summary={"total_reviews": 10, "clean_reviews": 8, "redacted_reviews": 1},
                themes=SimpleNamespace(themes=[1, 2], other_share=0.1),
                discovered_because=None,
                selection=SimpleNamespace(top_themes=[SimpleNamespace(id="a")], quotes=[1]),
                attempts=1, empty=False, checks=[])
        return run
    return {s: make(s) for s in STAGES}


def go(tmp_path, **kw):
    env = Env(data_dir=tmp_path)
    kw.setdefault("stage_runners", runners(kw.pop("calls", [])))
    return run_pipeline(Settings(), env, run_id="2026-W49", llm=NoLLM(), **kw)


def test_runs_all_stages_and_writes_log_and_snapshot(tmp_path):
    calls = []
    rlog = go(tmp_path, stage_runners=runners(calls))
    assert calls == STAGES and rlog.status == "ok"
    run = RunFolder(tmp_path, "2026-W49")
    saved = run.read_json("run_log")
    assert saved["status"] == "ok" and [s["stage"] for s in saved["stages"]] == STAGES
    assert saved["stages"][0]["detail"] == {"reviews": 10}
    assert (run.root / "config.snapshot.yaml").is_file()
    assert not (run.root / ".lock").exists()          # released


def test_from_and_to_stage(tmp_path):
    calls = []
    rlog = go(tmp_path, stage_runners=runners(calls), from_stage="theme", to_stage="select")
    assert calls == ["theme", "select"]
    assert [s.status for s in rlog.stages] == ["skipped", "skipped", "ok", "ok", "skipped"]


def test_bad_stage_order_rejected(tmp_path):
    with pytest.raises(PipelineError):
        go(tmp_path, from_stage="compose", to_stage="ingest")


def test_failure_stops_and_is_recorded(tmp_path):
    calls = []
    rlog = go(tmp_path, stage_runners=runners(calls, fail="theme"))
    assert calls == ["ingest", "clean", "theme"] and rlog.status == "failed"
    failed = rlog.stages[-1]
    assert failed.stage == "theme" and "theme broke" in failed.error
    assert not (tmp_path / "runs" / "2026-W49" / ".lock").exists()


def test_EC_ORC_01_second_run_is_refused(tmp_path):
    run = RunFolder(tmp_path, "2026-W49").ensure()
    RunLock(run, 2).acquire()
    with pytest.raises(RunLocked, match="already in progress"):
        go(tmp_path)


def test_stale_lock_is_replaced(tmp_path):
    run = RunFolder(tmp_path, "2026-W49").ensure()
    old = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
    (run.root / ".lock").write_text(json.dumps({"pid": 1, "started_at": old}), encoding="utf-8")
    assert go(tmp_path).status == "ok"


def test_on_stage_callback(tmp_path):
    events = []
    go(tmp_path, to_stage="clean", on_stage=lambda s, st: events.append((s, st)))
    assert events == [("ingest", "running"), ("ingest", "ok"),
                      ("clean", "running"), ("clean", "ok")]
