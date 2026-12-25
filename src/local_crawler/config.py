"""Explicit, portable configuration shared by CLI and transports."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv


MIB = 1024 * 1024
DEFAULT_DOWNLOAD_MB = 10
DEFAULT_DOCUMENT_MB = 50       # as Firecrawl
MAX_DOWNLOAD_MB = 64
DEFAULT_DECISIONS_MODEL = "gpt-6-luna"
DEFAULT_DECISIONS_BASE_URL = "https://api.openai.com/v1"
DEFAULT_DECISIONS_TIMEOUT = 6.0
# Verified with the official Responses web_search tool in the 2026-12-11 diagnostic.
DEFAULT_OPENAI_WEB_SEARCH_MODEL = "gpt-6-luna"
DEFAULT_OPENAI_WEB_SEARCH_DAILY_CAP = 200
DEFAULT_OPENAI_WEB_SEARCH_TIMEOUT = 20.0
DEFAULT_BROWSER_CONCURRENCY = 3
MAX_BROWSER_CONCURRENCY = 6
# Crawl jobs: (default, maximum)
CRAWL_CONCURRENCY = (8, 64)
CRAWL_PER_HOST = (2, 8)
CRAWL_TTL_HOURS = (24, 720)
CRAWL_INTERVAL_MS = (250, 60_000)


@dataclass(frozen=True)
class Settings:
    profile: str = "lite"
    db_path: Path = Path("data/archive.db")
    document_root: Path = Path("inbox")
    bearer_token: str = field(default="", repr=False)
    rss_urls: tuple[str, ...] = ()
    searxng_url: str = ""
    openalex_api_key: str = field(default="", repr=False)
    semantic_scholar_api_key: str = field(default="", repr=False)
    kci_api_key: str = field(default="", repr=False)
    springer_nature_api_key: str = field(default="", repr=False)
    core_api_key: str = field(default="", repr=False)
    openai_api_key: str = field(default="", repr=False)
    scholarly_contact_email: str = field(default="", repr=False)
    sec_contact_email: str = field(default="", repr=False)
    crawler_contact: str = field(default="", repr=False)
    webhook_secret: str = field(default="", repr=False)     # signs /v2 webhooks
    max_download_bytes: int = DEFAULT_DOWNLOAD_MB * MIB         # a web page, JSON and everything else
    max_document_bytes: int = DEFAULT_DOCUMENT_MB * MIB         # a document file; never less than the above
    # Optional headless Chromium rendering: off (default), auto, or on.
    # `browser` stays a bool after __post_init__ for existing callers and current browser.py.
    browser: bool | str | None = None
    browser_mode: str | None = None
    browser_executable: str = ""
    browser_concurrency: int = DEFAULT_BROWSER_CONCURRENCY
    ui_port: int = 8766
    app_mcp: str = "auto"
    keep_originals: str = "documents"
    # OpenAI Decisions API semantic reranking: auto (active when OPENAI_API_KEY is set), on, or off.
    decisions_api: str = "auto"
    decisions_model: str = DEFAULT_DECISIONS_MODEL
    decisions_base_url: str = DEFAULT_DECISIONS_BASE_URL
    decisions_timeout_seconds: float = DEFAULT_DECISIONS_TIMEOUT
    openai_web_search: str = "off"
    openai_web_search_model: str = DEFAULT_OPENAI_WEB_SEARCH_MODEL
    openai_web_search_daily_cap: int = DEFAULT_OPENAI_WEB_SEARCH_DAILY_CAP
    openai_web_search_timeout_seconds: float = DEFAULT_OPENAI_WEB_SEARCH_TIMEOUT
    web_search_policy: str = "fallback"
    ddgs_search: str = "on"
    jobs_path: Path | None = None       # None: jobs.db beside the archive
    max_concurrency: int = CRAWL_CONCURRENCY[0]
    per_host_concurrency: int = CRAWL_PER_HOST[0]
    job_ttl_hours: int = CRAWL_TTL_HOURS[0]
    crawl_interval_ms: int = CRAWL_INTERVAL_MS[0]

    @property
    def crawl_jobs_path(self) -> Path:
        # Resolved here, not stored, so replace(settings, db_path=...) moves the default along.
        return self.jobs_path or self.db_path.with_name("jobs.db")

    def __post_init__(self):
        for value, name, (_, maximum) in (
            (self.max_concurrency, "CRAWLER_MAX_CONCURRENCY", CRAWL_CONCURRENCY),
            (self.per_host_concurrency, "CRAWLER_PER_HOST_CONCURRENCY", CRAWL_PER_HOST),
            (self.job_ttl_hours, "CRAWLER_JOB_TTL_HOURS", CRAWL_TTL_HOURS),
            (self.crawl_interval_ms, "CRAWLER_CRAWL_INTERVAL_MS", CRAWL_INTERVAL_MS),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be an integer from 1 to {maximum}.")
        if self.jobs_path is not None and Path(self.jobs_path).resolve() == Path(self.db_path).resolve():
            raise ValueError("CRAWLER_JOBS_PATH must differ from CRAWLER_DB_PATH.")
        if self.profile not in {"lite", "full"}:
            raise ValueError("CRAWLER_PROFILE must be lite or full.")
        for name in ("max_download_bytes", "max_document_bytes"):
            value = getattr(self, name)
            if type(value) is not int or not MIB <= value <= MAX_DOWNLOAD_MB * MIB:
                raise ValueError(f"{name} must be 1 to {MAX_DOWNLOAD_MB} MiB.")
        object.__setattr__(self, "max_document_bytes", max(self.max_document_bytes, self.max_download_bytes))
        if (type(self.browser_concurrency) is not int
                or not 1 <= self.browser_concurrency <= MAX_BROWSER_CONCURRENCY):
            raise ValueError(
                f"CRAWLER_BROWSER_CONCURRENCY must be an integer from 1 to {MAX_BROWSER_CONCURRENCY}."
            )
        raw_browser, raw_mode = self.browser, self.browser_mode
        if raw_mode is not None:
            if type(raw_mode) is bool:
                raw_mode = "on" if raw_mode else "off"
            elif not isinstance(raw_mode, str) or raw_mode not in {"off", "auto", "on"}:
                raise ValueError("CRAWLER_BROWSER must be off, auto, or on.")
        if raw_browser is None:
            mode = raw_mode if raw_mode is not None else "off"
            enabled = mode != "off"
        elif isinstance(raw_browser, str):
            if raw_browser not in {"off", "auto", "on"}:
                raise ValueError("CRAWLER_BROWSER must be off, auto, or on.")
            if raw_mode is not None and raw_mode != raw_browser:
                raise ValueError("browser and browser_mode conflict.")
            mode, enabled = raw_browser, raw_browser != "off"
        elif type(raw_browser) is bool:
            if raw_mode is None:
                mode = "on" if raw_browser else "off"
            elif raw_browser and raw_mode == "off":
                # Keep dataclasses.replace(settings, browser=True) working.
                mode = "on"
            elif not raw_browser and raw_mode != "off":
                # Keep dataclasses.replace(settings, browser=False) working.
                mode = "off"
            else:
                mode = raw_mode
            enabled = raw_browser
        else:
            raise ValueError("CRAWLER_BROWSER must be off, auto, or on.")
        object.__setattr__(self, "browser", enabled)
        object.__setattr__(self, "browser_mode", mode)
        if type(self.ui_port) is not int or not 0 <= self.ui_port <= 65535:
            raise ValueError("CRAWLER_UI_PORT must be an integer from 0 to 65535.")
        if self.app_mcp not in {"auto", "off"}:
            raise ValueError("CRAWLER_APP_MCP must be auto or off.")
        if self.keep_originals not in {"documents", "off"}:
            raise ValueError("CRAWLER_KEEP_ORIGINALS must be documents or off.")
        if type(self.decisions_api) is bool:
            object.__setattr__(self, "decisions_api", "on" if self.decisions_api else "off")
        elif not isinstance(self.decisions_api, str) or self.decisions_api not in {"auto", "on", "off"}:
            raise ValueError("CRAWLER_DECISIONS_API must be auto, on, or off.")
        if (not isinstance(self.decisions_model, str)
                or not 1 <= len(self.decisions_model) <= 64
                or not all(33 <= ord(char) <= 126 for char in self.decisions_model)):
            raise ValueError("CRAWLER_DECISIONS_MODEL must contain 1..64 printable ASCII characters without spaces.")
        if not isinstance(self.decisions_base_url, str):
            raise ValueError("CRAWLER_DECISIONS_BASE_URL must be a URL string.")
        normalized_base = self.decisions_base_url.strip().rstrip("/")
        if normalized_base != self.decisions_base_url:
            object.__setattr__(self, "decisions_base_url", normalized_base)
        self._validate_decisions_base_url(normalized_base)
        if (type(self.decisions_timeout_seconds) is bool
                or not isinstance(self.decisions_timeout_seconds, (int, float))
                or not math.isfinite(self.decisions_timeout_seconds)
                or not 0.5 <= float(self.decisions_timeout_seconds) <= 30.0):
            raise ValueError("CRAWLER_DECISIONS_TIMEOUT must be a finite number from 0.5 to 30.0.")
        for field_name, env_name in (
            ("openai_web_search", "CRAWLER_OPENAI_WEB_SEARCH"),
            ("ddgs_search", "CRAWLER_DDGS_SEARCH"),
        ):
            mode = getattr(self, field_name)
            if type(mode) is bool:
                object.__setattr__(self, field_name, "on" if mode else "off")
            elif not isinstance(mode, str) or mode not in {"on", "off"}:
                raise ValueError(f"{env_name} must be on or off.")
        if not isinstance(self.web_search_policy, str) or self.web_search_policy not in {"fallback", "parallel"}:
            raise ValueError("CRAWLER_WEB_SEARCH_POLICY must be fallback or parallel.")
        if (not isinstance(self.openai_web_search_model, str)
                or not 1 <= len(self.openai_web_search_model) <= 64
                or not all(33 <= ord(char) <= 126 for char in self.openai_web_search_model)):
            raise ValueError(
                "CRAWLER_OPENAI_WEB_SEARCH_MODEL must contain 1..64 printable ASCII characters without spaces."
            )
        if (type(self.openai_web_search_daily_cap) is not int
                or not 1 <= self.openai_web_search_daily_cap <= 10000):
            raise ValueError("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP must be an integer from 1 to 10000.")
        timeout = self.openai_web_search_timeout_seconds
        if (type(timeout) is bool or not isinstance(timeout, (int, float)) or not 0.5 <= timeout <= 25.0):
            raise ValueError("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT must be a finite number from 0.5 to 25.0.")

    @staticmethod
    def _validate_decisions_base_url(value: str) -> None:
        if not value or any(ord(char) <= 32 or ord(char) >= 127 for char in value):
            raise ValueError("CRAWLER_DECISIONS_BASE_URL must be a valid https:// or loopback http:// URL.")
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            raise ValueError("CRAWLER_DECISIONS_BASE_URL must not contain credentials, query strings, or fragments.")
        if parts.scheme == "https" and host:
            return
        if parts.scheme == "http" and host in {"127.0.0.1", "localhost"}:
            return
        raise ValueError(
            "CRAWLER_DECISIONS_BASE_URL must use https:// (or http://127.0.0.1 / http://localhost for local tests)."
        )

    @staticmethod
    def _size_from_env(name: str, default: int) -> int:
        raw = os.getenv(name, "").strip()
        if not raw:
            return default * MIB
        # isdecimal() rejects signs, decimals and non-ASCII digit lookalikes that int() would accept.
        if not (raw.isascii() and raw.isdecimal()) or not 1 <= int(raw) <= MAX_DOWNLOAD_MB:
            raise ValueError(f"{name} must be an integer from 1 to {MAX_DOWNLOAD_MB}.")
        return int(raw) * MIB

    @staticmethod
    def _crawl_number_from_env(env_name: str, bounds: tuple[int, int]) -> int:
        raw = os.getenv(env_name, "").strip()
        if not raw:
            return bounds[0]
        if raw.isascii() and raw.isdecimal() and len(raw) <= 6 and 1 <= int(raw) <= bounds[1]:
            return int(raw)
        raise ValueError(f"{env_name} must be an integer from 1 to {bounds[1]}.")

    @staticmethod
    def _bool_from_env(raw: str, env_name: str) -> bool:
        value = raw.strip().lower()
        if value in {"", "off", "0", "false", "no"}:
            return False
        if value in {"on", "1", "true", "yes"}:
            return True
        raise ValueError(f"{env_name} must be off or on.")

    @property
    def decisions_api_active(self) -> bool:
        return bool(self.decisions_api in {"auto", "on"} and self.openai_api_key)

    @property
    def openai_web_search_active(self) -> bool:
        return bool(self.openai_web_search == "on" and self.openai_api_key)

    @staticmethod
    def _decisions_mode_from_env(raw: str) -> str:
        value = raw.strip().lower()
        if value in {"", "auto"}:
            return "auto"
        if value in {"on", "1", "true", "yes"}:
            return "on"
        if value in {"off", "0", "false", "no"}:
            return "off"
        raise ValueError("CRAWLER_DECISIONS_API must be auto, on, or off.")

    @staticmethod
    def _browser_mode_from_env(raw: str) -> str:
        value = raw.strip().lower()
        if value in {"", "off", "0", "false", "no"}:
            return "off"
        if value == "auto":
            return "auto"
        if value in {"on", "1", "true", "yes"}:
            return "on"
        raise ValueError("CRAWLER_BROWSER must be off, auto, or on.")

    @classmethod
    def _browser_from_env(cls, raw: str) -> bool:
        return cls._browser_mode_from_env(raw) != "off"

    @staticmethod
    def _browser_concurrency_from_env(raw: str) -> int:
        raw = raw.strip()
        if not raw:
            return DEFAULT_BROWSER_CONCURRENCY
        if raw.isascii() and raw.isdecimal():
            digits = raw.lstrip("0")
            if len(digits) == 1 and 1 <= int(digits) <= MAX_BROWSER_CONCURRENCY:
                return int(digits)
        raise ValueError(
            f"CRAWLER_BROWSER_CONCURRENCY must be an integer from 1 to {MAX_BROWSER_CONCURRENCY}."
        )

    @staticmethod
    def _decisions_timeout_from_env(raw: str) -> float:
        raw = raw.strip()
        if not raw:
            return DEFAULT_DECISIONS_TIMEOUT
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError("CRAWLER_DECISIONS_TIMEOUT must be a finite number from 0.5 to 30.0.") from exc
        if not math.isfinite(value) or not 0.5 <= value <= 30.0:
            raise ValueError("CRAWLER_DECISIONS_TIMEOUT must be a finite number from 0.5 to 30.0.")
        return value

    @staticmethod
    def _web_search_daily_cap_from_env(raw: str) -> int:
        raw = raw.strip()
        if not raw:
            return DEFAULT_OPENAI_WEB_SEARCH_DAILY_CAP
        if raw.isascii() and raw.isdecimal():
            # Keep very long values within the interpreter's integer parsing limit.
            digits = raw.lstrip("0")
            if 1 <= len(digits) <= 5:
                return int(digits)
        raise ValueError("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP must be an integer from 1 to 10000.")

    @staticmethod
    def _web_search_timeout_from_env(raw: str) -> float:
        raw = raw.strip()
        if not raw:
            return DEFAULT_OPENAI_WEB_SEARCH_TIMEOUT
        try:
            return float(raw)
        except ValueError:
            raise ValueError("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT must be a finite number from 0.5 to 25.0.") from None

    @classmethod
    def from_env(cls) -> "Settings":
        # The explicit .env in the working directory avoids loading unrelated parent projects.
        load_dotenv(Path.cwd() / ".env", override=False)
        browser_mode = cls._browser_mode_from_env(os.getenv("CRAWLER_BROWSER", ""))
        return cls(
            profile=os.getenv("CRAWLER_PROFILE", "lite").lower(),
            db_path=Path(os.getenv("CRAWLER_DB_PATH", "data/archive.db")).resolve(),
            document_root=Path(os.getenv("CRAWLER_DOCUMENT_ROOT", "inbox")).resolve(),
            bearer_token=os.getenv("MCP_BEARER_TOKEN", "").strip(),
            rss_urls=tuple(u.strip() for u in os.getenv("CRAWLER_RSS_URLS", "").split(",") if u.strip()),
            searxng_url=os.getenv("SEARXNG_URL", "").strip(),
            openalex_api_key=os.getenv("OPENALEX_API_KEY", "").strip(),
            semantic_scholar_api_key=os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip(),
            kci_api_key=os.getenv("KCI_API_KEY", "").strip(),
            springer_nature_api_key=os.getenv("SPRINGER_NATURE_API_KEY", "").strip(),
            core_api_key=os.getenv("CORE_API_KEY", "").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            scholarly_contact_email=os.getenv("SCHOLARLY_CONTACT_EMAIL", "").strip(),
            sec_contact_email=os.getenv("SEC_CONTACT_EMAIL", "").strip(),
            crawler_contact=os.getenv("CRAWLER_CONTACT", "").strip(),
            max_download_bytes=cls._size_from_env("CRAWLER_MAX_DOWNLOAD_MB", DEFAULT_DOWNLOAD_MB),
            max_document_bytes=cls._size_from_env("CRAWLER_MAX_DOCUMENT_MB", DEFAULT_DOCUMENT_MB),
            browser=(browser_mode != "off"),
            browser_mode=browser_mode,
            browser_executable=os.getenv("CRAWLER_BROWSER_EXECUTABLE", "").strip(),
            browser_concurrency=cls._browser_concurrency_from_env(
                os.getenv("CRAWLER_BROWSER_CONCURRENCY", "")
            ),
            ui_port=cls._ui_port_from_env(os.getenv("CRAWLER_UI_PORT", "")),
            app_mcp=os.getenv("CRAWLER_APP_MCP", "").strip().lower() or "auto",
            keep_originals=os.getenv("CRAWLER_KEEP_ORIGINALS", "").strip().lower() or "documents",
            decisions_api=cls._decisions_mode_from_env(os.getenv("CRAWLER_DECISIONS_API", "")),
            decisions_model=os.getenv("CRAWLER_DECISIONS_MODEL", "").strip() or DEFAULT_DECISIONS_MODEL,
            decisions_base_url=(
                os.getenv("CRAWLER_DECISIONS_BASE_URL", "").strip().rstrip("/") or DEFAULT_DECISIONS_BASE_URL
            ),
            decisions_timeout_seconds=cls._decisions_timeout_from_env(os.getenv("CRAWLER_DECISIONS_TIMEOUT", "")),
            openai_web_search=os.getenv("CRAWLER_OPENAI_WEB_SEARCH", "").strip() or "off",
            openai_web_search_model=(
                os.getenv("CRAWLER_OPENAI_WEB_SEARCH_MODEL", "").strip() or DEFAULT_OPENAI_WEB_SEARCH_MODEL
            ),
            openai_web_search_daily_cap=cls._web_search_daily_cap_from_env(
                os.getenv("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP", "")
            ),
            openai_web_search_timeout_seconds=cls._web_search_timeout_from_env(
                os.getenv("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "")
            ),
            web_search_policy=os.getenv("CRAWLER_WEB_SEARCH_POLICY", "").strip() or "fallback",
            ddgs_search=os.getenv("CRAWLER_DDGS_SEARCH", "").strip() or "on",
            webhook_secret=os.getenv("CRAWLER_WEBHOOK_SECRET", "").strip(),
            jobs_path=(Path(raw).resolve() if (raw := os.getenv("CRAWLER_JOBS_PATH", "").strip()) else None),
            max_concurrency=cls._crawl_number_from_env("CRAWLER_MAX_CONCURRENCY", CRAWL_CONCURRENCY),
            per_host_concurrency=cls._crawl_number_from_env("CRAWLER_PER_HOST_CONCURRENCY", CRAWL_PER_HOST),
            job_ttl_hours=cls._crawl_number_from_env("CRAWLER_JOB_TTL_HOURS", CRAWL_TTL_HOURS),
            crawl_interval_ms=cls._crawl_number_from_env("CRAWLER_CRAWL_INTERVAL_MS", CRAWL_INTERVAL_MS),
        )

    @staticmethod
    def _ui_port_from_env(raw: str) -> int:
        raw = raw.strip()
        if not raw:
            return 8766
        if not raw.isascii() or not raw.isdecimal() or not 0 <= int(raw) <= 65535:
            raise ValueError("CRAWLER_UI_PORT must be an integer from 0 to 65535.")
        return int(raw)

    def require_http_token(self) -> str:
        if len(self.bearer_token) < 32 or self.bearer_token.lower().startswith("change-me"):
            raise ValueError("HTTP requires MCP_BEARER_TOKEN with at least 32 characters in .env.")
        return self.bearer_token
