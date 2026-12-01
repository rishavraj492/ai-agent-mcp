"""The saved taxonomy (data/taxonomy.json) and when to re-discover it (EC-THM-09)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from pulse.models import Taxonomy
from pulse.runs import atomic_write_text


def taxonomy_path(data_dir: Path) -> Path:
    return Path(data_dir) / "taxonomy.json"


def load_taxonomy(data_dir: Path) -> Taxonomy | None:
    p = taxonomy_path(data_dir)
    if not p.is_file():
        return None
    try:
        return Taxonomy.model_validate_json(p.read_text(encoding="utf-8"))
    except ValueError:
        return None  # corrupt file: treat as missing and re-discover


def save_taxonomy(data_dir: Path, taxonomy: Taxonomy) -> Path:
    p = taxonomy_path(data_dir)
    atomic_write_text(p, taxonomy.model_dump_json(indent=2) + "\n")
    return p


def rediscovery_reason(
    taxonomy: Taxonomy | None,
    *,
    force: bool,
    max_age_weeks: int,
    now: datetime | None = None,
) -> str | None:
    """Why the taxonomy must be (re)built before classifying, or None to reuse it.
    The "too much in other" check happens after classification (see runner)."""
    if force:
        return "--rediscover requested"
    if taxonomy is None:
        return "no saved taxonomy"
    now = now or datetime.now(UTC)
    if now - taxonomy.created_at > timedelta(weeks=max_age_weeks):
        return f"taxonomy older than {max_age_weeks} weeks"
    return None
