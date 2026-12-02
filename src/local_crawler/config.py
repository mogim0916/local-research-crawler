"""Explicit, portable configuration shared by CLI and transports."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    profile: str = "lite"
    db_path: Path = Path("data/archive.db")
    document_root: Path = Path("inbox")
    bearer_token: str = field(default="", repr=False)
    rss_urls: tuple[str, ...] = ()
    searxng_url: str = ""
    openalex_api_key: str = field(default="", repr=False)
    scholarly_contact_email: str = field(default="", repr=False)
    sec_contact_email: str = field(default="", repr=False)
    max_download_bytes: int = 10 * 1024 * 1024

    def __post_init__(self):
        if self.profile not in {"lite", "full"}:
            raise ValueError("CRAWLER_PROFILE must be lite or full.")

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
            scholarly_contact_email=os.getenv("SCHOLARLY_CONTACT_EMAIL", "").strip(),
            sec_contact_email=os.getenv("SEC_CONTACT_EMAIL", "").strip(),
        )

    def require_http_token(self) -> str:
        if len(self.bearer_token) < 32 or self.bearer_token.lower().startswith("change-me"):
            raise ValueError("HTTP requires MCP_BEARER_TOKEN with at least 32 characters in .env.")
        return self.bearer_token
