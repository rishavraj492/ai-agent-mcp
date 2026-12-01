import pytest
from pydantic import ValidationError

from pulse.config import DEFAULT_SETTINGS_PATH, Env, load_settings


def test_repo_settings_load():
    s = load_settings(DEFAULT_SETTINGS_PATH, env=Env())
    assert s.app.play_package == "com.nextbillion.groww"
    assert 8 <= s.window_weeks <= 12
    assert s.theming.max_themes <= 5
    assert s.pulse.max_words <= 250


@pytest.mark.parametrize("weeks", [7, 13, 0, 52])
def test_EC_ING_18_window_weeks_out_of_range_rejected(write_settings, weeks):
    with pytest.raises(ValidationError):
        load_settings(write_settings({"window_weeks": weeks}), env=Env())


@pytest.mark.parametrize("weeks", [8, 10, 12])
def test_window_weeks_in_range_accepted(write_settings, weeks):
    assert load_settings(write_settings({"window_weeks": weeks}), env=Env()).window_weeks == weeks


def test_more_than_5_themes_rejected(write_settings):
    with pytest.raises(ValidationError):
        load_settings(write_settings({"theming": {"max_themes": 6}}), env=Env())


def test_word_limit_above_250_rejected(write_settings):
    with pytest.raises(ValidationError):
        load_settings(write_settings({"pulse": {"max_words": 300}}), env=Env())


def test_quote_budget_must_leave_room_for_prose(write_settings):
    with pytest.raises(ValidationError):
        load_settings(
            write_settings({"pulse": {"max_words": 100, "max_total_quote_words": 100}}), env=Env()
        )


def test_unknown_key_rejected(write_settings):
    with pytest.raises(ValidationError):
        load_settings(write_settings({"window_weks": 10}), env=Env())


def test_appstore_id_from_env(write_settings):
    s = load_settings(write_settings({}), env=Env(appstore_app_id="123"))
    assert s.app.appstore_app_id == "123"


def test_empty_file_uses_defaults(write_settings):
    s = load_settings(write_settings({}), env=Env())
    assert s.window_weeks == 10
    assert "send_gmail_message" in s.delivery.denied_tools
