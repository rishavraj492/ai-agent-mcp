"""Phase 1 tests. Recorded/synthetic fixtures only; nothing here touches the network."""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from pulse.config import Settings
from pulse.ingest.appstore import fetch_appstore, parse_response
from pulse.ingest.base import (
    RetryableError,
    SourceError,
    SourceStats,
    Window,
    build_review,
    with_retries,
)
from pulse.ingest.csv_import import read_csv
from pulse.ingest.play import fetch_play
from pulse.ingest.runner import IngestError, dedupe_latest, run_ingest
from pulse.models import RawReview
from pulse.runs import RunFolder

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
WINDOW = Window.last_weeks(10, NOW)  # start = 2026-09-22 12:00 UTC
FIXTURE_NAMES = ["Fixture Person", "FixtureReviewer", "example.invalid", "Team Groww"]


def no_sleep(_):
    pass


def settings(**kw) -> Settings:
    s = Settings()
    s.ingest.page_delay_seconds = 0
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def play_items(name="play_page.json"):
    items = json.loads((FIX / name).read_text(encoding="utf-8"))
    for it in items:
        # google-play-scraper returns naive *local* datetimes
        it["at"] = datetime.fromisoformat(it["at"]).replace(tzinfo=UTC).astimezone().replace(
            tzinfo=None)
    return items


def pager(pages):
    """Fake Play page fetcher: returns pages in order; last page has no next token."""
    calls = []

    def fetch(token):
        i = 0 if token is None else token
        calls.append(i)
        nxt = i + 1 if i + 1 < len(pages) else None
        p = pages[i]
        if isinstance(p, Exception):
            pages[i] = []  # fail once, then succeed with an empty page
            raise p
        return p, nxt

    fetch.calls = calls
    return fetch


# ------------------------------------------------------------------ build_review
def test_EC_ING_08_future_date_clamped():
    st = SourceStats("t")
    r = build_review(st, WINDOW, source="play", review_id="x", rating=3, text="ok fine app",
                     when=NOW + timedelta(days=1))
    assert r.date == NOW and st.future_dated_clamped == 1


@pytest.mark.parametrize("rating", [0, 6, None, "abc", ""])
def test_EC_ING_10_invalid_rating_dropped_and_counted(rating):
    st = SourceStats("t")
    assert build_review(st, WINDOW, source="play", review_id="x", rating=rating, text="t",
                        when=NOW) is None
    assert st.invalid_rating == 1


def test_window_filter_boundary():
    st = SourceStats("t")
    inside = build_review(st, WINDOW, source="play", review_id="a", rating=3, text="t",
                          when=WINDOW.start)
    outside = build_review(st, WINDOW, source="play", review_id="b", rating=3, text="t",
                           when=WINDOW.start - timedelta(seconds=1))
    assert inside is not None and outside is None and st.out_of_window == 1


def test_EC_ING_07_offset_dates_converted():
    st = SourceStats("t")
    ist = timezone(timedelta(hours=5, minutes=30))
    r = build_review(st, WINDOW, source="play", review_id="a", rating=3, text="t",
                     when=datetime(2026, 11, 30, 5, 30, tzinfo=ist))
    assert r.date == datetime(2026, 11, 30, 0, 0, tzinfo=UTC)


# ------------------------------------------------------------------------- play
def test_play_maps_only_allowed_fields():
    reviews, st = fetch_play(settings(), WINDOW, fetch_page=pager([play_items()]), sleep=no_sleep)
    assert [r.review_id for r in reviews] == ["gp-001", "gp-002"]  # gp-003 is out of window
    assert st.out_of_window == 1
    dumped = "".join(r.model_dump_json() for r in reviews)
    for name in FIXTURE_NAMES:  # EC-ING-12 / EC-ING-13
        assert name not in dumped
    assert reviews[0].app_version == "24.10.1" and reviews[1].app_version is None  # EC-ING-11


def test_play_local_time_converted_to_utc():
    reviews, _ = fetch_play(settings(), WINDOW, fetch_page=pager([play_items()]), sleep=no_sleep)
    assert reviews[0].date == datetime(2026, 11, 28, 9, 15, tzinfo=UTC)


def test_EC_ING_06_out_of_order_continues_one_more_page():
    old = play_items()[2]
    new = play_items()[0]
    late = dict(play_items()[1], reviewId="gp-late")
    # page 1 has an old review mixed in; page 2 still has an in-window review; page 3 all old
    pages = [[new, old], [late], [old], [new]]
    fetch = pager(pages)
    reviews, _ = fetch_play(settings(), WINDOW, fetch_page=fetch, sleep=no_sleep)
    assert {r.review_id for r in reviews} == {"gp-001", "gp-late"}
    assert fetch.calls == [0, 1, 2]  # stopped after the all-old page 3


def test_EC_ING_05_truncated_at_max_reviews():
    items = [dict(play_items()[0], reviewId=f"gp-{i}") for i in range(10)]
    reviews, st = fetch_play(settings(max_reviews=4), WINDOW, fetch_page=pager([items]),
                             sleep=no_sleep)
    assert len(reviews) == 4 and st.truncated_at_max


def test_EC_ING_01_empty_play_is_a_failure():
    with pytest.raises(SourceError):
        fetch_play(settings(), WINDOW, fetch_page=pager([[]]), sleep=no_sleep)


def test_EC_ING_14_transient_error_retried():
    pages = [RetryableError("429", retry_after=2), ]
    waits = []
    fetch = pager(pages)
    with pytest.raises(SourceError):  # second attempt returns an empty page
        fetch_play(settings(), WINDOW, fetch_page=fetch, sleep=waits.append)
    assert fetch.calls == [0, 0] and waits == [2]


def test_retry_gives_up_after_max_attempts():
    calls = []

    def always_fail():
        calls.append(1)
        raise RetryableError("boom")

    with pytest.raises(RetryableError):
        with_retries(always_fail, attempts=3, sleep=no_sleep)
    assert len(calls) == 3


# --------------------------------------------------------------------- appstore
def appstore_body():
    return json.loads((FIX / "appstore_page.json").read_text(encoding="utf-8"))


def test_EC_ING_02_appstore_skipped_without_id():
    reviews, st = fetch_appstore(settings(), WINDOW, fetch_page=lambda p: {}, sleep=no_sleep)
    assert reviews == [] and st.status == "skipped"


def test_appstore_maps_fields_and_drops_author():
    s = settings()
    s.app.appstore_app_id = "123"
    pages = {1: appstore_body(), 2: {"feed": {}}}
    reviews, st = fetch_appstore(s, WINDOW, fetch_page=lambda p: pages.get(p, {}),
                                 sleep=no_sleep)
    assert [r.review_id for r in reviews] == ["as-1001", "as-1002"]
    assert reviews[0].title == "Charts freeze" and reviews[0].rating == 1
    assert reviews[0].date == datetime(2026, 11, 25, 10, 4, 5, tzinfo=UTC)
    dumped = "".join(r.model_dump_json() for r in reviews)
    for name in FIXTURE_NAMES:
        assert name not in dumped
    assert st.pages == 2  # EC-ING-03: stopped at the empty page


def test_EC_ING_04_single_entry_object():
    s = settings()
    s.app.appstore_app_id = "123"
    body = appstore_body()
    body["feed"]["entry"] = body["feed"]["entry"][0]
    reviews, _ = fetch_appstore(s, WINDOW, fetch_page=lambda p: body if p == 1 else {},
                                sleep=no_sleep)
    assert len(reviews) == 1


def _resp(status, url="https://itunes.apple.com/in/rss/x", **kw):
    return httpx.Response(status, request=httpx.Request("GET", url), **kw)


def test_EC_ING_15_login_redirect_aborts():
    from pulse.ingest.base import SourceRequiresAuth

    with pytest.raises(SourceRequiresAuth):
        parse_response(_resp(200, url="https://idmsa.example.com/signin", text="<html>"))
    with pytest.raises(SourceRequiresAuth):
        parse_response(_resp(403))


def test_EC_ING_14_429_carries_retry_after():
    with pytest.raises(RetryableError) as e:
        parse_response(_resp(429, headers={"Retry-After": "7"}))
    assert e.value.retry_after == 7


def test_appstore_404_means_no_more_pages():
    assert parse_response(_resp(404)) == {}


# -------------------------------------------------------------------------- csv
def write(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_bytes(text.encode(encoding))
    return p


def test_EC_ING_17_play_console_utf16_export(tmp_path):
    csv_text = (
        "Package Name,App Version Name,Reviewer Language,Device,Review Submit Date and Time,"
        "Star Rating,Review Title,Review Text,Review Link\n"
        "com.nextbillion.groww,24.10.1,en,FixtureDevice9,2026-11-20T10:00:00Z,1,,"
        "\"UPI payment failed, money deducted\",https://example.invalid/r/1\n"
    )
    p = write(tmp_path, "export.csv", csv_text, encoding="utf-16")
    reviews, st = read_csv(p, WINDOW)
    assert len(reviews) == 1
    r = reviews[0]
    assert r.rating == 1 and r.text == "UPI payment failed, money deducted"
    assert r.app_version == "24.10.1" and r.source == "csv"
    assert "FixtureDevice9" not in r.model_dump_json()
    assert "Device" not in st.extra["columns_used"]


def test_EC_ING_16_bom_semicolon_and_quoted_newline(tmp_path):
    csv_text = (
        "﻿rating;text;date\n"
        "2;\"Line one\nline two\";2026-11-15\n"
        "5;Nice app;2026-11-16 08:30\n"
    )
    p = write(tmp_path, "semi.csv", csv_text)
    reviews, _ = read_csv(p, WINDOW)
    assert [r.rating for r in reviews] == [2, 5]
    assert reviews[0].text == "Line one\nline two"


def test_csv_missing_columns_is_clear_error(tmp_path):
    p = write(tmp_path, "bad.csv", "foo,bar\n1,2\n")
    with pytest.raises(SourceError, match="missing required"):
        read_csv(p, WINDOW)


def test_csv_without_id_gets_stable_hash(tmp_path):
    p = write(tmp_path, "a.csv", "rating,text,date\n3,ok app,2026-11-15\n")
    a, _ = read_csv(p, WINDOW)
    b, _ = read_csv(p, WINDOW)
    assert a[0].review_id == b[0].review_id


# ----------------------------------------------------------------------- runner
def test_EC_ING_09_edited_review_keeps_latest():
    base = dict(source="play", review_id="x", rating=1, text="old", date=NOW - timedelta(days=3))
    old = RawReview(**base)
    new = RawReview(**{**base, "text": "new", "date": NOW - timedelta(days=1)})
    out, dupes = dedupe_latest([old, new])
    assert [r.text for r in out] == ["new"] and dupes == 1


def test_run_ingest_writes_files_and_summary(tmp_path):
    s = settings()
    s.app.appstore_app_id = "123"
    run = RunFolder(tmp_path, "2026-W49")
    result = run_ingest(
        s, run, now=NOW,
        play_fetcher=pager([play_items()]),
        appstore_fetcher=lambda p: appstore_body() if p == 1 else {},
        sleep=no_sleep,
    )
    assert result.summary["total_reviews"] == 4
    assert result.summary["per_source"] == {"play": 2, "appstore": 2}
    assert sum(result.summary["per_week"].values()) == 4
    raw_text = run.read_text("raw")
    for name in FIXTURE_NAMES + ["userName", "author"]:
        assert name not in raw_text
    assert run.read_json("ingest_summary")["window"]["start"].startswith("2026-09-22")
    newest_first = [r.date for r in run.read_jsonl("raw", RawReview)]
    assert newest_first == sorted(newest_first, reverse=True)


def test_EC_ING_01_one_source_down_continues(tmp_path):
    s = settings()
    s.app.appstore_app_id = "123"
    result = run_ingest(
        s, RunFolder(tmp_path, "w"), now=NOW,
        play_fetcher=pager([[]]),
        appstore_fetcher=lambda p: appstore_body() if p == 1 else {},
        sleep=no_sleep,
    )
    assert result.summary["per_source"] == {"appstore": 2}
    assert any(w.startswith("play: failed") for w in result.warnings)


def test_EC_ING_01_all_sources_down_suggests_csv(tmp_path):
    with pytest.raises(IngestError, match="--from-csv"):
        run_ingest(settings(), RunFolder(tmp_path, "w"), now=NOW,
                   play_fetcher=pager([[]]), sleep=no_sleep)


def test_from_csv_uses_only_csv(tmp_path):
    p = write(tmp_path, "a.csv", "rating,text,date\n3,ok app,2026-11-15\n")
    result = run_ingest(settings(), RunFolder(tmp_path, "w"), from_csv=p, now=NOW,
                        play_fetcher=pager([play_items()]), sleep=no_sleep)
    assert result.summary["per_source"] == {"csv": 1}
