from datetime import date

import pytest

from pulse.models import Theme
from pulse.runs import RunFolder, run_id_for


@pytest.mark.parametrize(
    "day,expected",
    [
        (date(2026, 12, 1), "2026-W49"),
        (date(2026, 12, 31), "2026-W53"),  # 2026 has 53 ISO weeks
        (date(2027, 1, 1), "2026-W53"),  # still ISO week 53 of 2026
        (date(2027, 1, 4), "2027-W01"),
    ],
)
def test_EC_ORC_04_iso_week_run_id(day, expected):
    assert run_id_for(day) == expected


def test_jsonl_round_trip(tmp_path):
    run = RunFolder(tmp_path, "2026-W49").ensure()
    items = [Theme(id="a", label="A"), Theme(id="b", label="B")]
    run.write_jsonl("labeled", items)
    assert run.read_jsonl("labeled", Theme) == items


def test_json_round_trip_with_model(tmp_path):
    run = RunFolder(tmp_path, "2026-W49")
    run.write_json("selection", Theme(id="a", label="A", share=0.5))
    assert run.read_json("selection", Theme).share == 0.5


def test_EC_ORC_02_atomic_write_leaves_no_temp_files(tmp_path):
    run = RunFolder(tmp_path, "2026-W49")
    run.write_text("pulse", "# hello\n")
    run.write_text("pulse", "# hello again\n")
    assert run.read_text("pulse") == "# hello again\n"
    assert [p.name for p in run.root.iterdir()] == ["pulse.md"]


def test_unknown_stage_raises(tmp_path):
    with pytest.raises(KeyError):
        RunFolder(tmp_path, "x").path("nope")
