"""Review filters: minimum length and language (English only)."""

from __future__ import annotations

import re

from langdetect import DetectorFactory, LangDetectException, detect_langs

from pulse.clean.lexicon import (
    ENGLISH_SHARE_TO_KEEP,
    ENGLISH_SHARE_WITH_ONE_MARKER,
    ENGLISH_WORDS,
    HINGLISH_MARKERS,
)
from pulse.clean.normalize import word_count

DetectorFactory.seed = 0  # langdetect is random by default; make results repeatable

_WORD_RE = re.compile(r"[a-z]+")


def latin_letter_share(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for ch in letters if ch.isascii()) / len(letters)


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def english_word_share(text: str) -> float:
    words = _words(text)
    return sum(w in ENGLISH_WORDS for w in words) / len(words) if words else 0.0


def has_hinglish(text: str) -> bool:
    """Two or more Hindi-only words, or one in a review that isn't mostly English."""
    markers = sum(w in HINGLISH_MARKERS for w in _words(text))
    if markers >= 2:
        return True
    return markers == 1 and english_word_share(text) < ENGLISH_SHARE_WITH_ONE_MARKER


def detect_language(text: str) -> tuple[str, float]:
    """Return (language code, probability).

    1. Non-Latin script (e.g. Devanagari) -> "non-latin".
    2. Hindi-only words ("hai", "nahi", "acha") -> "hinglish" (see has_hinglish).
    3. Mostly common English words -> "en" (langdetect mislabels short English).
    4. Otherwise langdetect decides.
    """
    if latin_letter_share(text) < 0.8:
        return "non-latin", 1.0
    if has_hinglish(text):
        return "hinglish", 1.0
    share = english_word_share(text)
    if share >= ENGLISH_SHARE_TO_KEEP:
        return "en", share
    try:
        best = detect_langs(text)[0]
    except LangDetectException:
        return "unknown", 0.0
    return best.lang, best.prob


def language_ok(text: str, allowed: list[str], min_confidence: float) -> tuple[bool, str]:
    """Keep only allowed languages (English by default). Hindi, Hinglish written in
    Latin script and other languages are dropped."""
    lang, prob = detect_language(text)
    return (lang in allowed and prob >= min_confidence), lang


def long_enough(text: str, min_words: int) -> bool:
    return word_count(text) >= min_words
