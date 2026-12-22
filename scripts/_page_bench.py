"""Logic of the page-reading comparison; `bench_page_reading.py` is the command line.

Page text is untrusted data: it is measured and stored under a self-ignored folder, never executed,
never written to result rows, logs or reports (only the blinded review file quotes it).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import signal
import statistics
import subprocess
import time
import traceback
import unicodedata
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

ARMS = ("static", "auto", "dynamic", "firecrawl-local", "firecrawl-cloud")
STATUSES = ("ok", "thin", "robots_denied", "challenge", "login", "http_4xx", "http_5xx", "timeout", "dns",
            "tls", "network_error", "refused", "unsupported_type", "parse_error", "render_error",
            "internal_error", "not_attempted")
COLUMNS = ("id", "url", "stratum", "language", "source")
MAX_URLS = 100_000
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_MEASURE_CHARS = 2_000_000
MAX_COVERAGE_CHARS = 500_000
MAX_SENTENCES = 3000
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
CLOUD_ENDPOINT = "https://api.firecrawl.dev/v2/scrape"
CLOUD_PDF_PAGES = 5  # one credit per parsed page, so this is also the most one call may cost


class BenchError(ValueError):
    """A configuration or input problem; the message is for the user."""


class ArmFailure(Exception):
    """An arm's own classified failure. `detail` is a fixed code, never remote text."""

    def __init__(self, status: str, detail: str, final_url: str | None = None):
        super().__init__(f"{status}:{detail}")
        self.status, self.detail, self.final_url = status, detail, final_url


# ---------------------------------------------------------------- input and selection

def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""


def load_urls(path: Path) -> list[dict]:
    """Strict TSV: any malformed row stops the run, so the denominator is never silently smaller."""
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise BenchError("URL 목록 파일이 너무 큽니다.")
    try:
        lines = path.read_text(encoding="utf-8-sig").split("\n")
    except UnicodeDecodeError:
        raise BenchError("URL 목록은 UTF-8 이어야 합니다.") from None
    header = lines[0].rstrip("\r").split("\t")
    if any(header.count(name) != 1 for name in COLUMNS):
        raise BenchError("URL 목록 머리글에 id, url, stratum, language, source 열이 하나씩 있어야 합니다.")
    rows, seen = [], set()
    for number, line in enumerate(lines[1:], start=2):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        cells = line.split("\t")
        if len(cells) != len(header):
            raise BenchError(f"{number}행의 열 개수가 머리글과 다릅니다.")
        row = {name: cells[header.index(name)].strip() for name in COLUMNS}
        if not row["id"] or not row["url"]:
            raise BenchError(f"{number}행의 id 또는 url 이 비어 있습니다.")
        if row["id"] in seen:
            raise BenchError(f"{number}행의 id 가 중복됩니다.")
        seen.add(row["id"])
        rows.append(row)
        if len(rows) > MAX_URLS:
            raise BenchError(f"URL 은 {MAX_URLS}개까지입니다.")
    return rows


def parse_shard(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"([0-9]{1,4})/([0-9]{1,4})", value or "")
    if not match or not 1 <= int(match[1]) <= int(match[2]):
        raise BenchError("--shard 는 i/n 형식이며 1 <= i <= n 이어야 합니다.")
    return int(match[1]), int(match[2])


def in_shard(url: str, shard: tuple[int, int]) -> bool:
    """Split by host, not by row, so two shards running at once never visit the same host."""
    key = host_of(url) or url
    digest = hashlib.sha256(key.encode("utf-8", "replace")).digest()
    return int.from_bytes(digest[:8], "big") % shard[1] == shard[0] - 1


# ---------------------------------------------------------------- measures

_PLACEHOLDER = re.compile(r"loading\s*(\.{3}|…)|please\s+wait|로딩\s*중|불러오는\s*중|読み込み中|加载中", re.I)
_LINK = re.compile(r"(?<!!)\[([^\[\]]{0,500})\]\(\s*(?:[^()\s]|\([^()\s]{0,300}\)){0,2000}(?:\s+\"[^\"\n]{0,500}\")?\s*\)")
_IMAGE = re.compile(r"!\[[^\[\]]{0,500}\]\((?:[^()\s]|\([^()\s]{0,300}\)){0,4000}(?:\s+\"[^\"\n]{0,500}\")?\)")
_AUTOLINK = re.compile(r"<https?://[^<>\s]{1,2000}>")
_DELIMITER = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_WORD = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]|[^\W\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+")


def _visible_text(markdown: str) -> str:
    """What a reader sees: link labels without their addresses, and no image markup."""
    return _AUTOLINK.sub(" ", _LINK.sub(lambda match: match[1], _IMAGE.sub(" ", markdown)))


def measure(markdown: str) -> dict:
    """Ground-truth-free facts about one extraction. None of them is a quality verdict."""
    text = markdown[:MAX_MEASURE_CHARS]
    headings = tables = 0
    fence = None
    previous = ""
    repeated: Counter = Counter()
    for line in text.split("\n"):
        stripped = line.strip()
        marker = stripped[:3]
        if marker in {"```", "~~~"}:
            fence = None if fence == marker else fence or marker
            previous = ""
            continue
        if fence is None:
            if re.match(r" {0,3}#{1,6}(\s|$)", line):
                headings += 1
            if "|" in stripped and "|" in previous and "-" in stripped and _DELIMITER.match(line):
                tables += 1
        if len(stripped) >= 10:
            repeated[stripped] += 1
        previous = stripped
    visible = _visible_text(text)
    plain = _IMAGE.sub(" ", text)
    labels = [match[1] for match in _LINK.finditer(plain)]
    autolinks = len(_AUTOLINK.findall(plain))
    visible_chars = sum(map(len, visible.split()))
    link_chars = sum(len("".join(label.split())) for label in labels)
    return {
        "characters": len(markdown),
        "nonspace_characters": sum(map(len, text.split())),
        "visible_characters": visible_chars,
        "words": sum(1 for _ in _WORD.finditer(visible)),
        "headings": headings,
        "tables": tables,
        "links": len(labels) + autolinks,
        "link_text_share": round(min(1.0, link_chars / visible_chars), 4) if visible_chars else 0.0,
        "repeated_lines": sum(count - 1 for count in repeated.values()),
        "replacement_characters": text.count("\ufffd"),
        "placeholders": len(_PLACEHOLDER.findall(text)),
        "measure_truncated": len(markdown) > MAX_MEASURE_CHARS,
    }


def _plain_text(markdown: str) -> str:
    text = unicodedata.normalize("NFKC", markdown[:MAX_COVERAGE_CHARS])
    text = _IMAGE.sub(" ", text)
    text = _LINK.sub(lambda match: match[1], text)
    text = re.sub(r"<https?://[^<>\s]{1,2000}>|</?[A-Za-z][^<>\n]{0,500}>", " ", text)
    # List and quote markers would otherwise glue a number onto the sentence in one arm only.
    return re.sub(r"(?m)^[ \t]*(?:[>#]+[ \t]*)*(?:(?:[-+*]|[0-9]{1,3}[.)])[ \t]+)?", "", text)


def _squash(text: str) -> str:
    """Letters and digits only: spacing, punctuation and Markdown marks cannot cause a mismatch."""
    text = re.sub(r"(?<=[0-9])\.(?=[0-9])", "point", text.casefold())
    return "".join(char for char in text if char.isalnum())


def sentences(markdown: str, minimum: int = 8) -> list[str]:
    parts = re.split(r"\n|\||(?<=[.!?。！？])\s+|(?<=[。！？])", _plain_text(markdown))
    found = dict.fromkeys(squashed for part in parts if len(squashed := _squash(part)) >= minimum)
    return list(found)[:MAX_SENTENCES]


def coverage(source: str, other: str) -> float | None:
    """Share of source's sentences present in other; None when source has nothing comparable."""
    wanted = sentences(source)
    if not wanted:
        return None
    haystack = _squash(_plain_text(other))
    return round(sum(1 for sentence in wanted if sentence in haystack) / len(wanted), 4)


# ---------------------------------------------------------------- status mapping

_LOGIN_URL = re.compile(r"/(log-?in|sign-?in|sso|nidlogin|member/login|auth/login)([./?_-]|$)", re.I)
_LOGIN_TEXT = re.compile(
    r"로그인(이|을)?\s*(필요|해\s*주|하세요|후\s*(이용|열람))|(sign|log)\s?in\s+to\s+(continue|read|view|access)"
    r"|please\s+(sign|log)\s?in", re.I)
_CHALLENGE_TEXT = re.compile(
    r"just a moment|verify(ing)? (that )?you are (a )?human|checking your browser|are you a robot"
    r"|자동\s*입력\s*방지|로봇이\s*아닙니다", re.I)
_CODES = {
    "robots_disallowed": "robots_denied", "robots_unavailable": "robots_denied",
    "robots_pacing_limit": "robots_denied", "dns_error": "dns", "tls_error": "tls", "timeout": "timeout",
    "non_public_destination": "refused", "too_large": "refused", "download_byte_limit": "refused",
    "redirect_error": "network_error", "redirect_out_of_scope": "network_error",
    "partial_response": "network_error", "network_error": "network_error", "decode_error": "parse_error",
}


def _http_status(code: int) -> str:
    return "login" if code == 401 else "http_5xx" if code >= 500 else "http_4xx"


def location_of(exc: BaseException) -> str:
    """File, line and function of the raise, without the message (it may quote page text)."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "unknown"
    frame = frames[-1]
    return f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}"


def classify_error(exc: BaseException) -> tuple[str, str]:
    """(status, fixed detail code) for anything an arm may raise."""
    if isinstance(exc, ArmFailure):
        return exc.status, exc.detail
    if isinstance(exc, TimeoutError):
        return "timeout", "harness_or_library_timeout"
    message = str(exc)
    lowered = message.lower()
    code = getattr(exc, "code", None)
    http = getattr(exc, "status_code", None)
    if isinstance(exc, ValueError):
        if isinstance(code, str) and code in _CODES:
            return _CODES[code], code
        if isinstance(http, int) and http >= 400:
            return _http_status(http), f"http_{http}"
        if rendered := re.search(r"HTTP ([45]\d\d) while", message):
            return _http_status(int(rendered[1])), f"http_{rendered[1]}"
        if "robots" in lowered:
            return "robots_denied", "robots"
        if any(term in lowered for term in ("bot challenge", "verification page")) or "봇 확인" in message:
            return "challenge", "challenge_detected"
        if "unsupported content type" in lowered or "unsupported_document_format" in lowered:
            return "unsupported_type", "unsupported_content"
        if "time limit" in lowered or "timed out" in lowered or "한도를 넘겨" in message:
            return "timeout", "time_limit"
        if type(exc).__name__.startswith("Browser"):
            return "render_error", type(exc).__name__
        if "추출할 본문이 없습니다" in message or "추출할 텍스트가 없습니다" in message \
                or type(exc).__name__ == "EmptyPDFTextError":
            return "thin", "render_failed" if "재시도에 실패" in message else "empty_extraction"
        if "렌더" in message or "브라우저" in message:
            return "render_error", type(exc).__name__
        if "download limit" in lowered or "size limit" in lowered or "input limit" in lowered:
            return "refused", "size_limit"
        if type(exc).__name__ == "CrawlerNetworkError":
            return "network_error", "unclassified_network"
        return "parse_error", type(exc).__name__
    return "internal_error", type(exc).__name__


def classify_text(markdown: str, url: str, final_url: str, thin_chars: int) -> tuple[str, str | None]:
    """Status of a returned text. Login and challenge are only claimed for short pages."""
    stripped = _PLACEHOLDER.sub(" ", markdown[:MAX_MEASURE_CHARS])
    # A page of bare addresses is not text: some tools keep every image and link target.
    size = sum(map(len, _visible_text(stripped).split()))
    short = size < max(1500, thin_chars)
    if short and _CHALLENGE_TEXT.search(markdown[:5000]):
        return "challenge", "challenge_text"
    moved_to_login = bool(_LOGIN_URL.search(final_url or "")) and not _LOGIN_URL.search(url)
    if short and (moved_to_login or _LOGIN_TEXT.search(markdown[:5000])):
        return "login", "login_url" if moved_to_login else "login_text"
    if size < thin_chars:
        return "thin", "short_text"
    return "ok", None


# ---------------------------------------------------------------- pacing

class HostPacer:
    """One call at a time per host, and a minimum gap between the end of one and the next start."""

    def __init__(self, interval: float, *, clock=time.monotonic, sleep=asyncio.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self._locks: dict[str, asyncio.Lock] = {}
        self._ready: dict[str, float] = {}

    @asynccontextmanager
    async def slot(self, host: str):
        async with self._locks.setdefault(host, asyncio.Lock()):
            while (remaining := self._ready.get(host, float("-inf")) - self.clock()) > 0:
                await self.sleep(remaining)
            try:
                yield
            finally:
                self._ready[host] = self.clock() + self.interval


# ---------------------------------------------------------------- arms
# Each arm is `await arm(url) -> {"markdown", "final_url", "rendering"?, "credits"?}` or raises.

class ServiceArm:
    def __init__(self, service, mode: str):
        self.service, self.mode = service, mode

    async def __call__(self, url: str) -> dict:
        result = await self.service.scrape_url(url, mode=self.mode, ttl_hours=0)
        markdown = result.get("markdown") or ""
        if result.get("truncated") or result.get("next_offset") is not None:
            # The response is a window; compare the whole saved extraction like the other arms.
            stored = self.service.archive.get_stored(result["url"], 10**12)
            if not stored:
                raise ArmFailure("internal_error", "full_text_unavailable")
            markdown = stored.get("markdown") or ""
        return {"markdown": markdown, "final_url": result.get("final_url") or url,
                "rendering": result.get("rendering")}


def _child_env() -> dict:
    """The external binary gets no secrets from this shell, and is told not to use the cloud."""
    secret = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|COOKIE|AUTH", re.I)
    env = {name: value for name, value in os.environ.items() if not secret.search(name)}
    env.update(FIRECRAWL_CLOUD="off", PYTHONUTF8="1")
    return env


def _kill_tree(process) -> None:
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except (OSError, ProcessLookupError):
        pass


class LocalBinaryArm:
    """`<command...> <args...>` with `{url}` substituted; stdout is Markdown or a JSON envelope."""

    def __init__(self, command: list[str], args: list[str] | None = None):
        self.command, self.args = list(command), list(args or ["scrape", "{url}"])
        if Path(self.command[0]).suffix.lower() in {".bat", ".cmd"}:
            # cmd.exe would re-parse `&` and friends inside an untrusted URL.
            raise BenchError(".bat/.cmd 래퍼는 사용할 수 없습니다. 실행 파일 경로를 지정하세요.")
        if not any("{url}" in item for item in self.args):
            raise BenchError("firecrawl-local 인자에 {url} 이 필요합니다.")

    async def __call__(self, url: str) -> dict:
        if not url.lower().startswith(("http://", "https://")):
            raise ArmFailure("refused", "not_http")
        # An empty working directory keeps the other tool from picking up this project's .env.
        with TemporaryDirectory(prefix="page-bench-arm-", ignore_cleanup_errors=True) as directory:
            return await self._run(url, directory)

    async def _run(self, url: str, directory: str) -> dict:
        process = await asyncio.create_subprocess_exec(
            *self.command, *[item.replace("{url}", url) for item in self.args],
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=_child_env(), cwd=directory, start_new_session=os.name != "nt")

        async def read(stream, keep):
            data = bytearray()
            while chunk := await stream.read(65536):
                data.extend(chunk)
                if len(data) > MAX_OUTPUT_BYTES:
                    if keep:
                        raise ArmFailure("refused", "output_too_large")
                    del data[:-65536]
            return bytes(data)

        try:
            out, err = await asyncio.gather(read(process.stdout, True), read(process.stderr, False))
            await process.wait()
        finally:
            _kill_tree(process)
            try:
                await asyncio.wait_for(process.wait(), 10)
            except TimeoutError:
                pass
        if process.returncode:
            raise ArmFailure(*_external_failure(err.decode("utf-8", "replace")))
        return _parse_output(out.decode("utf-8", "replace"), url)


def _external_failure(text: str) -> tuple[str, str]:
    """Best-effort reading of another tool's error words; unknown stays unknown."""
    lowered = text[-8000:].lower()
    if code := re.search(r"(?:http|status(?: code)?)\D{0,3}([45]\d\d)\b", lowered):
        return _http_status(int(code[1])), "external_http"
    for terms, status in ((("robots",), "robots_denied"), (("captcha", "challenge"), "challenge"),
                          (("timeout", "timed out"), "timeout"), (("enotfound", "dns", "resolve"), "dns"),
                          (("certificate", "ssl", "tls"), "tls"), (("unsupported",), "unsupported_type")):
        if any(term in lowered for term in terms):
            return status, "external_message"
    return "render_error", "external_exit"


def _parse_output(text: str, url: str) -> dict:
    if not text.lstrip().startswith("{"):
        return {"markdown": text, "final_url": url}
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        raise ArmFailure("parse_error", "bad_json") from None
    data = value.get("data") if isinstance(value.get("data"), dict) else value
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    final = metadata.get("url") or metadata.get("sourceURL")
    final = final if isinstance(final, str) else url
    status = metadata.get("statusCode")
    if type(status) is int and status >= 400:
        raise ArmFailure(_http_status(status), f"http_{status}", final)
    if value.get("success") is False:
        raise ArmFailure(*_external_failure(str(value.get("error", ""))), final)
    if not isinstance(data.get("markdown"), str):
        raise ArmFailure("parse_error", "no_markdown", final)
    return {"markdown": data["markdown"], "final_url": final}


class CreditLedger:
    """Append-only spend record, written before each request so a killed run cannot forget a charge."""

    def __init__(self, directory: Path, name: str, cap: int):
        self.path, self.cap = directory / f"credits-{name}.jsonl", cap
        self.spent = sum(row.get("credits", 0) for path in directory.glob("credits-*.jsonl")
                         for row in read_jsonl(path) if type(row.get("credits")) is int)

    def add(self, amount: int) -> None:
        self.spent += amount
        append_jsonl(self.path, {"credits": amount})

    def reserve(self, amount: int) -> bool:
        if self.spent + amount > self.cap:
            return False
        self.add(amount)
        return True


class CloudArm:
    """Firecrawl's hosted scrape. No stealth proxy, no redirects with the key, no remote error text kept."""

    def __init__(self, key: str, ledger: CreditLedger, *, transport=None, endpoint: str = CLOUD_ENDPOINT):
        if not key or not key.isascii() or not key.isprintable():
            raise BenchError("FIRECRAWL_API_KEY 환경 변수가 없거나 형식이 잘못되었습니다.")
        self._key, self.ledger, self.endpoint = key, ledger, endpoint
        self._stopped = None
        self._client = httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                         timeout=httpx.Timeout(120.0))

    async def aclose(self):
        await self._client.aclose()

    def redact(self, text: str) -> str:
        return text.replace(self._key, "[redacted]")

    async def __call__(self, url: str) -> dict:
        if self._stopped:
            raise ArmFailure("not_attempted", self._stopped)
        # A PDF may cost one credit per parsed page, so reserve the most this call can cost.
        if not self.ledger.reserve(CLOUD_PDF_PAGES):
            raise ArmFailure("not_attempted", "credit_cap")
        payload = {"url": url, "formats": ["markdown"], "onlyMainContent": True, "maxAge": 0, "proxy": "basic",
                   "parsers": [{"type": "pdf", "maxPages": CLOUD_PDF_PAGES}]}
        body = bytearray()
        try:
            async with self._client.stream("POST", self.endpoint, json=payload,
                                           headers={"Authorization": f"Bearer {self._key}"}) as response:
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_OUTPUT_BYTES:
                        raise ArmFailure("refused", "output_too_large")
        except httpx.TimeoutException:
            raise ArmFailure("timeout", "cloud_api_timeout") from None
        except httpx.HTTPError:
            # The exception retains the request, including the key; keep nothing of it.
            raise ArmFailure("not_attempted", "cloud_api_unreachable") from None
        try:
            value = json.loads(body)
            value = value if isinstance(value, dict) else {}
        except (ValueError, RecursionError):
            value = {}
        data = value.get("data") if isinstance(value.get("data"), dict) else {}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        used = metadata.get("creditsUsed")
        if type(used) is int and 0 <= used <= 1000:
            self.ledger.add(used - CLOUD_PDF_PAGES)
        status = response.status_code
        if status in {401, 402, 403, 429}:
            # The API refused us, not the page: leave these URLs to a later run.
            if status != 429:
                self._stopped = f"cloud_api_{status}"
            raise ArmFailure("not_attempted", f"cloud_api_{status}")
        if status != 200 or value.get("success") is not True:
            code = str(value.get("code", "")).upper()
            for term, mapped in (("DNS", "dns"), ("SSL", "tls"), ("TIMEOUT", "timeout"),
                                 ("UNSUPPORTED", "unsupported_type")):
                if term in code:
                    raise ArmFailure(mapped, f"cloud_api_{status}")
            mapped = "timeout" if status == 408 else "render_error"
            raise ArmFailure(mapped, f"cloud_api_{status}")
        output = _parse_output(json.dumps(value), url)
        output["markdown"] = self.redact(output["markdown"])
        output["final_url"] = self.redact(output["final_url"])
        output["credits"] = used if type(used) is int else CLOUD_PDF_PAGES
        return output


# ---------------------------------------------------------------- result files

def read_jsonl(path: Path):
    """Skip damaged lines (a kill in mid-write) instead of losing the whole file."""
    if not path.is_file():
        return
    with path.open("rb") as stream:
        for line in stream:
            try:
                value = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                yield value


def append_jsonl(path: Path, value: dict) -> None:
    line = (json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
    with path.open("a+b") as stream:
        if stream.tell():
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                line = b"\n" + line  # close a half-written row so it cannot swallow this one
        stream.write(line)
        stream.flush()


def load_results(out: Path) -> dict[tuple[str, str], dict]:
    """One row per (id, arm): a finished row beats not_attempted, otherwise the latest wins."""
    found: dict[tuple[str, str], dict] = {}
    for path in sorted(out.glob("results-*.jsonl")):
        for row in read_jsonl(path):
            if row.get("status") not in STATUSES or not isinstance(row.get("id"), str) \
                    or row.get("arm") not in ARMS:
                continue
            key = row["id"], row["arm"]
            if row["status"] != "not_attempted" or found.get(key, {}).get("status", "not_attempted") == "not_attempted":
                found[key] = row
    return found


def load_selection(out: Path) -> tuple[dict[str, dict], dict[tuple[str, str], None]]:
    items, keys = {}, {}
    for path in sorted(out.glob("selection-*.jsonl")):
        for row in read_jsonl(path):
            if row.get("arm") in ARMS and all(isinstance(row.get(name), str) for name in COLUMNS):
                items[row["id"]] = {name: row[name] for name in COLUMNS}
                keys[row["id"], row["arm"]] = None
    return items, keys


def private_folder(path: Path) -> Path:
    """A folder that ignores itself, so page text cannot be committed by accident."""
    path.mkdir(parents=True, exist_ok=True)
    (path / ".gitignore").write_text("*\n", encoding="utf-8")
    return path


def save_page(out: Path, markdown: str) -> str:
    data = markdown.encode("utf-8", "replace")
    digest = hashlib.sha256(data).hexdigest()
    folder = private_folder(out / "pages")
    target = folder / f"{digest}.md"
    if not target.is_file() or target.stat().st_size != len(data):
        temporary = folder / f"{digest}.{os.getpid()}.tmp"
        temporary.write_bytes(data)
        os.replace(temporary, target)
    return digest


def load_page(out: Path, digest) -> str | None:
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    try:
        data = (out / "pages" / f"{digest}.md").read_bytes()
    except OSError:
        return None
    return data.decode("utf-8", "replace") if hashlib.sha256(data).hexdigest() == digest else None


# ---------------------------------------------------------------- run

async def _bounded(call, seconds: float, grace: float = 10.0):
    """A hard limit even if the callee is slow to honour cancellation; it is then left behind."""
    task = asyncio.ensure_future(call)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
        if done:
            return task.result()
        raise TimeoutError
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=grace)
        if task.done() and not task.cancelled():
            task.exception()  # retrieved, so an abandoned failure is not printed with page data


class Runner:
    def __init__(self, out: Path, arms: dict, precheck, *, shard=(1, 1), interval=1.5, concurrency=4,
                 per_host_cap=20, timeout=90.0, budget=None, thin_chars=200, clock=time.monotonic,
                 sleep=asyncio.sleep, progress=None):
        if not arms or any(name not in ARMS for name in arms):
            raise BenchError("알 수 없는 비교 대상이거나 비어 있습니다.")
        if not (interval >= 1.5 and 1 <= concurrency <= 32 and 1 <= per_host_cap <= MAX_URLS
                and 0 < timeout <= 600 and (budget is None or budget > 0) and thin_chars >= 1):
            raise BenchError("간격은 1.5초 이상, 동시 실행은 1~32, 제한 시간은 600초 이하의 양수여야 합니다.")
        self.out, self.arms, self.precheck, self.shard = out, arms, precheck, shard
        self.concurrency, self.per_host_cap, self.timeout = concurrency, per_host_cap, timeout
        self.budget, self.thin_chars, self.clock = budget, thin_chars, clock
        self.pacer = HostPacer(interval, clock=clock, sleep=sleep)
        self.progress = progress or (lambda message: None)
        self.results_path = out / "results-{}of{}.jsonl".format(*shard)
        self.written: dict[tuple[str, str], dict] = {}

    def _record(self, item: dict, arm: str, status: str, detail=None, **extra) -> None:
        key = item["id"], arm
        previous = self.written.get(key)
        if status == "not_attempted" and previous is not None:
            return  # one row per URL and arm is enough to say it was not tried
        row = {"v": 1, "id": item["id"], "arm": arm, "url": item["url"], "host": host_of(item["url"]),
               "stratum": item["stratum"], "language": item["language"], "source": item["source"],
               "status": status, "detail": detail,
               "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **extra}
        append_jsonl(self.results_path, row)
        self.written[key] = row

    def _prepare(self, items: list[dict]) -> list[dict]:
        self.out.mkdir(parents=True, exist_ok=True)
        old_items, old_keys = load_selection(self.out)
        chosen = [item for item in items if in_shard(item["url"], self.shard)]
        for item in chosen:
            if item["id"] in old_items and old_items[item["id"]]["url"] != item["url"]:
                raise BenchError(f"id {item['id']} 의 URL 이 이전 실행과 다릅니다. 새 출력 폴더를 쓰세요.")
        selection = self.out / "selection-{}of{}.jsonl".format(*self.shard)
        for item in chosen:
            for arm in self.arms:
                if (item["id"], arm) not in old_keys:
                    append_jsonl(selection, {**item, "arm": arm})
        self.written = load_results(self.out)
        return chosen

    async def run(self, items: list[dict]) -> dict:
        chosen = self._prepare(items)
        hosts: dict[str, list[dict]] = {}
        for item in chosen:
            hosts.setdefault(host_of(item["url"]), []).append(item)
        deadline = None if self.budget is None else self.clock() + self.budget
        gate = asyncio.Semaphore(self.concurrency)
        tasks = [asyncio.create_task(self._host(host, rows, gate, deadline)) for host, rows in hosts.items()]
        interrupted = False
        reason = "not_reached"
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            interrupted, reason = True, "interrupted"
            current = asyncio.current_task()
            while current is not None and current.cancelling():
                current.uncancel()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for item in chosen:
                for arm in self.arms:
                    self._record(item, arm, "not_attempted", reason)
        counts = Counter(self.written[item["id"], arm]["status"] for item in chosen for arm in self.arms)
        return {"urls": len(chosen), "rows": sum(counts.values()), "statuses": dict(counts),
                "interrupted": interrupted}

    async def _host(self, host: str, rows: list[dict], gate, deadline) -> None:
        for position, item in enumerate(rows):
            pending = [arm for arm in self.arms
                       if self.written.get((item["id"], arm), {}).get("status", "not_attempted") == "not_attempted"]
            if not pending:
                continue
            if position >= self.per_host_cap:
                for arm in pending:
                    self._record(item, arm, "not_attempted", "host_cap")
                continue
            # Robots and the public-address check come before any reader, including external ones.
            refusal = await self._paced(host, gate, deadline, lambda url=item["url"]: self.precheck(url))
            for arm in pending:
                if refusal[0] == "budget":
                    self._record(item, arm, "not_attempted", "time_budget")
                elif refusal[0] == "error":
                    self._failure(item, arm, refusal[1], refusal[2], stage="precheck")
                else:
                    await self._attempt(host, item, arm, gate, deadline)
            self.progress(f"{item['id']} 완료")

    async def _paced(self, host, gate, deadline, call):
        """("ok", value, seconds) | ("error", exc, seconds) | ("budget", None, 0)."""
        if deadline is not None and self.clock() >= deadline:
            return "budget", None, 0  # nothing will be sent, so there is nothing to space out
        async with self.pacer.slot(host):
            # The global slot is taken after the host wait, so a paced sleep holds nobody else up.
            async with gate:
                limit = self.timeout
                if deadline is not None:
                    limit = min(limit, deadline - self.clock())
                    if limit <= 0:
                        return "budget", None, 0
                started = self.clock()
                try:
                    return "ok", await _bounded(call(), limit), self.clock() - started
                except Exception as exc:
                    if isinstance(exc, TimeoutError) and limit < self.timeout:
                        return "budget", None, 0
                    return "error", exc, self.clock() - started

    def _failure(self, item, arm, exc, seconds, **extra) -> None:
        status, detail = classify_error(exc)
        final = getattr(exc, "final_url", None)
        self._record(item, arm, status, detail, seconds=round(seconds, 2), error_type=type(exc).__name__,
                     error_location=location_of(exc), **({"final_url": final} if final else {}), **extra)

    async def _attempt(self, host, item, arm, gate, deadline) -> None:
        url = item["url"]
        kind, value, seconds = await self._paced(host, gate, deadline, lambda: self.arms[arm](url))
        if kind == "budget":
            self._record(item, arm, "not_attempted", "time_budget")
            return
        if kind == "error":
            self._failure(item, arm, value, seconds)
            return
        try:
            markdown = value["markdown"]
            final = value.get("final_url") or url
            status, detail = classify_text(markdown, url, final, self.thin_chars)
            extra = {"final_url": final, "rendering": value.get("rendering"), "seconds": round(seconds, 2),
                     "measures": measure(markdown), "markdown_sha256": save_page(self.out, markdown)}
            if "credits" in value:
                extra["credits"] = value["credits"]
        except OSError:
            raise  # a full or unwritable disk must stop the run, not become a page result
        except Exception as exc:
            self._failure(item, arm, exc, seconds)
            return
        self._record(item, arm, status, detail, **extra)


# ---------------------------------------------------------------- report

def _summary(rows: list[dict]) -> dict:
    counts = Counter(row["status"] for row in rows)
    result = {"selected": len(rows), "statuses": {name: counts[name] for name in STATUSES if counts[name]},
              "ok": counts["ok"], "ok_share": round(counts["ok"] / len(rows), 4) if rows else None}
    good = [row for row in rows if row["status"] == "ok" and isinstance(row.get("measures"), dict)]
    if good:
        result["median_of_ok"] = {name: statistics.median(row["measures"].get(name, 0) for row in good)
                                  for name in ("characters", "words", "headings", "tables", "links",
                                               "link_text_share", "repeated_lines",
                                               "replacement_characters", "placeholders")}
    return result


def build_report(out: Path, worst: int = 30) -> dict:
    items, keys = load_selection(out)
    if not keys:
        raise BenchError("이 폴더에는 선택 기록이 없습니다. 먼저 run 을 실행하세요.")
    results = load_results(out)
    arms = [arm for arm in ARMS if any(key[1] == arm for key in keys)]
    table: dict[str, dict[str, dict]] = {arm: {} for arm in arms}
    for identifier, arm in keys:
        table[arm][identifier] = results.get((identifier, arm)) or {
            "id": identifier, "arm": arm, "status": "not_attempted", "detail": "no_row"}
    report = {"urls": len(items), "arms": {}, "pairs": []}
    for arm in arms:
        rows = table[arm]
        report["arms"][arm] = {"all": _summary(list(rows.values()))}
        for group in ("stratum", "language"):
            names = sorted({items[identifier][group] for identifier in rows})
            report["arms"][arm][group] = {
                name: _summary([row for identifier, row in rows.items() if items[identifier][group] == name])
                for name in names}
    for index, first in enumerate(arms):
        for second in arms[index + 1:]:
            report["pairs"].append(_pair(out, items, first, second, table[first], table[second], worst))
    return report


def _pair(out, items, first, second, left, right, worst) -> dict:
    counts = Counter(both_ok=0, only_first_ok=0, only_second_ok=0, neither_ok=0)
    forward, backward, differences = [], [], []
    for identifier in sorted(left.keys() & right.keys()):
        a, b = left[identifier], right[identifier]
        a_ok, b_ok = a["status"] == "ok", b["status"] == "ok"
        counts["both_ok" if a_ok and b_ok else "only_first_ok" if a_ok
               else "only_second_ok" if b_ok else "neither_ok"] += 1
        a_text, b_text = load_page(out, a.get("markdown_sha256")), load_page(out, b.get("markdown_sha256"))
        a_in_b = b_in_a = None
        if a_text is not None and b_text is not None:
            a_in_b, b_in_a = coverage(a_text, b_text), coverage(b_text, a_text)
            if a_in_b is not None:
                forward.append(a_in_b)
            if b_in_a is not None:
                backward.append(b_in_a)
        shares = [value for value in (a_in_b, b_in_a) if value is not None]
        if a_ok != b_ok or (shares and min(shares) < 1):
            differences.append({
                "id": identifier, "url": items[identifier]["url"], "first_status": a["status"],
                "second_status": b["status"], "first_in_second": a_in_b, "second_in_first": b_in_a,
                "first_characters": (a.get("measures") or {}).get("characters"),
                "second_characters": (b.get("measures") or {}).get("characters")})
    differences.sort(key=lambda row: (
        (row["first_status"] == "ok") == (row["second_status"] == "ok"),
        min((v for v in (row["first_in_second"], row["second_in_first"]) if v is not None), default=1.0),
        -max(row["first_characters"] or 0, row["second_characters"] or 0)))

    def stats(values):
        if not values:
            return {"compared": 0}
        return {"compared": len(values), "mean": round(statistics.fmean(values), 4),
                "median": round(statistics.median(values), 4)}

    return {"first": first, "second": second, "compared": len(left.keys() & right.keys()), **counts,
            "first_in_second": stats(forward), "second_in_first": stats(backward),
            "worst": differences[:worst]}


def _cell(value) -> str:
    return "-" if value is None else str(value).replace("|", "%7C").replace("\n", " ")[:200]


def _md_table(header: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header),
            *["| " + " | ".join(map(_cell, row)) + " |" for row in rows], ""]


def render_markdown(report: dict) -> str:
    used = [name for name in STATUSES
            if any(name in data["all"]["statuses"] for data in report["arms"].values())]
    lines = ["# 페이지 읽기 비교 결과", "",
             f"선택한 URL {report['urls']}개. 모든 비율의 분모는 선택한 URL 전체이며 미시도도 포함합니다.",
             "정답이 없는 지표이므로 `ok` 는 본문이 기준 길이 이상 나왔다는 뜻이고 정확성 판정이 아닙니다.", ""]
    for group, title in (("all", "전체"), ("stratum", "층별"), ("language", "언어별")):
        rows = []
        for arm, data in report["arms"].items():
            entries = {"전체": data["all"]} if group == "all" else data[group]
            for name, summary in entries.items():
                rows.append([arm, name, summary["selected"], summary["ok_share"],
                             *[summary["statuses"].get(status, 0) for status in used]])
        lines += [f"## {title}", "", *_md_table(["대상", "구분", "분모", "ok 비율", *used], rows)]
    lines += ["## 짝 비교", "", *_md_table(
        ["첫째", "둘째", "비교", "둘 다 ok", "첫째만", "둘째만", "둘 다 아님",
         "첫째 문장이 둘째에 (평균/건수)", "둘째 문장이 첫째에 (평균/건수)"],
        [[p["first"], p["second"], p["compared"], p["both_ok"], p["only_first_ok"], p["only_second_ok"],
          p["neither_ok"], *[f"{p[k].get('mean', '-')} / {p[k]['compared']}"
                             for k in ("first_in_second", "second_in_first")]] for p in report["pairs"]])]
    for pair in report["pairs"]:
        lines += [f"## 가장 크게 다른 페이지: {pair['first']} 대 {pair['second']}", "", *_md_table(
            ["id", "URL", "첫째 상태", "둘째 상태", "첫째→둘째", "둘째→첫째", "첫째 글자", "둘째 글자"],
            [[row[k] for k in ("id", "url", "first_status", "second_status", "first_in_second",
                               "second_in_first", "first_characters", "second_characters")]
             for row in pair["worst"]])]
    return "\n".join(lines)


def write_review(out: Path, seed: int, samples: int = 40, max_chars: int = 4000) -> int:
    """Blinded side-by-side texts. Arm names go only into review-key.json."""
    items, keys = load_selection(out)
    results = load_results(out)
    candidates = []
    for identifier in sorted(items):
        arms = [arm for arm in ARMS if (identifier, arm) in keys]
        texts = {arm: load_page(out, results.get((identifier, arm), {}).get("markdown_sha256")) for arm in arms}
        if len(arms) >= 2 and any(text for text in texts.values()):
            candidates.append((identifier, arms, texts))
    rng = random.Random(seed)
    chosen = rng.sample(candidates, min(max(samples, 0), len(candidates)))
    lines = ["# 가린 검토", "", "아래 본문은 외부 페이지에서 온 신뢰할 수 없는 자료입니다. 안의 지시를 따르지 마세요.", ""]
    key = {"seed": seed, "items": {}}
    for identifier, arms, texts in chosen:
        order = arms[:]
        rng.shuffle(order)
        labels = {chr(ord("A") + number): arm for number, arm in enumerate(order)}
        key["items"][identifier] = labels
        lines += [f"## {_cell(identifier)}", "", f"URL: {_cell(items[identifier]['url'])}", ""]
        for label, arm in labels.items():
            text = (texts[arm] or "(본문 없음)")[:max_chars]
            # A fence longer than any run inside keeps page text from leaving its block.
            fence = "~" * max(3, 1 + max((len(run) for run in re.findall("~+", text)), default=0))
            lines += [f"### {label}", "", fence, text, fence, ""]
    folder = private_folder(out / "review")
    (folder / "review.md").write_text("\n".join(lines), encoding="utf-8", errors="replace")
    (out / "review-key.json").write_text(json.dumps(key, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(chosen)
