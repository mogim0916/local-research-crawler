"""Explicit, portable configuration shared by CLI and transports."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


MIB = 1024 * 1024
DEFAULT_DOWNLOAD_MB = 10
MAX_DOWNLOAD_MB = 64
# (default, minimum, maximum) for integer settings read from the environment.
PROVIDER_TIMEOUT_S = (8, 2, 60)
# Long documents: a recognized PDF may be larger than other downloads; it is read in page
# windows up to a whole-document page cap. The raw cache keeps a long PDF's bytes so later
# windows need not download it again (0 MB disables it).
PDF_DOWNLOAD_MB = (128, 10, 512)
PDF_PAGES = (2000, 300, 5000)
PDF_WINDOW_PAGES = (300, 25, 300)
PDF_WINDOW_SECONDS = (120, 10, 600)
RAW_CACHE_MB = (1024, 0, 8192)
RAW_CACHE_TTL_H = (24, 1, 720)
# Optional OCR of scanned PDF pages (CRAWLER_OCR=on, plus the [ocr] extra and Tesseract).
OCR_MAX_PAGES = (50, 1, 300)
OCR_DPI = (300, 150, 400)
_INT_SETTINGS = {
    "provider_timeout_seconds": ("CRAWLER_PROVIDER_TIMEOUT_S", PROVIDER_TIMEOUT_S),
    "max_pdf_download_mb": ("CRAWLER_MAX_PDF_DOWNLOAD_MB", PDF_DOWNLOAD_MB),
    "max_pdf_pages": ("CRAWLER_MAX_PDF_PAGES", PDF_PAGES),
    "pdf_window_pages": ("CRAWLER_PDF_WINDOW_PAGES", PDF_WINDOW_PAGES),
    "pdf_window_seconds": ("CRAWLER_PDF_WINDOW_SECONDS", PDF_WINDOW_SECONDS),
    "raw_cache_mb": ("CRAWLER_RAW_CACHE_MB", RAW_CACHE_MB),
    "raw_cache_ttl_hours": ("CRAWLER_RAW_CACHE_TTL_H", RAW_CACHE_TTL_H),
    "ocr_max_pages": ("CRAWLER_OCR_MAX_PAGES", OCR_MAX_PAGES),
    "ocr_dpi": ("CRAWLER_OCR_DPI", OCR_DPI),
}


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
    # Optional operator contact (email or https URL) added to the User-Agent for Wikimedia and
    # archive.org only, as their bot policies ask; empty sends no contact anywhere.
    crawler_contact: str = field(default="", repr=False)
    max_download_bytes: int = DEFAULT_DOWNLOAD_MB * MIB
    # Optional headless Chromium rendering for JavaScript pages; off unless CRAWLER_BROWSER=on.
    browser: bool = False
    browser_executable: str = ""
    # Upper bound for one scholarly provider's search call; slower sources report "timeout".
    provider_timeout_seconds: int = PROVIDER_TIMEOUT_S[0]
    max_pdf_download_mb: int = PDF_DOWNLOAD_MB[0]
    max_pdf_pages: int = PDF_PAGES[0]
    pdf_window_pages: int = PDF_WINDOW_PAGES[0]
    pdf_window_seconds: int = PDF_WINDOW_SECONDS[0]
    raw_cache_mb: int = RAW_CACHE_MB[0]
    raw_cache_ttl_hours: int = RAW_CACHE_TTL_H[0]
    # None keeps the cache beside the archive database, in raw-cache/.
    raw_cache_dir: Path | None = None
    ocr: bool = False
    ocr_langs: str = "eng"
    ocr_max_pages: int = OCR_MAX_PAGES[0]
    ocr_dpi: int = OCR_DPI[0]
    tesseract_path: str = ""
    # v0.4 Wave 3 ranking changes (numeric-only query terms, container/front-matter exclusion,
    # book-review penalty, foundational works). Off until the blind measurement gate passes.
    ranking_v04: bool = False
    semantic: bool = False
    semantic_model: Path | None = None

    @property
    def max_pdf_download_bytes(self) -> int:
        """The PDF limit never falls below the ordinary download limit."""
        return max(self.max_pdf_download_mb * MIB, self.max_download_bytes)

    @property
    def raw_cache_path(self) -> Path:
        return self.raw_cache_dir or Path(self.db_path).parent / "raw-cache"

    def __post_init__(self):
        if self.profile not in {"lite", "full"}:
            raise ValueError("CRAWLER_PROFILE must be lite or full.")
        if (type(self.max_download_bytes) is not int
                or not MIB <= self.max_download_bytes <= MAX_DOWNLOAD_MB * MIB):
            raise ValueError(f"max_download_bytes must be 1 to {MAX_DOWNLOAD_MB} MiB.")
        for name, (_, bounds) in _INT_SETTINGS.items():
            _check_range(name, getattr(self, name), bounds)
        from .ocr import LANGS_PATTERN

        if not isinstance(self.ocr_langs, str) or not LANGS_PATTERN.fullmatch(self.ocr_langs):
            raise ValueError("CRAWLER_OCR_LANGS must be Tesseract language codes joined by +, e.g. eng+kor.")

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
    def _int_from_env(name: str, bounds: tuple[int, int, int]) -> int:
        default, low, high = bounds
        raw = os.getenv(name, "").strip()
        if not raw:
            return default
        if not (raw.isascii() and raw.isdecimal()) or not low <= int(raw) <= high:
            raise ValueError(f"{name} must be an integer from {low} to {high}.")
        return int(raw)

    @staticmethod
    def _contact_from_env(raw: str) -> str:
        value = raw.strip()
        if value:
            from .network import contact_user_agent

            contact_user_agent(value)  # raises ValueError with the accepted forms
        return value

    @staticmethod
    def _browser_from_env(raw: str, name: str = "CRAWLER_BROWSER") -> bool:
        value = raw.strip().lower()
        if value in {"", "off", "0", "false", "no"}:
            return False
        if value in {"on", "1", "true", "yes"}:
            return True
        raise ValueError(f"{name} must be off or on.")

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
            crawler_contact=cls._contact_from_env(os.getenv("CRAWLER_CONTACT", "")),
            max_download_bytes=cls._download_bytes_from_env(os.getenv("CRAWLER_MAX_DOWNLOAD_MB", "")),
            browser=cls._browser_from_env(os.getenv("CRAWLER_BROWSER", "")),
            browser_executable=os.getenv("CRAWLER_BROWSER_EXECUTABLE", "").strip(),
            **{name: cls._int_from_env(env, bounds) for name, (env, bounds) in _INT_SETTINGS.items()},
            raw_cache_dir=(Path(raw).resolve() if (raw := os.getenv("CRAWLER_RAW_CACHE_DIR", "").strip())
                           else None),
            ocr=cls._browser_from_env(os.getenv("CRAWLER_OCR", ""), "CRAWLER_OCR"),
            ocr_langs=os.getenv("CRAWLER_OCR_LANGS", "").strip() or "eng",
            tesseract_path=os.getenv("CRAWLER_TESSERACT_PATH", "").strip(),
            ranking_v04=cls._browser_from_env(os.getenv("CRAWLER_RANKING_V04", ""), "CRAWLER_RANKING_V04"),
            semantic=cls._browser_from_env(os.getenv("CRAWLER_SEMANTIC", ""), "CRAWLER_SEMANTIC"),
            semantic_model=(Path(model).resolve() if (model := os.getenv("CRAWLER_SEMANTIC_MODEL", "").strip())
                            else None),
        )

    def require_http_token(self) -> str:
        if len(self.bearer_token) < 32 or self.bearer_token.lower().startswith("change-me"):
            raise ValueError("HTTP requires MCP_BEARER_TOKEN with at least 32 characters in .env.")
        return self.bearer_token


def _check_range(name: str, value, bounds: tuple) -> None:
    _, low, high = bounds
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}.")
