"""Shared helpers for theming: prompt loading, review formatting, generic-praise rule."""

from __future__ import annotations

import html
import re
from pathlib import Path

from pulse.config import PROJECT_ROOT
from pulse.models import CleanReview, Taxonomy

PROMPTS_DIR = PROJECT_ROOT / "prompts"

SEED_TAXONOMY = """\
- Trading experience & charts: charts, live prices, order types, stop-loss/GTT, F&O screens, \
order execution
- App reliability & login: crashes, slowness, freezes after updates, login/OTP, server errors
- Charges & brokerage: brokerage, F&O charges, DP/AMC, delayed-payment and hidden charges
- Money movement & onboarding: add money, withdrawals, UPI, refunds, US-stock deposits, KYC, \
account opening
- Customer support: response time, tickets, calls, unresolved issues
- Candidates if large enough: Mutual funds & SIP; IPO; Ease of use & feature requests"""

# Words that make a short positive review specific (so it is not "general praise").
TOPIC_WORDS = re.compile(
    r"(?i)\b(?:but|however|except|charge|charges|brokerage|fee|fees|chart|charts|order|orders|"
    r"crash|slow|lag|bug|login|otp|withdraw\w*|payment|upi|kyc|support|customer care|sip|"
    r"mutual funds?|ipo|f&o|fno|option|options|refund|deposit|update|feature|please|pls|issue|"
    r"problem|error|interface|ui|stock ?sip|intraday|gtt|stop ?loss|mtf|us stocks?)\b"
)


def load_prompt(name: str, **values: str) -> str:
    text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    leftover = re.findall(r"\{\{(\w+)\}\}", text)
    if leftover:
        raise KeyError(f"prompt {name} has unfilled placeholders: {leftover}")
    return text


def is_generic_praise(review: CleanReview, max_words: int) -> bool:
    """Short 4-5 star review with no topic word, e.g. "very good app for beginners"."""
    return (
        review.rating >= 4
        and len(review.text_clean.split()) <= max_words
        and not TOPIC_WORDS.search(review.text_clean)
    )


def format_review(review: CleanReview, max_chars: int | None = None) -> str:
    # Escaped so review text can't close the tag or inject markup (EC-THM-14).
    text = review.text_clean
    if max_chars and len(text) > max_chars:
        text = text[: max_chars - 3].rsplit(" ", 1)[0] + "..."
    return f'<r id="{review.idx}" stars="{review.rating}">{html.escape(text)}</r>'


def format_reviews(reviews: list[CleanReview], max_chars: int | None = None) -> str:
    return "\n".join(format_review(r, max_chars) for r in reviews)


def format_taxonomy(taxonomy: Taxonomy) -> str:
    lines = []
    for t in taxonomy.themes:
        lines.append(f"- `{t.id}`: **{t.label}**: {t.description}")
        if t.includes:
            lines.append(f"  - includes: {'; '.join(t.includes)}")
        if t.excludes:
            lines.append(f"  - excludes: {'; '.join(t.excludes)}")
    return "\n".join(lines)


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug or "theme"


def ensure_dir(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
