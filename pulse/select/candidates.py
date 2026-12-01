"""Quote candidates: verbatim spans of a review's text_clean, with exclusion rules.

A candidate is (review idx, start, end) into `text_clean`, so a quote is always an
exact slice of what the user wrote (after cleaning) — never model-written text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pulse.clean.filters import latin_letter_share
from pulse.clean.pii import find_pii, has_redaction
from pulse.models import LabeledReview
from pulse.theme.common import TOPIC_WORDS

PROFANITY = re.compile(
    r"(?i)\b(?:fuck\w*|shit\w*|bitch\w*|bastard\w*|asshole\w*|dick|cunt|chutiya\w*|madarchod"
    r"|bhenchod|behenchod|bsdk|mc|bc|harami|gandu|randi|saala|saale|kutte|kamine)\b"
)
# Buy/sell calls, price targets and predictions read like advice in a company pulse (EC-SEL-08).
STOCK_TIP = re.compile(
    # "buy IRCTC", "sell TATAMOTORS now": the ticker must be written in capitals.
    # Flags are scoped per part, because only the ticker must be case-sensitive.
    r"(?i:\b(?:buy|sell|accumulate)\s+)[A-Z][A-Z&]{2,}\b(?!\s*(?i:charges?|price)\b)"
    r"|(?i:\b(?:buy|sell|accumulate)\s+(?:\w+\s+){1,2}(?:now|today|above|below)\b)"
    r"|(?i:\btarget\s*(?:price)?\s*(?:of|is|:)?\s*₹?\s*\d)"
    r"|(?i:\b(?:will|going to)\s+(?:go|reach|hit|cross|double)\s+(?:up|down|\d))"
    r"|(?i:\b(?:multibagger|sure ?shot|guaranteed return))"
)
INJECTION = re.compile(
    r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)?\s*"
    r"(?:instructions|rules|prompt)|\bsystem prompt\b|\byou are (?:an? |the )?(?:ai|assistant|"
    r"language model)\b"
)
# Sentences: text up to and including . ! ? (or the end), skipping leading spaces.
SENTENCE = re.compile(r"[^.!?]+(?:[.!?]+|$)")


@dataclass(frozen=True)
class Candidate:
    review: LabeledReview
    start: int
    end: int

    @property
    def text(self) -> str:
        return self.review.text_clean[self.start : self.end]

    @property
    def words(self) -> int:
        return len(self.text.split())


def exclusion_reason(text: str) -> str | None:
    """Why this text may never be quoted, or None if it may."""
    if has_redaction(text):
        return "redacted"
    if find_pii(text):
        return "pii"
    if PROFANITY.search(text):
        return "profanity"
    if STOCK_TIP.search(text):
        return "stock_tip"
    if INJECTION.search(text):
        return "injection"
    if latin_letter_share(text) < 0.9:
        return "non_english_script"
    return None


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for m in SENTENCE.finditer(text):
        s, e = m.span()
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            spans.append((s, e))
    return spans


def spans_for(review: LabeledReview, min_words: int, max_words: int,
              max_sentences: int) -> list[tuple[int, int]]:
    """The whole review if it fits, else runs of 1..max_sentences consecutive sentences
    that fit (EC-SEL-03: sentence-level excerpts of long reviews)."""
    text = review.text_clean
    n = len(text.split())
    if min_words <= n <= max_words:
        return [(0, len(text))]
    if n < min_words:
        return []
    sents = _sentence_spans(text)
    out = []
    for i in range(len(sents)):
        for j in range(i, min(i + max_sentences, len(sents))):
            s, e = sents[i][0], sents[j][1]
            w = len(text[s:e].split())
            if w > max_words:
                break
            if w >= min_words:
                out.append((s, e))
    return out


def candidates_for_theme(
    reviews: list[LabeledReview],
    theme_id: str,
    *,
    negative_theme: bool,
    min_words: int,
    max_words: int,
    max_sentences: int,
    match_sentiment: bool = True,
) -> tuple[list[Candidate], dict[str, int]]:
    """Every quotable span of every review labelled with this theme, plus counts of why
    spans were excluded. With match_sentiment, only reviews whose sentiment matches the
    theme's overall tone (so the quote sounds like the theme)."""
    excluded: dict[str, int] = {}
    out: list[Candidate] = []
    want = "neg" if negative_theme else "pos"
    for r in reviews:
        if r.theme_id != theme_id or (match_sentiment and r.sentiment != want):
            continue
        for s, e in spans_for(r, min_words, max_words, max_sentences):
            reason = exclusion_reason(r.text_clean[s:e])
            if reason:
                excluded[reason] = excluded.get(reason, 0) + 1
                continue
            out.append(Candidate(r, s, e))
    return out, excluded


def specificity(c: Candidate) -> float:
    """Concrete quotes name a feature or action and often a number (days, ₹, times)."""
    text = c.text
    topics = len(TOPIC_WORDS.findall(text))
    digits = 1 if re.search(r"\d", text) else 0
    length_penalty = abs(c.words - 20) / 20
    return topics * 2 + digits - length_penalty


def shortlist(cands: list[Candidate], size: int) -> list[Candidate]:
    """Best span per review, best reviews first."""
    best: dict[int, Candidate] = {}
    for c in cands:
        cur = best.get(c.review.idx)
        if cur is None or specificity(c) > specificity(cur):
            best[c.review.idx] = c
    ranked = sorted(best.values(), key=lambda c: (-specificity(c), c.review.idx))
    return ranked[:size]


def snap_to_words(text: str, start: int, end: int) -> tuple[int, int]:
    """Widen a span so it never cuts a word in half (EC-SEL-02)."""
    while start > 0 and text[start - 1].isalnum() and text[start].isalnum():
        start -= 1
    while end < len(text) and text[end - 1].isalnum() and text[end].isalnum():
        end += 1
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end
