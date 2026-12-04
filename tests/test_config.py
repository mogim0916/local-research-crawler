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


_LONG_DOCUMENT_ENV = {
    "CRAWLER_MAX_PDF_DOWNLOAD_MB": ("max_pdf_download_mb", 128, 10, 512),
    "CRAWLER_MAX_PDF_PAGES": ("max_pdf_pages", 2000, 300, 5000),
    "CRAWLER_PDF_WINDOW_PAGES": ("pdf_window_pages", 300, 25, 300),
    "CRAWLER_PDF_WINDOW_SECONDS": ("pdf_window_seconds", 120, 10, 600),
    "CRAWLER_RAW_CACHE_MB": ("raw_cache_mb", 1024, 0, 8192),
    "CRAWLER_RAW_CACHE_TTL_H": ("raw_cache_ttl_hours", 24, 1, 720),
}


@pytest.mark.parametrize("env", sorted(_LONG_DOCUMENT_ENV))
def test_long_document_settings_defaults_and_bounds(monkeypatch, tmp_path, env):
    field, default, low, high = _LONG_DOCUMENT_ENV[env]
    monkeypatch.chdir(tmp_path)
    for name in _LONG_DOCUMENT_ENV:
        monkeypatch.delenv(name, raising=False)
    assert getattr(Settings.from_env(), field) == default
    for value in (low, high):
        monkeypatch.setenv(env, str(value))
        assert getattr(Settings.from_env(), field) == value
    for bad in (str(low - 1), str(high + 1), "1.5", "many"):
        if bad == "-1":
            bad = "-0"
        monkeypatch.setenv(env, bad)
        with pytest.raises(ValueError, match=f"{env} must be an integer from {low} to {high}"):
            Settings.from_env()


def test_pdf_download_limit_never_drops_below_the_ordinary_limit():
    assert Settings().max_pdf_download_bytes == 128 * 1024 * 1024
    settings = Settings(max_download_bytes=64 * 1024 * 1024, max_pdf_download_mb=10)
    assert settings.max_pdf_download_bytes == 64 * 1024 * 1024


def test_raw_cache_defaults_beside_the_archive(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CRAWLER_RAW_CACHE_DIR", raising=False)
    monkeypatch.setenv("CRAWLER_DB_PATH", str(tmp_path / "db" / "archive.db"))
    assert Settings.from_env().raw_cache_path == tmp_path / "db" / "raw-cache"
    monkeypatch.setenv("CRAWLER_RAW_CACHE_DIR", str(tmp_path / "elsewhere"))
    assert Settings.from_env().raw_cache_path == tmp_path / "elsewhere"
