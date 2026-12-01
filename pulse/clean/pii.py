"""PII scrubbing (architecture §4.2, edge-cases §3).

`scrub(text)` replaces personal data with tokens such as `[phone]`.
`find_pii(text)` reports what the scrubber would still catch; it is reused by
the final-output gate in Phase 5. Rules run in order, so earlier, more specific
rules (URLs, emails) win over later, broader ones (long digit runs).

Matched text is never logged; only rule names and counts leave this module.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

TOKENS = ("[email]", "[phone]", "[id]", "[account]", "[ref]", "[name]", "[handle]", "[link]",
          "[location]")
TOKEN_RE = re.compile(r"\[(?:" + "|".join(t[1:-1] for t in TOKENS) + r")\]")

# Capitalized words that follow "I am" / "this is" / "agent" but are not names.
NOT_NAMES = {
    w.lower() for w in """
    A An The This That It Its I Im Me My We Our You Your He She They Not No Yes Very Really
    Totally Just Still Also So Too Quite Extremely Highly Fully Completely Using Facing
    Unable Trying Getting Going Being Writing Sharing Giving Asking Waiting Happy Sad
    Satisfied Disappointed Frustrated Angry Upset Fed Done Here There New Old Long Regular
    Daily Frequent Investor Trader User Customer Beginner Student Retired Senior Mutual Fund
    Stock Stocks Market Groww Zerodha Upstox Angel Paytm Kite App Application Support Team
    Customer Care Service From In On At For With Since After Before Good Bad Worst Best
    Great Nice Poor Excellent Sorry Thanks Thank Please Hello Hi Dear Sir Madam Mam Bro
    Brother Ji Bhai Indian India Android Ios Iphone Samsung Google Play Store Upi Kyc Sip
    Ipo Nse Bse Sebi Fno Demat Rude Helpful Useless Unhelpful Was Is Are Were Has Had Did
    Does Will Would Can Could Should Kept Took Told Said Asked Never Always Again Even Only
    First Last Every Each Some Any All
    """.split()
}

INDIAN_CITIES = {
    c.lower() for c in """
    Mumbai Delhi Bengaluru Bangalore Hyderabad Ahmedabad Chennai Kolkata Pune Jaipur Surat
    Lucknow Kanpur Nagpur Indore Thane Bhopal Visakhapatnam Patna Vadodara Ghaziabad
    Ludhiana Agra Nashik Faridabad Meerut Rajkot Varanasi Srinagar Aurangabad Dhanbad
    Amritsar Allahabad Prayagraj Ranchi Howrah Coimbatore Jabalpur Gwalior Vijayawada
    Jodhpur Madurai Raipur Kota Guwahati Chandigarh Noida Gurgaon Gurugram Mysore Mysuru
    Kochi Trivandrum Bhubaneswar Dehradun
    """.split()
}

CURRENCY_BEFORE = re.compile(r"(?:₹|rs\.?|inr|rupees?)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class PiiMatch:
    kind: str
    start: int
    end: int


@dataclass(frozen=True)
class Rule:
    kind: str
    token: str
    pattern: re.Pattern
    group: str | int = 0  # which part of the match is replaced
    accept: Callable[[re.Match, str], bool] | None = None


def _not_amount(m: re.Match, text: str) -> bool:
    return not CURRENCY_BEFORE.search(text[max(0, m.start() - 8): m.start()])


def _looks_like_name(words: list[str], m: re.Match, text: str) -> bool:
    if any(w.lower() in NOT_NAMES or w.lower().endswith("ing") for w in words):
        return False
    # A longer run of Capitalized Words is title-case writing, not a name.
    return not re.match(r"\s+[A-Z][a-z]", text[m.end("n"):])


def _self_name_ok(m: re.Match, text: str) -> bool:
    words = m.group("n").split()
    if not _looks_like_name(words, m, text):
        return False
    if m.group("p").lower().startswith("my name"):
        return True
    # "I am X Y" / "this is X Y": need a first and last name.
    return len(words) >= 2


def _single_name_ok(m: re.Match, text: str) -> bool:
    return _looks_like_name([m.group("n")], m, text)


def _city_ok(m: re.Match, _text: str) -> bool:
    return m.group("city").lower() in INDIAN_CITIES


QUANTITY_RE = re.compile(
    r"(?i)^(?:\d+(?:rs|rupees?|inr|k|lakhs?|lacs?|crores?|cr|days?|hrs?|hours?|mins?|minutes?"
    r"|times|months?|years?|yrs?|weeks?|th|st|nd|rd|gb|mb)|(?:rs|inr)\d+)$"
)


# F&O contract symbols such as NIFTY25000CE or BANKNIFTY24DECFUT are market content, not PII.
OPTION_RE = re.compile(r"(?i)^(?:[a-z]*nifty|sensex|bankex)\w*$|^[a-z]+\d+[a-z]*(?:ce|pe|fut)$")


def _not_quantity(m: re.Match, _text: str) -> bool:
    return not QUANTITY_RE.match(m.group(0))


def _code_ok(m: re.Match, text: str) -> bool:
    """Unlabelled letter+digit runs: real ticket/client codes carry several digits;
    "2working", "300strike" or "advertisemen5" are typos, not identifiers."""
    v = m.group(0)
    return (sum(ch.isdigit() for ch in v) >= 4 and not OPTION_RE.match(v)
            and _not_quantity(m, text))


def _ref_ok(m: re.Match, text: str) -> bool:
    """A labelled reference value. Pure numbers count only with an explicit label
    ("order id 12345", "ticket #12345"), so "transaction 50000 failed" (an amount) is left
    alone; long unlabelled numbers are caught later by the account rule."""
    v = m.group("v")
    if not any(ch.isdigit() for ch in v):
        return False
    if any(ch.isalpha() for ch in v):
        return not QUANTITY_RE.match(v)
    return bool(m.group("l") or m.group("s"))


RULES: list[Rule] = [
    # "abc [at] gmail [dot] com" (EC-PII-13)
    Rule("email", "[email]", re.compile(
        r"(?i)\b[\w.+-]+\s*[\[(]\s*at\s*[\])]\s*[\w-]+\s*[\[(]\s*dot\s*[\])]\s*[a-z]{2,}\b")),
    Rule("email", "[email]", re.compile(r"(?i)\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),  # EC-PII-01
    # URLs and social profile links (EC-PII-12).
    # After the email rules, so "a@gmail.com" stays an email.
    # Bare domains need a lowercase TLD, so a missing space ("app.In this") is not a link.
    Rule("url", "[link]", re.compile(
        r"(?i:\b(?:https?://|www\.)\S+)"
        r"|\b[\w-]+\.(?:com|net|org|io|ly|co\.in)(?:/\S*)?(?![\w.])"
        r"|\b[\w-]+\.in/\S+")),
    # UPI handles: name@okhdfcbank, 98765@ybl (EC-PII-04). Emails are already gone.
    Rule("upi", "[account]", re.compile(r"(?i)\b[\w.-]{2,}@[a-z]{2,}\b")),
    Rule("handle", "[handle]", re.compile(r"(?<![\w\]])@[A-Za-z0-9_.]{3,}")),  # EC-PII-12
    # "ticket #GRW123", "client id 5AB12C", "order no: 12345" (EC-PII-07)
    Rule("ref", "[ref]", re.compile(
        r"(?i)\b(?:client|user|order|ticket|complaint|request|ref(?:erence)?|txn|transaction|utr"
        r"|case|application|folio|account|acct|a/c)\s*(?P<l>id|no\.?|number|num)?\s*"
        r"(?P<s>[:#-])?\s*(?P<v>[A-Z0-9][A-Z0-9-]{4,})\b"), group="v", accept=_ref_ok),
    Rule("pan", "[id]", re.compile(r"(?i)\b[A-Z]{5}\d{4}[A-Z]\b")),               # EC-PII-03
    Rule("ifsc", "[id]", re.compile(r"(?i)\b[A-Z]{4}0[A-Z0-9]{6}\b")),           # EC-PII-10
    # Indian mobile: +91 98765 43210, 09876543210, 98765-43210 (EC-PII-02)
    Rule("phone", "[phone]", re.compile(
        r"(?<!\d)(?<!\d\.)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)(?!\.\d)"),
        accept=_not_amount),
    Rule("aadhaar", "[id]", re.compile(
        r"(?<!\d)(?<!\d\.)[2-9]\d{3}[\s-]\d{4}[\s-]\d{4}(?!\d)(?!\.\d)")),
    # Bank account / demat (16 digits) / other long digit runs (EC-PII-06, EC-PII-11)
    Rule("account", "[account]", re.compile(r"(?<!\d)(?<!\d[.,])\d{9,18}(?!\d)(?![.,]\d)"),
         accept=_not_amount),
    # Mixed letter+digit runs of 8+ with 4+ digits (order / client codes) (EC-PII-07)
    Rule("ref", "[ref]", re.compile(
        r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{8,}\b"),
        accept=_code_ok),
    # Pincode with a "pin" label or after a city name (EC-PII-14)
    Rule("pincode", "[location]", re.compile(
        r"(?i)\bpin\s*(?:code)?\s*[:-]?\s*(?P<n>[1-9]\d{2}\s?\d{3})\b"), group="n"),
    Rule("pincode", "[location]", re.compile(
        r"\b(?P<city>[A-Z][a-z]{2,})[\s,-]+(?P<n>[1-9]\d{2}\s?\d{3})\b"),
        group="n", accept=_city_ok),
    # Self-identification: "my name is X", "I am Rahul Sharma" (EC-PII-08)
    Rule("name", "[name]", re.compile(
        r"(?P<p>(?i:\bmy\s+name\s+is|\bi\s+am|\bi'm|\bthis\s+is))\s+"
        r"(?P<n>[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"), group="n", accept=_self_name_ok),
    # Staff names: "the agent Priya was rude" (EC-PII-09)
    Rule("name", "[name]", re.compile(
        r"(?i:\b(?:agent|executive|representative|rep|advisor|adviser|associate|"
        r"support\s+person|relationship\s+manager)\s+(?:named\s+|called\s+|mr\.?\s+|ms\.?\s+)?)"
        r"(?P<n>[A-Z][a-z]{2,})"), group="n", accept=_single_name_ok),
]


def _spans(rule: Rule, text: str) -> list[tuple[int, int]]:
    out = []
    for m in rule.pattern.finditer(text):
        if rule.accept and not rule.accept(m, text):
            continue
        out.append(m.span(rule.group))
    return out


def find_pii(text: str) -> list[PiiMatch]:
    """Every place a rule matches in `text`. Empty for properly scrubbed text."""
    found: list[PiiMatch] = []
    for rule in RULES:
        found.extend(PiiMatch(rule.kind, s, e) for s, e in _spans(rule, text))
    return sorted(found, key=lambda p: p.start)


def scrub(text: str) -> tuple[str, Counter]:
    """Return (scrubbed text, counts per rule kind)."""
    counts: Counter = Counter()
    for rule in RULES:
        spans = _spans(rule, text)
        if not spans:
            continue
        counts[rule.kind] += len(spans)
        for start, end in reversed(spans):
            text = text[:start] + rule.token + text[end:]
    return text, counts


def has_redaction(text: str) -> bool:
    return bool(TOKEN_RE.search(text))
