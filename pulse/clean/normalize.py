"""Text normalization: HTML entities, Unicode NFC, invisible characters, emojis, whitespace."""

from __future__ import annotations

import html
import re
import unicodedata

# Emoji and pictograph ranges. ₹ (U+20B9) and ordinary punctuation are untouched.
EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"  # emoticons, symbols & pictographs, transport, flags, supplemental
    "\U0001FB00-\U0001FBFF"  # symbols for legacy computing
    "\U000E0020-\U000E007F"  # tag characters (flag sequences)
    "⌀-⏿"          # misc technical (⌚ ⏰ ⏳)
    "①-⓿"          # enclosed alphanumerics (Ⓜ)
    "■-◿"          # geometric shapes (▶ ◀)
    "☀-➿"          # misc symbols & dingbats (☺ ★ ✔ ❤)
    "⤀-⥿"          # supplemental arrows (⤴)
    "⬀-⯿"          # misc symbols & arrows (⭐ ⬆)
    "〰〽㊗㊙"
    "⃣"                 # combining keycap
    "︎️"           # variation selectors
    "‍"                 # zero-width joiner (joins emoji sequences)
    "]+",
    flags=re.UNICODE,
)

# Zero-width spaces, direction marks, BOM and other invisible formatting characters.
INVISIBLE_RE = re.compile("[​‌‎‏‪-‮⁠-⁤﻿­]")
WHITESPACE_RE = re.compile(r"\s+")


def strip_emojis(text: str) -> str:
    return EMOJI_RE.sub(" ", text)


def normalize(text: str | None, *, remove_emojis: bool = True) -> str:
    """Return cleaned text. Visible wording is kept as written (no spelling or case
    fixes), so quotes taken from it stay verbatim (EC-CLN-07)."""
    if not text:
        return ""
    t = html.unescape(text)                     # &amp; -> &  (EC-CLN-10)
    t = unicodedata.normalize("NFC", t)
    t = INVISIBLE_RE.sub("", t)                 # EC-CLN-06
    if remove_emojis:
        t = strip_emojis(t)
    # Remaining control characters (keep normal whitespace; collapsed below).
    t = "".join(ch for ch in t if ch in "\t\n\r" or unicodedata.category(ch)[0] != "C")
    return WHITESPACE_RE.sub(" ", t).strip()


def word_count(text: str) -> int:
    """Words = whitespace-separated tokens containing at least one letter or digit."""
    return sum(1 for tok in text.split() if any(ch.isalnum() for ch in tok))
