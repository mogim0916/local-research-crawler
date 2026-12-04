import pytest

from local_crawler.config import Settings


@pytest.mark.parametrize("raw,expected", [(None, 8), ("", 8), (" 2 ", 2), ("60", 60)])
def test_provider_timeout_from_env(monkeypatch, tmp_path, raw, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CRAWLER_PROVIDER_TIMEOUT_S", raising=False)
    if raw is not None:
        monkeypatch.setenv("CRAWLER_PROVIDER_TIMEOUT_S", raw)
    assert Settings.from_env().provider_timeout_seconds == expected


@pytest.mark.parametrize("raw", ["1", "61", "-5", "2.5", "eight", "٨"])
def test_invalid_provider_timeout_is_rejected_clearly(monkeypatch, tmp_path, raw):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_PROVIDER_TIMEOUT_S", raw)
    with pytest.raises(ValueError, match="CRAWLER_PROVIDER_TIMEOUT_S must be an integer from 2 to 60"):
        Settings.from_env()


@pytest.mark.parametrize("value", [1, 61, 2.5, True])
def test_settings_reject_provider_timeout_outside_range(value):
    with pytest.raises(ValueError, match="provider_timeout_seconds must be an integer from 2 to 60"):
        Settings(provider_timeout_seconds=value)
