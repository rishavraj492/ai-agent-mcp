from typer.testing import CliRunner

from pulse.cli import app

runner = CliRunner()

COMMANDS = [
    "ingest", "clean", "theme", "select", "compose", "deliver", "check-mcp", "run", "config",
]


def test_help_lists_all_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in COMMANDS:
        assert cmd in result.output


def test_run_rejects_bad_stage_order():
    result = runner.invoke(app, ["--run-id", "2026-W49", "run", "--from-stage", "compose",
                                 "--to-stage", "ingest"])
    assert result.exit_code == 1


def test_config_command_prints_settings():
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0
    assert "com.nextbillion.groww" in result.output


def test_invalid_config_exits_1(write_settings):
    bad = write_settings({"window_weeks": 20})
    result = runner.invoke(app, ["--config", str(bad), "config"])
    assert result.exit_code == 1
