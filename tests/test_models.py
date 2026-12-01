from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from pulse.models import RawReview, Theme, ThemeSet


def _raw(**kw):
    base = dict(source="play", review_id="r1", rating=1, text="withdrawal stuck",
                date=datetime(2026, 11, 20, 10, 0))
    base.update(kw)
    return RawReview(**base)


def test_EC_ING_12_user_fields_rejected():
    with pytest.raises(ValidationError):
        _raw(userName="Some Person")


def test_EC_ING_07_naive_date_treated_as_utc():
    assert _raw().date.tzinfo == UTC


def test_EC_ING_07_offset_date_converted_to_utc():
    ist = timezone(timedelta(hours=5, minutes=30))
    r = _raw(date=datetime(2026, 11, 20, 15, 30, tzinfo=ist))
    assert r.date == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize("rating", [0, 6, -1])
def test_EC_ING_10_bad_rating_rejected(rating):
    with pytest.raises(ValidationError):
        _raw(rating=rating)


def test_themeset_caps_at_5_themes():
    themes = [Theme(id=f"t{i}", label=f"T{i}") for i in range(6)]
    with pytest.raises(ValidationError):
        ThemeSet(window_start=datetime.now(UTC), window_end=datetime.now(UTC),
                 total_reviews=10, themes=themes)


def test_themeset_rejects_duplicate_ids():
    themes = [Theme(id="a", label="A"), Theme(id="a", label="B")]
    with pytest.raises(ValidationError):
        ThemeSet(window_start=datetime.now(UTC), window_end=datetime.now(UTC),
                 total_reviews=10, themes=themes)
