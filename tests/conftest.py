from pathlib import Path

import pytest
import yaml


@pytest.fixture
def write_settings(tmp_path: Path):
    """Write a settings.yaml with the given overrides and return its path."""

    def _write(data: dict) -> Path:
        p = tmp_path / "settings.yaml"
        p.write_text(yaml.safe_dump(data), encoding="utf-8")
        return p

    return _write


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Never touch the real data/ folder or a real .env during tests."""
    d = tmp_path / "data"
    monkeypatch.setenv("PULSE_DATA_DIR", str(d))
    for var in ("APPSTORE_APP_ID", "PULSE_EMAIL_TO", "PULSE_ALLOWED_RECIPIENTS", "PULSE_DOC_ID"):
        monkeypatch.setenv(var, "")
    return d
