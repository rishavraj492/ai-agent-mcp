"""Import reviews from a CSV export (Play Console export or a hand-made file).

Only the mapped columns are read; every other column (reviewer name, device,
email, links...) is ignored and never copied forward (EC-ING-17).
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import UTC, datetime
from pathlib import Path

from pulse.ingest.base import SourceError, SourceStats, Window, build_review
from pulse.models import RawReview

# Accepted header names per field, normalized (lower case, alphanumerics only), first match wins.
ALIASES: dict[str, list[str]] = {
    "rating": ["starrating", "rating", "score", "stars"],
    "text": ["reviewtext", "text", "content", "review", "body"],
    "title": ["reviewtitle", "title"],
    "date": [
        "reviewlastupdatedateandtime", "reviewsubmitdateandtime", "date", "at", "updated",
        "reviewdate", "timestamp",
    ],
    "millis": ["reviewlastupdatemillissinceepoch", "reviewsubmitmillissinceepoch"],
    "version": ["appversionname", "appversion", "version", "reviewcreatedversion"],
    "id": ["reviewid", "id"],
}

DATE_FORMATS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d/%m/%Y %H:%M", "%d/%m/%Y"]


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def _decode(raw: bytes) -> str:
    # Play Console exports are UTF-16; most other tools write UTF-8, sometimes with a BOM.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")  # EC-ING-16


def _parse_date(value: str | None, millis: str | None) -> datetime | None:
    if millis and millis.strip().isdigit():
        return datetime.fromtimestamp(int(millis.strip()) / 1000, tz=UTC)
    if not value or not value.strip():
        return None
    v = value.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    return None


def _column_map(headers: list[str]) -> dict[str, str]:
    normalized = {_norm(h): h for h in headers if h}
    mapping: dict[str, str] = {}
    for field_name, names in ALIASES.items():
        for n in names:
            if n in normalized:
                mapping[field_name] = normalized[n]
                break
    return mapping


def read_csv(path: Path | str, window: Window) -> tuple[list[RawReview], SourceStats]:
    path = Path(path)
    stats = SourceStats(source="csv")
    if not path.is_file():
        raise SourceError(f"CSV not found: {path}")
    text = _decode(path.read_bytes())

    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text, newline=""), dialect=dialect)
    headers = reader.fieldnames or []
    cols = _column_map(headers)
    missing = [f for f in ("rating", "text") if f not in cols]
    if "date" not in cols and "millis" not in cols:
        missing.append("date")
    if missing:
        raise SourceError(f"CSV is missing required column(s) {missing}; found {headers}")
    stats.extra["columns_used"] = sorted(cols.values())
    stats.extra["columns_ignored"] = len(headers) - len(cols)

    out: list[RawReview] = []
    for row in reader:
        when = _parse_date(row.get(cols.get("date", "")), row.get(cols.get("millis", "")))
        if when is None:
            stats.fetched += 1
            stats.invalid_record += 1
            continue
        body = row.get(cols["text"]) or ""
        review_id = row.get(cols["id"]) if "id" in cols else None
        if not review_id:
            review_id = hashlib.sha1(f"{when.isoformat()}|{body}".encode()).hexdigest()[:16]
        review = build_review(
            stats,
            window,
            source="csv",
            review_id=review_id,
            rating=row.get(cols["rating"]),
            title=row.get(cols["title"]) if "title" in cols else None,
            text=body,
            when=when,
            app_version=row.get(cols["version"]) if "version" in cols else None,
        )
        if review:
            out.append(review)
    return out, stats
