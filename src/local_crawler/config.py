"""Explicit, portable configuration shared by CLI and transports."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


MIB = 1024 * 1024
DEFAULT_DOWNLOAD_MB = 10
MAX_DOWNLOAD_MB = 64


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
    scholarly_contact_email: str = field(default="", repr=False)
    sec_contact_email: str = field(default="", repr=False)
    max_download_bytes: int = DEFAULT_DOWNLOAD_MB * MIB
    # Optional headless Chromium rendering for JavaScript pages; off unless CRAWLER_BROWSER=on.
    browser: bool = False
    browser_executable: str = ""
    ui_port: int = 8766
    app_mcp: str = "auto"
    keep_originals: str = "documents"

    def __post_init__(self):
        if self.profile not in {"lite", "full"}:
            raise ValueError("CRAWLER_PROFILE must be lite or full.")
        if (type(self.max_download_bytes) is not int
                or not MIB <= self.max_download_bytes <= MAX_DOWNLOAD_MB * MIB):
            raise ValueError(f"max_download_bytes must be 1 to {MAX_DOWNLOAD_MB} MiB.")
        if type(self.ui_port) is not int or not 0 <= self.ui_port <= 65535:
            raise ValueError("CRAWLER_UI_PORT must be an integer from 0 to 65535.")
        if self.app_mcp not in {"auto", "off"}:
            raise ValueError("CRAWLER_APP_MCP must be auto or off.")
        if self.keep_originals not in {"documents", "off"}:
            raise ValueError("CRAWLER_KEEP_ORIGINALS must be documents or off.")

    @staticmethod
    def _download_bytes_from_env(raw: str) -> int:
        raw = raw.strip()
        if not raw:
            return DEFAULT_DOWNLOAD_MB * MIB
        # isdecimal() rejects signs, decimals and non-ASCII digit lookalikes that int() would accept.
        if not (raw.isascii() and raw.isdecimal()) or not 1 <= int(raw) <= MAX_DOWNLOAD_MB:
            raise ValueError(f"CRAWLER_MAX_DOWNLOAD_MB must be an integer from 1 to {MAX_DOWNLOAD_MB}.")
        return int(raw) * MIB

    @staticmethod
    def _browser_from_env(raw: str) -> bool:
        value = raw.strip().lower()
        if value in {"", "off", "0", "false", "no"}:
            return False
        if value in {"on", "1", "true", "yes"}:
            return True
        raise ValueError("CRAWLER_BROWSER must be off or on.")

    @classmethod
    def from_env(cls) -> "Settings":
        # The explicit .env in the working directory avoids loading unrelated parent projects.
        load_dotenv(Path.cwd() / ".env", override=False)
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
            scholarly_contact_email=os.getenv("SCHOLARLY_CONTACT_EMAIL", "").strip(),
            sec_contact_email=os.getenv("SEC_CONTACT_EMAIL", "").strip(),
            max_download_bytes=cls._download_bytes_from_env(os.getenv("CRAWLER_MAX_DOWNLOAD_MB", "")),
            browser=cls._browser_from_env(os.getenv("CRAWLER_BROWSER", "")),
            browser_executable=os.getenv("CRAWLER_BROWSER_EXECUTABLE", "").strip(),
            ui_port=cls._ui_port_from_env(os.getenv("CRAWLER_UI_PORT", "")),
            app_mcp=os.getenv("CRAWLER_APP_MCP", "").strip().lower() or "auto",
            keep_originals=os.getenv("CRAWLER_KEEP_ORIGINALS", "").strip().lower() or "documents",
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
