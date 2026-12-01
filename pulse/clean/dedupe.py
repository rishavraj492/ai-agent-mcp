"""Near-duplicate removal by normalized text (copy-paste spam, cross-source duplicates)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable
from typing import TypeVar

T = TypeVar("T")

_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def text_key(text: str) -> str:
    """Case, punctuation and spacing are ignored (EC-CLN-09)."""
    norm = _NON_ALNUM.sub(" ", text.lower()).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def dedupe_by_text(items: Iterable[T], text_of: Callable[[T], str]) -> tuple[list[T], int]:
    """Keep the first occurrence of each normalized text. Input is newest-first, so the
    newest copy is kept. Returns (kept, removed count) (EC-CLN-08, EC-ING-19)."""
    seen: set[str] = set()
    kept: list[T] = []
    removed = 0
    for item in items:
        key = text_key(text_of(item))
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        kept.append(item)
    return kept, removed
