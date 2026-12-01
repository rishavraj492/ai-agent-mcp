from datetime import UTC, datetime, timedelta

import pytest

from pulse.clean.dedupe import dedupe_by_text
from pulse.clean.filters import detect_language, language_ok, long_enough
from pulse.clean.normalize import normalize, word_count
from pulse.clean.runner import CleanError, clean_reviews, run_clean
from pulse.config import Settings
from pulse.models import CleanReview, RawReview
from pulse.runs import RunFolder

NOW = datetime(2026, 11, 30, tzinfo=UTC)
EN_LONG = "The withdrawal has been stuck for five days and support does not reply"


def raw(text, i=0, source="play", rating=1, title=None, days=0):
    return RawReview(source=source, review_id=f"r{i}", rating=rating, title=title, text=text,
                     date=NOW - timedelta(days=days))


# ------------------------------------------------------------------- normalize
def test_emojis_removed_and_text_kept():
    assert normalize("Worst app 😡😡 ever ⭐️ 👎🏽 money stuck ₹500") == \
        "Worst app ever money stuck ₹500"


def test_EC_CLN_01_emoji_only_becomes_empty():
    assert normalize("👍👍🔥❤️") == ""


def test_emoji_sequences_and_flags_removed():
    assert normalize("family 👨‍👩‍👧 flag 🇮🇳 keycap 1️⃣ done") == "family flag keycap 1 done"


def test_EC_CLN_06_invisible_chars_and_spaces():
    assert normalize("bad​ app  very\n\nslow‎") == "bad app very slow"


def test_EC_CLN_10_html_entities():
    assert normalize("charts &amp; orders &#39;stuck&#39;") == "charts & orders 'stuck'"


def test_EC_CLN_07_shouting_kept_verbatim():
    assert normalize("WORSTTTT APPPP!!!!!!") == "WORSTTTT APPPP!!!!!!"


def test_word_count_ignores_punctuation_tokens():
    assert word_count("very bad - app !! really") == 4


# --------------------------------------------------------------------- filters
@pytest.mark.parametrize("n,keep", [(4, False), (5, True)])
def test_keep_reviews_with_5_or_more_words(n, keep):
    assert long_enough(" ".join(["word"] * n), Settings().clean.min_words) is keep


def test_english_kept():
    assert language_ok(EN_LONG, ["en"], 0.5)[0]


def test_EC_CLN_04_hindi_devanagari_dropped():
    ok, lang = language_ok("यह ऐप बहुत खराब है पैसा निकालने में बहुत दिक्कत हो रही है", ["en"], 0.5)
    assert not ok and lang == "non-latin"


def test_EC_CLN_05_hinglish_dropped():
    ok, _ = language_ok("paisa withdraw nahi ho raha hai bahut din se koi jawab nahi de raha",
                        ["en"], 0.5)
    assert not ok


def test_other_language_dropped():
    ok, lang = language_ok(
        "La aplicación es muy mala, no puedo retirar mi dinero desde hace días", ["en"], 0.5)
    assert not ok and lang == "es"


# Short English that langdetect alone labelled af / fr / no / nl in the live run.
@pytest.mark.parametrize("text", [
    "groww app is very good",
    "very nice experience excellent app",
    "Best app to enter in share market",
    "very helpful app my problem solve",
    "best app but brokerage more",
    "brilliant brokrage app for biggener",
    "very nice , I like it",
])
def test_short_english_kept(text):
    assert language_ok(text, ["en"], 0.5)[0], detect_language(text)


# Short Hinglish that langdetect labelled sv / cy / nl / so in the live run.
@pytest.mark.parametrize("text", [
    "bast app h bro 5star yaar acha hai",
    "super app brokerage thoda kam kar de to acha hai",
    "bohot hi acha hai grow up",
    "mazedaar app he trading ke liye",
    "so guy's ye app gold hai yaar",
    "bahot slow aap hai sl 450 p lagao toh 430 p aata hai",
])
def test_short_hinglish_dropped(text):
    ok, lang = language_ok(text, ["en"], 0.5)
    assert not ok and lang == "hinglish"


def test_language_detection_is_repeatable():
    t = "app is good but charts are slow during market hours sometimes"
    assert len({detect_language(t) for _ in range(5)}) == 1


# ---------------------------------------------------------------------- dedupe
def test_EC_CLN_09_near_duplicates_by_case_and_punctuation():
    items = ["Worst app, money stuck!!", "worst app money stuck", "Different review"]
    kept, removed = dedupe_by_text(items, lambda s: s)
    assert kept == ["Worst app, money stuck!!", "Different review"] and removed == 1


# ---------------------------------------------------------------------- runner
def test_clean_reviews_pipeline_counts():
    raws = [
        raw(EN_LONG + " call 9876543210", 0),
        raw("👍👍", 1),
        raw("good app", 2),
        raw("यह ऐप बहुत खराब है पैसा निकालने में बहुत दिक्कत हो रही है", 3),
        raw(EN_LONG.upper() + " CALL 9876543210", 4),  # duplicate of #0 after normalization
        raw("Charts freeze 😡 during market hours and orders get rejected without any reason",
            5, source="appstore", title="Bad 👎 by I am Rahul Sharma"),
    ]
    out, s = clean_reviews(raws, Settings())
    assert [c.idx for c in out] == [0, 1]
    assert s["dropped"] == {"empty": 1, "too_short": 1, "not_english": 1, "duplicate": 1}
    assert out[0].text_clean.endswith("call [phone]") and out[0].pii_redacted
    assert "😡" not in out[1].text_clean
    assert out[1].title == "Bad by I am [name]"
    assert s["redacted_reviews"] == 2
    assert s["redactions_by_kind"] == {"phone": 1, "name": 1}


def test_clean_review_has_no_review_id():
    out, _ = clean_reviews([raw(EN_LONG, 7)], Settings())
    assert "review_id" not in out[0].model_dump()


def test_bombing_warning():
    raws = [raw(EN_LONG, i) for i in range(10)]
    _, s = clean_reviews(raws, Settings())
    assert s["dropped"]["duplicate"] == 9
    assert any("review bombing" in w for w in s["warnings"])


def test_run_clean_writes_files(tmp_path):
    run = RunFolder(tmp_path, "2026-W49").ensure()
    run.write_jsonl("raw", [raw(EN_LONG + " mail a@b.com", 0), raw("short one", 1)])
    result = run_clean(Settings(), run)
    assert result.summary["pii_leftover_matches"] == 0
    assert result.summary["raw_reviews"] == 2 and result.summary["clean_reviews"] == 1
    saved = run.read_jsonl("clean", CleanReview)
    assert "[email]" in saved[0].text_clean and "a@b.com" not in run.read_text("clean")
    assert run.read_json("clean_summary")["redacted_reviews"] == 1


def test_run_clean_without_raw_is_clear_error(tmp_path):
    with pytest.raises(CleanError, match="ingest"):
        run_clean(Settings(), RunFolder(tmp_path, "x"))


@pytest.mark.parametrize("text", [
    "why don't you allow commodities under one tap trading? it's so disgusting",
    "Yaar.. What A Great App.. I Am New In Share Market But This App Help Me",
])
def test_english_with_lookalike_or_single_hindi_word_kept(text):
    assert language_ok(text, ["en"], 0.5)[0], detect_language(text)


def test_mostly_english_with_two_hindi_words_dropped():
    assert not language_ok("but trading charges is jada hai bahut", ["en"], 0.5)[0]
