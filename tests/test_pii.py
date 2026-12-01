"""PII scrubber table (edge-cases §3). All values are synthetic."""

import pytest

from pulse.clean.pii import find_pii, has_redaction, scrub

# (id, input, must_not_survive, expected token)
SCRUB_CASES = [
    ("EC-PII-01", "mail me at abc.xyz@gmail.com please", "abc.xyz@gmail.com", "[email]"),
    ("EC-PII-01b", "write to First.Last+grw@yahoo.co.in now", "First.Last", "[email]"),
    ("EC-PII-02a", "call me on +91 98765 43210 asap", "98765", "[phone]"),
    ("EC-PII-02b", "my number 09876543210 is linked", "09876543210", "[phone]"),
    ("EC-PII-02c", "number 98765-43210 not working", "98765-43210", "[phone]"),
    ("EC-PII-02d", "contact 9876543210.", "9876543210", "[phone]"),
    ("EC-PII-03", "my PAN ABCDE1234F is verified", "ABCDE1234F", "[id]"),
    ("EC-PII-03b", "pan abcde1234f rejected", "abcde1234f", "[id]"),
    ("EC-PII-04a", "sent to name@okhdfcbank yesterday", "name@okhdfcbank", "[account]"),
    ("EC-PII-04b", "upi 98765@ybl failed", "98765@ybl", "[account]"),
    ("EC-PII-05", "aadhaar 2345 6789 0123 linked", "2345 6789 0123", "[id]"),
    ("EC-PII-06", "acct 123456789012345 frozen", "123456789012345", "[account]"),
    ("EC-PII-07a", "raised ticket #GRW12345678 no reply", "GRW12345678", "[ref]"),
    ("EC-PII-07b", "my client id 5AB12C is blocked", "5AB12C", "[ref]"),
    ("EC-PII-07c", "order no: 12345 not executed", "12345", "[ref]"),
    ("EC-PII-07d", "complaint ID 99887766 still open", "99887766", "[ref]"),
    ("EC-PII-08a", "I am Rahul Sharma and my money is stuck", "Rahul Sharma", "[name]"),
    ("EC-PII-08b", "Hello, my name is Anita and KYC fails", "Anita", "[name]"),
    ("EC-PII-09", "the agent Priya was rude to me", "Priya", "[name]"),
    ("EC-PII-09b", "support executive named Karan hung up", "Karan", "[name]"),
    ("EC-PII-10", "IFSC HDFC0001234 shows invalid", "HDFC0001234", "[id]"),
    ("EC-PII-11", "demat 1208160012345678 not linked", "1208160012345678", "[account]"),
    ("EC-PII-12a", "follow @someuser for tips", "@someuser", "[handle]"),
    ("EC-PII-12b", "see instagram.com/xyz for proof", "instagram.com", "[link]"),
    ("EC-PII-12c", "join https://t.me/scamgroup now", "t.me/scamgroup", "[link]"),
    ("EC-PII-13", "mail abc [at] gmail [dot] com", "gmail", "[email]"),
    ("EC-PII-14a", "Flat 4B, MG Road, Pune 411001 address", "411001", "[location]"),
    ("EC-PII-14b", "my pin code 560001 is wrong", "560001", "[location]"),
    ("EC-PII-20", "write to support@groww.in for help", "support@groww.in", "[email]"),
]

# Text that must stay exactly as is (EC-PII-15 .. EC-PII-19 and other common phrases).
KEEP_CASES = [
    ("EC-PII-15a", "₹10000 stuck for 5 days"),
    ("EC-PII-15b", "lost Rs 25000000 in this app"),
    ("EC-PII-15c", "₹1,00,000 withdrawal pending"),
    ("EC-PII-15d", "my transaction 50000 failed twice"),
    ("EC-PII-15e", "invested 5000rupees and lost 2000rs"),
    ("EC-PII-16a", "after update version 5.12.3 app crashes"),
    ("EC-PII-16b", "v12.4.1 broke charts"),
    ("EC-PII-17", "NIFTY 50 and SENSEX charts lag, IRCTC and HDFC Bank too"),
    ("EC-PII-18a", "on 12/10/2026 my order failed"),
    ("EC-PII-18b", "since 2026-11-20 nothing works"),
    ("EC-PII-19", "tried 3 times, 2FA fails, T+1 settlement late"),
    ("names-1", "I am facing issues with KYC since 10 days"),
    ("names-2", "I am Very Disappointed With This App"),
    ("names-3", "This is Groww support team failure"),
    ("names-4", "the agent was rude and unhelpful"),
    ("link-1", "bad app.In this update charts freeze"),
    ("count-1", "waited 48hours and 2weeks for refund"),
    ("city-1", "Invested 100000 last month in Pune stocks"),
    # False positives seen in the live run (typos, F&O symbols, title-case writing)
    ("live-1", "they said it's complete by 2working days"),
    ("live-2", "today i have 2tickets open and no reply"),
    ("live-3", "for example 300strike price pe sensex me"),
    ("live-4", "you cannot stop advertisemen5."),
    ("live-5", "bought NIFTY25000CE and BANKNIFTY24DECFUT but orders failed"),
    ("live-6", "with same broker, I'm Expecting Import External Portfolio Option"),
    ("live-7", "I am Using Groww Since Long Time"),
]


@pytest.mark.parametrize("case_id,text,secret,token", SCRUB_CASES, ids=[c[0] for c in SCRUB_CASES])
def test_scrubbed(case_id, text, secret, token):
    assert find_pii(text), f"{case_id}: find_pii missed it"
    out, counts = scrub(text)
    assert secret not in out, f"{case_id}: {out!r}"
    assert token in out, f"{case_id}: {out!r}"
    assert sum(counts.values()) >= 1
    assert find_pii(out) == [], f"{case_id}: scrubbed text still matches: {out!r}"


@pytest.mark.parametrize("case_id,text", KEEP_CASES, ids=[c[0] for c in KEEP_CASES])
def test_not_scrubbed(case_id, text):
    out, counts = scrub(text)
    assert out == text, f"{case_id}: changed to {out!r}"
    assert not counts and find_pii(text) == []


def test_multiple_kinds_in_one_review():
    text = "I am Rahul Sharma, call +91 98765 43210 or mail a.b@x.com re ticket #AB123456"
    out, counts = scrub(text)
    assert out == "I am [name], call [phone] or mail [email] re ticket #[ref]"
    assert counts == {"name": 1, "phone": 1, "email": 1, "ref": 1}


def test_tokens_are_stable_under_rescrub():
    out, _ = scrub("mail a.b@x.com, phone 9876543210")
    again, counts = scrub(out)
    assert again == out and not counts


def test_has_redaction():
    assert has_redaction("call [phone] now")
    assert not has_redaction("call support [team] now")
