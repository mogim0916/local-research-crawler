"""Explicit, portable configuration shared by CLI and transports."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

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
DEFAULT_LLM_MODEL = "gpt-6-luna"
DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"
OPENAI_HOST = "api.openai.com"
DEFAULT_LLM_DAILY_USD = 1.0
MAX_LLM_USD = 1000.0            # a day, and per million tokens
LLM_EFFORTS = ("none", "low", "medium", "high")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_BROWSER_CONCURRENCY = 3
MAX_BROWSER_CONCURRENCY = 6
# Crawl jobs: (default, maximum)
CRAWL_CONCURRENCY = (8, 64)
CRAWL_PER_HOST = (2, 8)
CRAWL_TTL_HOURS = (24, 720)
CRAWL_INTERVAL_MS = (250, 60_000)
_VISIBLE_ASCII = re.compile(r"[!-~]+")
SEARCH_CREDENTIALS = {
    "naver": ("naver_client_id", "naver_client_secret"),
    "kakao": ("kakao_rest_api_key",),
    "brave": ("brave_search_api_key",),
}
SEARCH_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{1,1024}")
OTHER_CREDENTIALS = ("openai_api_key", "llm_api_key", "openalex_api_key", "semantic_scholar_api_key",
                     "kci_api_key", "springer_nature_api_key", "core_api_key", "bearer_token", "webhook_secret")
_DECIMAL = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,9})?")
_PRICE_FORM = ("CRAWLER_LLM_PRICE must be input/cached/output in US dollars per million tokens, such as 0.10/0.01/0.50, "
               f"each from 0 to {MAX_LLM_USD:g}.")


def _usd(value) -> bool:
    return type(value) in (int, float) and 0 <= value <= MAX_LLM_USD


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
    browser_robots: str = "page"     # all: robots.txt also for the scripts and data that a rendered page loads
    ui_port: int = 8766
    app_mcp: str = "auto"
    app_sharing: str = "on"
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
    # The model that fills schemas and writes summaries. OPENAI_API_KEY goes to api.openai.com only, llm_api_key elsewhere.
    llm: str = "off"
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_model: str = DEFAULT_LLM_MODEL
    llm_api_key: str = field(default="", repr=False)
    llm_effort: str = "low"
    llm_daily_usd: float = DEFAULT_LLM_DAILY_USD
    llm_price: tuple[float, float, float] | None = None     # USD per million input, cached and output tokens
    jobs_path: Path | None = None       # None: jobs.db in the folder below
    # Folder of the files that stay on this PC. None: beside the archive. The installed app sets it, because
    # its archive gets a new folder whenever another PC has saved a newer one.
    local_dir: Path | None = None
    max_concurrency: int = CRAWL_CONCURRENCY[0]
    per_host_concurrency: int = CRAWL_PER_HOST[0]
    job_ttl_hours: int = CRAWL_TTL_HOURS[0]
    crawl_interval_ms: int = CRAWL_INTERVAL_MS[0]
    naver_client_id: str = field(default="", repr=False)
    naver_client_secret: str = field(default="", repr=False)
    kakao_rest_api_key: str = field(default="", repr=False)
    brave_search_api_key: str = field(default="", repr=False)

    def local_path(self, name: str) -> Path:
        # Resolved here, not stored, so replace(settings, db_path=...) moves the default along.
        return (self.local_dir or self.db_path.parent) / name

    @property
    def crawl_jobs_path(self) -> Path:
        return self.jobs_path or self.local_path("jobs.db")

    @property
    def model_usage_path(self) -> Path:
        return self.local_path("model-usage.db")

    def __post_init__(self):
        other_keys = [getattr(self, name) for name in OTHER_CREDENTIALS]
        for fields in SEARCH_CREDENTIALS.values():
            for name in fields:
                value = getattr(self, name)
                if type(value) is not str or (value and not SEARCH_TOKEN.fullmatch(value)):
                    raise ValueError(f"CRAWLER_{name.upper()}에는 공백 없는 ASCII 인증값을 1~1024자로 입력하세요.")
                if value and value in other_keys:
                    raise ValueError(f"CRAWLER_{name.upper()}에 다른 서비스의 인증값을 재사용할 수 없습니다.")
                if value and any(isinstance(text, str) and value in unquote(text)
                                 for text in (self.crawler_contact, self.searxng_url)):
                    raise ValueError("CRAWLER_CONTACT와 SEARXNG_URL에 검색 인증값을 포함할 수 없습니다.")
            other_keys.extend(getattr(self, name) for name in fields)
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
        if self.model_usage_path.resolve() in {Path(self.db_path).resolve(), Path(self.crawl_jobs_path).resolve()}:
            raise ValueError("CRAWLER_DB_PATH and CRAWLER_JOBS_PATH must not be named model-usage.db.")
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
        if self.browser_robots not in {"page", "all"}:
            raise ValueError("CRAWLER_BROWSER_ROBOTS must be page or all.")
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
        if self.app_sharing not in {"on", "off"}:
            raise ValueError("CRAWLER_APP_SHARING에는 on 또는 off를 입력하세요.")
        if self.keep_originals not in {"documents", "off"}:
            raise ValueError("CRAWLER_KEEP_ORIGINALS must be documents or off.")
        if type(self.decisions_api) is bool:
            object.__setattr__(self, "decisions_api", "on" if self.decisions_api else "off")
        elif not isinstance(self.decisions_api, str) or self.decisions_api not in {"auto", "on", "off"}:
            raise ValueError("CRAWLER_DECISIONS_API must be auto, on, or off.")
        for name, limit in (("decisions_model", 64), ("openai_web_search_model", 64), ("llm_model", 200)):
            model = getattr(self, name)
            if not isinstance(model, str) or len(model) > limit or not _VISIBLE_ASCII.fullmatch(model):
                raise ValueError(
                    f"CRAWLER_{name.upper()} must contain 1..{limit} printable ASCII characters without spaces."
                )
        for name in ("decisions_base_url", "llm_base_url"):
            base = getattr(self, name)
            if not isinstance(base, str):
                raise ValueError(f"CRAWLER_{name.upper()} must be a URL string.")
            object.__setattr__(self, name, base := base.strip().rstrip("/"))
            self._validate_base_url(base, f"CRAWLER_{name.upper()}")
        if (type(self.decisions_timeout_seconds) is bool
                or not isinstance(self.decisions_timeout_seconds, (int, float))
                or not math.isfinite(self.decisions_timeout_seconds)
                or not 0.5 <= float(self.decisions_timeout_seconds) <= 30.0):
            raise ValueError("CRAWLER_DECISIONS_TIMEOUT must be a finite number from 0.5 to 30.0.")
        for field_name, env_name in (
            ("openai_web_search", "CRAWLER_OPENAI_WEB_SEARCH"),
            ("ddgs_search", "CRAWLER_DDGS_SEARCH"),
            ("llm", "CRAWLER_LLM"),
        ):
            mode = getattr(self, field_name)
            if type(mode) is bool:
                object.__setattr__(self, field_name, "on" if mode else "off")
            elif not isinstance(mode, str) or mode not in {"on", "off"}:
                raise ValueError(f"{env_name} must be on or off.")
        if not isinstance(self.web_search_policy, str) or self.web_search_policy not in {"fallback", "parallel"}:
            raise ValueError("CRAWLER_WEB_SEARCH_POLICY must be fallback or parallel.")
        if (type(self.openai_web_search_daily_cap) is not int
                or not 1 <= self.openai_web_search_daily_cap <= 10000):
            raise ValueError("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP must be an integer from 1 to 10000.")
        timeout = self.openai_web_search_timeout_seconds
        if (type(timeout) is bool or not isinstance(timeout, (int, float)) or not 0.5 <= timeout <= 25.0):
            raise ValueError("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT must be a finite number from 0.5 to 25.0.")
        if not isinstance(self.llm_api_key, str) or (self.llm_api_key and not _VISIBLE_ASCII.fullmatch(self.llm_api_key)):
            raise ValueError("CRAWLER_LLM_API_KEY must contain printable ASCII characters without spaces.")
        for key in (self.llm_api_key, self.openai_api_key):
            if key and (key == self.llm_model or (len(key) >= 8 and (
                    key in self.llm_model or key in self.llm_base_url))):
                raise ValueError("CRAWLER_LLM_MODEL and CRAWLER_LLM_BASE_URL must not contain an API key.")
        if self.llm_api_key and self.llm_api_key == self.openai_api_key and (
                urlsplit(self.llm_base_url).hostname != OPENAI_HOST):
            raise ValueError("CRAWLER_LLM_API_KEY must differ from OPENAI_API_KEY for other hosts.")
        if self.llm_effort not in LLM_EFFORTS:
            raise ValueError("CRAWLER_LLM_EFFORT must be none, low, medium, or high.")
        if not _usd(self.llm_daily_usd):
            raise ValueError(f"CRAWLER_LLM_DAILY_USD must be a number from 0 to {MAX_LLM_USD:g}.")
        price = self.llm_price
        if price is not None and not (isinstance(price, tuple) and len(price) == 3 and all(map(_usd, price))):
            raise ValueError(_PRICE_FORM)

    @staticmethod
    def _validate_base_url(value: str, env_name: str) -> None:
        if not _VISIBLE_ASCII.fullmatch(value) or len(value) > 2048 or "\\" in value:
            raise ValueError(f"{env_name} must be a valid https:// or loopback http:// URL.")
        try:
            parts = urlsplit(value)
            host = parts.hostname or ""
            if parts.port == 0 or parts.netloc.endswith(":"):
                raise ValueError
        except ValueError:
            raise ValueError(f"{env_name} must be a valid https:// or loopback http:// URL.") from None
        if parts.username is not None or "?" in value or "#" in value:
            raise ValueError(f"{env_name} must not contain credentials, query strings, or fragments.")
        authority = parts.netloc.rsplit(":", 1)[0] if parts.port else parts.netloc
        if not re.fullmatch(r"[a-zA-Z0-9._-]+|\[[0-9a-fA-F:.]+\]", authority):
            raise ValueError(f"{env_name} must have a valid host.")
        if parts.scheme == "https" and host:
            return
        if parts.scheme == "http" and host in LOOPBACK_HOSTS:
            return
        raise ValueError(
            f"{env_name} must use https:// (or http:// for 127.0.0.1, localhost and [::1], this computer)."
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
    def keyed_search_providers(self) -> tuple[str, ...]:
        """Names only, safe for the local installation and desktop status reports."""
        return tuple(name for name, fields in SEARCH_CREDENTIALS.items() if all(getattr(self, key) for key in fields))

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

    @staticmethod
    def _usd_from_env(raw: str, default: float) -> float:
        # The plain notation only: float() would also take "1_000", "nan" and other scripts' digits.
        raw = raw.strip()
        return default if not raw else float(raw) if _DECIMAL.fullmatch(raw) else math.nan

    @classmethod
    def _llm_price_from_env(cls, raw: str) -> tuple[float, ...] | None:
        if not raw.strip():
            return None
        if raw.count("/") != 2:
            raise ValueError(_PRICE_FORM)
        return tuple(cls._usd_from_env(part, math.nan) for part in raw.split("/"))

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
            browser_robots=os.getenv("CRAWLER_BROWSER_ROBOTS", "").strip().lower() or "page",
            ui_port=cls._ui_port_from_env(os.getenv("CRAWLER_UI_PORT", "")),
            app_sharing=os.getenv("CRAWLER_APP_SHARING", "").strip().lower() or "on",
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
            naver_client_id=os.getenv("CRAWLER_NAVER_CLIENT_ID", ""),
            naver_client_secret=os.getenv("CRAWLER_NAVER_CLIENT_SECRET", ""),
            kakao_rest_api_key=os.getenv("CRAWLER_KAKAO_REST_API_KEY", ""),
            brave_search_api_key=os.getenv("CRAWLER_BRAVE_SEARCH_API_KEY", ""),
            llm=os.getenv("CRAWLER_LLM", "").strip().lower() or "off",
            llm_base_url=os.getenv("CRAWLER_LLM_BASE_URL", "").strip() or DEFAULT_LLM_BASE_URL,
            llm_model=os.getenv("CRAWLER_LLM_MODEL", "").strip() or DEFAULT_LLM_MODEL,
            llm_api_key=os.getenv("CRAWLER_LLM_API_KEY", "").strip(),
            llm_effort=os.getenv("CRAWLER_LLM_EFFORT", "").strip().lower() or "low",
            llm_daily_usd=cls._usd_from_env(os.getenv("CRAWLER_LLM_DAILY_USD", ""), DEFAULT_LLM_DAILY_USD),
            llm_price=cls._llm_price_from_env(os.getenv("CRAWLER_LLM_PRICE", "")),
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
