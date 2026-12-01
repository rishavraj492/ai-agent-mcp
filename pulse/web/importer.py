"""Import a week's results into the hosted server (Railway), or send them from here.

Only the cleaned, PII-scrubbed outputs are accepted — never raw_reviews.jsonl — and
every review text is checked for personal data again before anything is written.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from pulse.clean.pii import find_pii
from pulse.models import CleanReview, LabeledReview, Taxonomy
from pulse.runs import STAGE_FILES, RunFolder, atomic_write_text

# Published path -> how to validate it. Anything else is refused.
ALLOWED = {
    "ingest_summary.json": "json",
    "clean_summary.json": "json",
    "clean_reviews.jsonl": "clean",
    "labeled_reviews.jsonl": "labeled",
    "themes.json": "json",
    "theme_spotcheck.md": "text",
    "selection.json": "json",
    "quote_candidates.md": "text",
    "pulse.md": "text",
    "validation.json": "json",
    "run_log.json": "json",
}
MAX_BYTES = 25 * 1024 * 1024


class ImportError_(ValueError):  # noqa: N801 - avoid shadowing the builtin
    pass


class ImportBody(BaseModel):
    files: dict[str, str]
    taxonomy: str | None = None


def validate_files(files: dict[str, str], taxonomy: str | None) -> None:
    unknown = sorted(set(files) - set(ALLOWED))
    if unknown:
        raise ImportError_(f"not accepted: {unknown} (raw reviews are never uploaded)")
    size = sum(len(v.encode()) for v in files.values()) + len((taxonomy or "").encode())
    if size > MAX_BYTES:
        raise ImportError_(f"upload too large ({size // 1024} KB)")
    for name, content in files.items():
        kind = ALLOWED[name]
        try:
            if kind == "json":
                json.loads(content)
            elif kind in ("clean", "labeled"):
                model = CleanReview if kind == "clean" else LabeledReview
                for line in content.splitlines():
                    if not line.strip():
                        continue
                    review = model.model_validate_json(line)
                    if find_pii(review.text_clean):
                        raise ImportError_(f"{name}: a review still contains personal data")
        except ImportError_:
            raise
        except ValueError as e:
            raise ImportError_(f"{name} is not valid: {str(e)[:120]}") from e
    if taxonomy is not None:
        try:
            Taxonomy.model_validate_json(taxonomy)
        except ValueError as e:
            raise ImportError_(f"taxonomy.json is not valid: {str(e)[:120]}") from e


def write_import(data_dir: Path, run_id: str, body: ImportBody) -> dict[str, Any]:
    validate_files(body.files, body.taxonomy)
    run = RunFolder(data_dir, run_id).ensure()
    if (run.root / ".lock").exists():
        raise ImportError_("a run for this week is in progress; try again when it finishes")
    for name, content in body.files.items():
        atomic_write_text(run.root / name, content)
    if body.taxonomy is not None:
        atomic_write_text(Path(data_dir) / "taxonomy.json", body.taxonomy)
    return {"run_id": run_id, "files": sorted(body.files), "taxonomy": body.taxonomy is not None}


# ------------------------------------------------------------------ client side
def collect(data_dir: Path, run_id: str) -> ImportBody:
    run = RunFolder(data_dir, run_id)
    if not run.root.is_dir():
        raise ImportError_(f"no local run {run_id}")
    files = {name: (run.root / name).read_text(encoding="utf-8")
             for name in ALLOWED if (run.root / name).is_file()}
    if "pulse.md" not in files and "themes.json" not in files:
        raise ImportError_("nothing to publish yet — run the pipeline first")
    tax = Path(data_dir) / "taxonomy.json"
    return ImportBody(files=files,
                      taxonomy=tax.read_text(encoding="utf-8") if tax.is_file() else None)


def publish(base_url: str, token: str, run_id: str, body: ImportBody,
            http: httpx.Client | None = None) -> dict[str, Any]:
    client = http or httpx.Client(timeout=120)
    r = client.post(f"{base_url.rstrip('/')}/api/admin/import/{run_id}",
                    headers={"Authorization": f"Bearer {token}"}, json=body.model_dump())
    try:
        data = r.json()
    except ValueError:
        data = {"detail": r.text[:200]}
    if r.status_code != 200:
        raise ImportError_(f"HTTP {r.status_code}: {data.get('detail', data)}")
    return data


def admin_token_from_env() -> str:
    token = os.getenv("PULSE_ADMIN_TOKEN", "").strip()
    if not token:
        raise ImportError_("PULSE_ADMIN_TOKEN is not set in .env (use the same value as on "
                           "Railway)")
    return token


assert set(ALLOWED) <= set(STAGE_FILES.values())  # keep in step with the stage files
