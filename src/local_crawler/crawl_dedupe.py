"""One page, one read: URL identity, crawl traps and duplicate text (implements crawl_contract.UrlPolicy).

Everything here prefers reading a page twice over losing one: keys merge only spellings that
cannot select different content, traps need a clear pattern, and near duplicates are verified.
URLs and page text are untrusted; every table kept here has a fixed upper bound.
"""

from __future__ import annotations

import hashlib
import re
import struct
import unicodedata
import zlib
from array import array
from collections import Counter
from datetime import date
from functools import lru_cache
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

from .crawl_contract import MAX_DISCOVERY_DEPTH, MAX_JOB_PAGES, PageRead
from .network import normalize_url
from .urls import bare_host, site_port

__all__ = ["PageUrlPolicy"]

# Trap limits
MAX_URL_LENGTH = 2000                # after normalization; Korean text counts 9 characters per syllable
MAX_PATH_SEGMENTS = 20
MAX_QUERY_PARAMETERS = 30
MAX_BLOCK_REPEATS = 3                # /a/b/a/b/a/b
MAX_SEGMENT_OCCURRENCES = 4          # the same word anywhere in one path
MAX_SAME_PARAMETER = 3               # identical name=value repeated
CALENDAR_PAST_YEARS = 10
CALENDAR_FUTURE_YEARS = 2
MAX_QUERY_COMBINATIONS = 200         # filter combinations per path; paging and ids do not count
MAX_SORT_VARIANTS = 3                # sort orders per path
MAX_TRACKED_PATHS = 20_000
MAX_TRACKED_COMBINATIONS = 200_000
# Duplicate limits
MIN_EXACT_CHARS = 32                 # shorter identical texts (image pages, stubs) are kept
MIN_NEAR_SHINGLES = 40
MAX_TEXT_CHARS = 200_000             # longer pages are only compared exactly
MAX_HAMMING = 7                      # must stay below the number of bands
CANONICAL_MAX_HAMMING = 12
MAX_EXTRA_TOKENS = 12                # one page may add this many words, never replace any
MAX_EXTRA_SHARE = 0.08
MAX_RECORDS = MAX_JOB_PAGES
MAX_STORED_URL = 2048
MAX_SNAPSHOT_BYTES = 96 * 1024 * 1024

_BANDS = 8
_BUCKETS = 64
_MAGIC = b"PUP1"
_HEADER = struct.Struct("<Q8s16s8sIHB")     # simhash, facts, exact, key, tokens, url length, flags
_PROFILE = struct.Struct(f"<{_BUCKETS}H{_BUCKETS}I")

_TRACKING = frozenset("""gclid gclsrc dclid gbraid wbraid fbclid msclkid yclid twclid ttclid mc_cid mc_eid igshid
    spm _ga _gl ref_src ref_url _hsenc _hsmi mkt_tok vero_id oly_anon_id oly_enc_id""".split())
_SESSION = frozenset({"phpsessid", "jsessionid", "cfid", "cftoken"})
_INDEX_FILES = frozenset({"index.html", "index.htm", "index.php", "default.asp", "default.aspx"})
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_PATH_SESSION = re.compile(r";(?:jsessionid|phpsessid)=[^;/]*", re.I)
_ASPNET_SESSION = re.compile(r"\([SAF]\([A-Za-z0-9]{16,}\)\)")

_BINARY = frozenset("""jpg jpeg png gif webp bmp tif tiff ico svg avif heic psd mp3 mp4 m4a m4v avi mov wmv flv mkv
    webm wav ogg flac zip 7z rar tar gz tgz bz2 xz alz egg exe msi dmg pkg apk ipa iso bin deb rpm jar woff woff2
    ttf otf eot css js""".split())
_LOGOUT = frozenset({"logout", "log-out", "log_out", "signout", "sign-out", "sign_out", "logoff", "actionlogout",
                     "memberlogout", "logout_proc", "logoutprocess"})
_DELETE = frozenset({"delete", "remove", "delete_proc", "deleteproc", "addtocart", "add-to-cart", "add_to_cart",
                     "cart_add"})
_CARTS = frozenset({"cart", "basket", "wishlist", "bag", "wish"})
_CART_VERBS = frozenset({"add", "insert", "update", "clear", "empty", "put"})
_SCRIPT_EXTENSIONS = frozenset({"do", "php", "asp", "aspx", "jsp", "action", "cgi"})
_ACTION_NAMES = frozenset({"action", "act", "mode", "cmd", "do"})
_ACTION_VALUES = _LOGOUT | _DELETE | {"del", "add_cart"}
_ACTION_PARAMETERS = frozenset({"add-to-cart", "add_to_cart", "add_to_wishlist", "remove_item", "logout"})
_SHARE_TARGETS = frozenset("facebook twitter x linkedin email kakao kakaotalk kakaostory naver line band telegram "
                           "pinterest reddit whatsapp tumblr pocket".split())
_SORT = frozenset({"sort", "sortby", "sort_by", "orderby", "order_by", "sortorder", "sort_order"})
_SORT_EXTRA = frozenset({"order", "dir", "direction"})
_PAGING = frozenset("page p pg paged pageindex pageno page_no pagenum page_num pageunit offset start cpage curpage "
                    "currentpage".split())
_ID = frozenset("id no idx seq num uid nttid wr_id bo_table document_srl code goodsno product_no branduid itemid "
                "pid aid oid".split())
_ID_SUFFIX = re.compile(r"(?:id|idx|seq|no|sn|srl)$")
_CALENDAR = re.compile(r"calendar|schedule|diary|(?:^|[/_.-])cal(?:$|[/_.?-])|일정|캘린더|달력", re.I)
_DATE_NAME = re.compile(r"(?:year|yy|yyyy|y|ym|yyyymm|date|day|month|[a-z_]*(?:year|date|month))$")
_DATE_VALUE = re.compile(r"((?:19|20|21)\d\d)(?:[-./]?(?:0[1-9]|1[0-2])(?:[-./]?(?:0[1-9]|[12]\d|3[01]))?)?")
_PATH_DATE = re.compile(r"/((?:19|20|21)\d\d)(?:[-/](?:0?[1-9]|1[0-2]))(?=$|[-/.])")

_LINK_TARGET = re.compile(r"\]\([^()\s]*(?:\([^()\s]*\))?[^()\s]*(?:\s+\"[^\"\n]*\")?\)")
_BARE_URL = re.compile(r"https?://[^\s<>()\[\]]+")
_NUMBER = re.compile(r"\d+(?:[.,:/-]\d+)*")
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
# Scripts read by character shingles: Thai, Hangul, kana, CJK ideographs.
_DENSE = re.compile(r"([\u0e00-\u0e7f\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u9fff\uac00-\ud7a3\uf900-\ufaff]+)")
_IDEOGRAPH = re.compile(r"([\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff])")
_NEGATION = re.compile(r"\b(?:no|not|never|none|without|cannot)\b|n't\b|않|없|불가|못|아니|미(?=포함|지원|제공)")


class _Parts(NamedTuple):
    host: str                        # lower case, without www. and default port
    path: str
    query: tuple[tuple[str, str], ...]   # (decoded name, normalized item) in original order
    fragment: str


def _digest(text: str, size: int = 8) -> bytes:
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=size).digest()


def _escapes(text: str) -> str:
    """Decode escaped unreserved characters and upper-case the other escapes."""
    def one(match: re.Match[str]) -> str:
        char = chr(int(match[1], 16))
        return char if char in _UNRESERVED else "%" + match[1].upper()
    return _ESCAPE.sub(one, text)


def _random_looking(value: str) -> bool:
    # "sid=101" is a section number on Korean news sites; only long mixed tokens are sessions.
    return (len(value) >= 24 and re.fullmatch(r"[A-Za-z0-9_-]+", value) is not None
            and any(c.isdigit() for c in value) and any(c.isalpha() for c in value))


def _clean_path(path: str) -> str:
    out: list[str] = []
    segments = _escapes(_PATH_SESSION.sub("", path)).split("/")[1:]
    for index, segment in enumerate(segments):
        if segment in (".", ".."):
            if segment == ".." and out:
                out.pop()
            if index == len(segments) - 1:
                out.append("")
        elif not _ASPNET_SESSION.fullmatch(segment):
            out.append(segment)
    if out and out[-1].lower() in _INDEX_FILES:
        out[-1] = ""
    if out and out[-1] == "":        # one trailing slash only; doubled slashes stay
        out.pop()
    return "/" + "/".join(out)


@lru_cache(maxsize=8192)
def _split(url: str) -> _Parts:
    """Raises ValueError for anything normalize_url refuses."""
    raw = url.strip()
    normal = normalize_url(raw)
    parts = urlsplit(normal)
    host = bare_host((parts.hostname or "").rstrip("."))
    if ":" in host:
        host = f"[{host}]"
    if (port := site_port(parts.scheme, parts.port)) is not None:
        host = f"{host}:{port}"
    query = []
    for item in parts.query.split("&"):
        if not item:
            continue
        item = _escapes(item)
        name, _, value = item.partition("=")
        name = unquote(name)
        low = name.lower()
        if (low.startswith("utm_") or low in _TRACKING or low in _SESSION or low.startswith("aspsessionid")
                or (low == "sid" and _random_looking(value))):
            continue
        query.append((name, item))
    fragment = ""
    mark = raw.find("#")
    if mark >= 0 and raw.startswith("#!", mark):
        fragment = _escapes("".join(c if 32 < ord(c) < 127 else "".join(f"%{b:02X}" for b in c.encode(
            "utf-8", "surrogatepass")) for c in raw[mark:]))
    return _Parts(host, _clean_path(parts.path), tuple(query), fragment)


def _repeats(segments: list[str]) -> bool:
    words = [s for s in segments if s and not s.isdigit()]
    if any(count >= MAX_SEGMENT_OCCURRENCES for count in Counter(words).values()):
        return True
    for size in range(1, len(segments) // MAX_BLOCK_REPEATS + 1):
        run = 0
        for index in range(size, len(segments)):
            run = run + 1 if segments[index] == segments[index - size] else 0
            if run >= size * (MAX_BLOCK_REPEATS - 1):
                block = segments[index - size + 1:index + 1]
                if any(s and not s.isdigit() for s in block):
                    return True
    return False


class _Text(NamedTuple):
    simhash: int
    facts: bytes                     # numbers and negations, in order
    profile: bytes                   # per bucket: word count and sum of word hashes
    tokens: int
    shingles: int


def _analyse(title: str, markdown: str) -> _Text:
    text = unicodedata.normalize("NFKC", markdown).casefold()
    text = _BARE_URL.sub(" ", _LINK_TARGET.sub("]", text))
    head = unicodedata.normalize("NFKC", title).casefold()
    both = head + "\n" + text
    facts = _digest("\x1f".join(_NUMBER.findall(both)) + "\x1e" + "\x1f".join(_NEGATION.findall(both)))
    words = _WORD.findall(_IDEOGRAPH.sub(r" \1 ", both))   # unspaced scripts count by character
    counts, sums = [0] * _BUCKETS, [0] * _BUCKETS
    for word, times in Counter(words).items():
        value = int.from_bytes(_digest(word, 5), "little")
        bucket = value >> 32 & (_BUCKETS - 1)
        counts[bucket] = min(0xFFFF, counts[bucket] + times)
        sums[bucket] = (sums[bucket] + times * (value & 0xFFFFFFFF)) & 0xFFFFFFFF
    shingles: Counter[str] = Counter()
    spaced: list[str] = []
    for piece in _WORD.findall(text):
        for index, part in enumerate(_DENSE.split(piece)):
            if not part:
                continue
            if index % 2:
                shingles.update(part[i:i + 3] for i in range(max(1, len(part) - 2)))
            else:
                spaced.append(part)
    shingles.update(" ".join(spaced[i:i + 3]) for i in range(len(spaced) - 2))
    # Count set bits by summing per byte position, which is far cheaper than 64 steps per shingle.
    tables = [[0] * 256 for _ in range(8)]
    total = 0
    for shingle, times in shingles.items():
        total += times
        for table, byte in zip(tables, _digest(shingle)):
            table[byte] += times
    result = 0
    for position, table in enumerate(tables):
        used = [(byte, n) for byte, n in enumerate(table) if n]
        for bit in range(8):
            if 2 * sum(n for byte, n in used if byte >> bit & 1) > total:
                result |= 1 << (position * 8 + bit)
    return _Text(result, facts, _PROFILE.pack(*counts, *sums), len(words), len(shingles))


def _only_adds(first: bytes, second: bytes, tokens: int) -> bool:
    """True if one word bag contains the other apart from a few extra words. A replaced name fails."""
    a, b = _PROFILE.unpack(first), _PROFILE.unpack(second)
    more = less = 0
    for i in range(_BUCKETS):
        delta = a[i] - b[i]
        if delta > 0:
            more += delta
        elif delta < 0:
            less -= delta
        elif a[i + _BUCKETS] != b[i + _BUCKETS]:
            return False
    return not (more and less) and more + less <= min(MAX_EXTRA_TOKENS, int(tokens * MAX_EXTRA_SHARE))


class PageUrlPolicy:
    """Implements UrlPolicy; one instance per job. `today` only fixes the calendar window in tests."""

    def __init__(self, *, ignore_query_parameters: bool = False, deduplicate_similar: bool = True,
                 today: date | None = None):
        self.ignore_query_parameters = ignore_query_parameters
        self.deduplicate_similar = deduplicate_similar
        self._year = (today or date.today()).year
        self._reset()

    def _reset(self) -> None:
        self._records: list[bytes] = []
        self._exact: dict[bytes, int] = {}
        self._keys: dict[bytes, int] = {}
        self._bands: list[dict[int, array]] = [{} for _ in range(_BANDS)]
        self._facets: dict[bytes, set[bytes]] = {}
        self._tracked = 0

    # URL identity

    def key(self, url: str) -> str:
        try:
            parts = _split(url)
        except ValueError:
            return "invalid:" + _digest(url, 20).hex()
        query = ""
        if parts.query and not self.ignore_query_parameters:
            query = "?" + "&".join(item for _, item in sorted(parts.query, key=lambda pair: pair[0]))
        return f"//{parts.host}{parts.path}{query}{parts.fragment}"

    # Traps

    def trap(self, url: str, depth: int) -> str | None:
        if depth > MAX_DISCOVERY_DEPTH:
            return "depth_limit"
        if len(url) > MAX_URL_LENGTH * 4:
            return "url_too_long"
        try:
            parts = _split(url)
        except ValueError:
            return "invalid_url"
        if len(parts.host) + len(parts.path) + sum(len(item) + 1 for _, item in parts.query) > MAX_URL_LENGTH:
            return "url_too_long"
        segments = parts.path.split("/")[1:]
        if len(segments) > MAX_PATH_SEGMENTS:
            return "path_too_deep"
        if len(parts.query) > MAX_QUERY_PARAMETERS:
            return "too_many_parameters"
        if _repeats(segments):
            return "repeating_path"
        if parts.query and max(Counter(item for _, item in parts.query).values()) > MAX_SAME_PARAMETER:
            return "repeating_query"
        pairs = [(name.lower(), unquote(item.partition("=")[2]).lower()) for name, item in parts.query]
        return (self._binary_or_action(segments, pairs) or self._calendar(parts.path, pairs)
                or self._view_or_facet(parts, pairs))

    @staticmethod
    def _binary_or_action(segments: list[str], pairs: list[tuple[str, str]]) -> str | None:
        last = unquote(segments[-1]).lower() if segments else ""
        stem, dot, extension = last.rpartition(".")
        if not dot:
            stem, extension = last, ""
        # "/wiki/File:x.jpg" and "/blob/main/x.png" are ordinary pages about a file.
        if extension in _BINARY and ":" not in last and not {"wiki", "blob"} & set(segments[:-1]):
            return "binary_file"
        if stem in _LOGOUT and (not extension or extension in _SCRIPT_EXTENSIONS):
            return "action_link"
        # A documentation page named "delete" is content; a script or an id beside it is an action.
        if stem in _DELETE and (extension in _SCRIPT_EXTENSIONS or (not extension and pairs)):
            return "action_link"
        if (stem in _CART_VERBS and len(segments) > 1 and segments[-2].lower() in _CARTS
                and (not extension or extension in _SCRIPT_EXTENSIONS)):
            return "action_link"
        for name, value in pairs:
            if name in _ACTION_PARAMETERS or (name in _ACTION_NAMES and value in _ACTION_VALUES):
                return "action_link"
        return None

    def _calendar(self, path: str, pairs: list[tuple[str, str]]) -> str | None:
        names = {name for name, _ in pairs}
        both = bool(names & {"year", "yy", "yyyy"}) and "month" in names
        if not (both or _CALENDAR.search(unquote(path))):
            return None
        years = [int(match[1]) for name, value in pairs if _DATE_NAME.search(name)
                 if (match := _DATE_VALUE.fullmatch(value))]
        years += [int(year) for year in _PATH_DATE.findall(path)]
        low, high = self._year - CALENDAR_PAST_YEARS, self._year + CALENDAR_FUTURE_YEARS
        return "calendar_range" if any(not low <= year <= high for year in years) else None

    def _view_or_facet(self, parts: _Parts, pairs: list[tuple[str, str]]) -> str | None:
        for name, value in pairs:
            if (name == "replytocom"
                    or (name in {"print", "printable"} and value in {"", "1", "true", "y", "yes"})
                    or (name in {"mode", "view", "output", "format"} and value == "print")
                    or (name == "share" and value in _SHARE_TARGETS)):
                return "duplicate_view"
        if self.ignore_query_parameters or not pairs:
            return None
        where = f"{parts.host}{parts.path}{parts.fragment}"
        sorting = sorted(p for p in pairs if p[0] in _SORT)
        if sorting:
            sorting += sorted(p for p in pairs if p[0] in _SORT_EXTRA)
            if not self._admit("s" + where, repr(sorting), MAX_SORT_VARIANTS):
                return "too_many_sort_orders"
        facets, ids = [], 0
        for name, value in pairs:
            if name in _PAGING or name in _SORT or name in _SORT_EXTRA:
                continue
            if name in _ID or _ID_SUFFIX.search(name):
                ids += 1
                if ids <= 3:         # many "...No" filters together are facets, not one record id
                    continue
            facets.append((name, value))
        if facets and not self._admit("f" + where, repr(sorted(facets)), MAX_QUERY_COMBINATIONS):
            return "too_many_query_combinations"
        return None

    def _admit(self, where: str, variant: str, limit: int) -> bool:
        path, value = _digest(where), _digest(variant)
        seen = self._facets.get(path)
        if seen is not None and value in seen:
            return True
        if seen is not None and len(seen) >= limit:
            return False
        # When the tables are full new paths go uncounted: the job's page limit still bounds the crawl.
        if self._tracked < MAX_TRACKED_COMBINATIONS and (seen is not None or len(self._facets) < MAX_TRACKED_PATHS):
            self._facets.setdefault(path, set()).add(value)
            self._tracked += 1
        return True

    # Duplicate text

    def duplicate_of(self, page: PageRead) -> str | None:
        markdown = page.markdown
        if page.not_modified or not markdown or len("".join(markdown[:4000].split())) < MIN_EXACT_CHARS:
            return None
        url = page.final_url or page.url
        own = {_digest(self.key(url)), _digest(self.key(page.url))}
        # Equal main text can hide different structured data, navigation and selected fields.
        source = page.extraction_source_sha256
        exact = _digest("source:" + source if source else markdown, 16)
        found = self._exact.get(exact)
        if found is not None:
            _, stored_key, earlier = self._read(found)
            return None if stored_key in own else earlier
        if any(key in self._keys for key in own):
            return None              # a retry or a re-read of a page already recorded
        text = _analyse(page.title, markdown) if not source and len(markdown) <= MAX_TEXT_CHARS else None
        if text is not None:
            found = self._canonical_match(page, url, text)
            if found is None and self.deduplicate_similar and text.shingles >= MIN_NEAR_SHINGLES:
                found = self._near_match(text)
            if found is not None:
                return self._read(found)[2]
        self._record(url, exact, _digest(self.key(url)), text)
        return None

    def _read(self, index: int) -> tuple[tuple, bytes, str]:
        record = self._records[index]
        header = _HEADER.unpack_from(record)
        end = _HEADER.size + header[5]
        return header, header[3], record[_HEADER.size:end].decode("utf-8", "replace")

    def _matches(self, index: int, text: _Text, distance: int) -> bool:
        record = self._records[index]
        header = _HEADER.unpack_from(record)
        if not header[6] or header[1] != text.facts or (header[0] ^ text.simhash).bit_count() > distance:
            return False
        return _only_adds(record[_HEADER.size + header[5]:], text.profile, max(header[4], text.tokens))

    def _canonical_match(self, page: PageRead, url: str, text: _Text) -> int | None:
        """A declared canonical is a hint: same site, already read, and the text has to agree."""
        if not page.canonical_url:
            return None
        try:
            if _split(page.canonical_url).host != _split(url).host:
                return None
        except ValueError:
            return None
        index = self._keys.get(_digest(self.key(page.canonical_url)))
        if index is None:
            return None
        if not self.deduplicate_similar:
            header = _HEADER.unpack_from(self._records[index])
            same = header[6] and self._records[index][_HEADER.size + header[5]:] == text.profile
            return index if same and header[0] == text.simhash and header[1] == text.facts else None
        return index if self._matches(index, text, CANONICAL_MAX_HAMMING) else None

    def _near_match(self, text: _Text) -> int | None:
        best = None
        for band in range(_BANDS):
            for index in self._bands[band].get(text.simhash >> band * 8 & 0xFF, ()):
                if (best is None or index < best) and self._matches(index, text, MAX_HAMMING):
                    best = index
        return best

    def _record(self, url: str, exact: bytes, key: bytes, text: _Text | None) -> None:
        if len(self._records) >= MAX_RECORDS:
            return
        stored = url.encode("utf-8", "replace")[:MAX_STORED_URL]
        near = text is not None and text.shingles >= MIN_NEAR_SHINGLES
        header = _HEADER.pack(text.simhash if text else 0, text.facts if text else bytes(8), exact, key,
                              min(text.tokens, 0xFFFFFFFF) if text else 0, len(stored), near)
        self._index(header + stored + (text.profile if near else b""))

    def _index(self, record: bytes) -> None:
        simhash, _, exact, key, _, _, near = _HEADER.unpack_from(record)
        index = len(self._records)
        self._records.append(record)
        self._exact.setdefault(exact, index)
        self._keys.setdefault(key, index)
        if near:
            for band in range(_BANDS):
                self._bands[band].setdefault(simhash >> band * 8 & 0xFF, array("I")).append(index)

    # State

    def snapshot(self) -> bytes:
        chunks = [struct.pack("<I", len(self._records)), *self._records, struct.pack("<I", len(self._facets))]
        for path, seen in self._facets.items():
            chunks += [path, struct.pack("<H", len(seen)), *sorted(seen)]
        body = b"".join(chunks)
        return _MAGIC + hashlib.sha256(body).digest() + zlib.compress(body, 1)

    def restore(self, state: bytes) -> None:
        """Replace this instance's state. Raises ValueError and changes nothing for damaged input."""
        if (not isinstance(state, (bytes, bytearray)) or state[:4] != _MAGIC
                or not 36 < len(state) <= MAX_SNAPSHOT_BYTES):
            raise ValueError("중복 판정 상태를 읽을 수 없습니다: 형식이나 크기가 올바르지 않습니다.")
        try:
            inflater = zlib.decompressobj()
            body = inflater.decompress(bytes(state[36:]), MAX_SNAPSHOT_BYTES)
            if not inflater.eof or inflater.unused_data or hashlib.sha256(body).digest() != state[4:36]:
                raise ValueError("checksum")
            records, facets = self._parse(body)
        except (zlib.error, struct.error, ValueError) as exc:
            raise ValueError("중복 판정 상태를 읽을 수 없습니다: 내용이 손상되었습니다.") from exc
        self._reset()
        for record in records:
            self._index(record)
        self._facets = facets
        self._tracked = sum(map(len, facets.values()))

    @staticmethod
    def _parse(body: bytes) -> tuple[list[bytes], dict[bytes, set[bytes]]]:
        def take(size: int) -> bytes:
            nonlocal offset
            piece = body[offset:offset + size]
            if len(piece) != size:
                raise ValueError("truncated")
            offset += size
            return piece

        offset, records, facets, tracked = 0, [], {}, 0
        (count,) = struct.unpack("<I", take(4))
        if count > MAX_RECORDS:
            raise ValueError("too many records")
        for _ in range(count):
            header = take(_HEADER.size)
            *_, length, near = _HEADER.unpack(header)
            if length > MAX_STORED_URL or near not in (0, 1):
                raise ValueError("bad record")
            records.append(header + take(length + (_PROFILE.size if near else 0)))
        (paths,) = struct.unpack("<I", take(4))
        if paths > MAX_TRACKED_PATHS:
            raise ValueError("too many paths")
        for _ in range(paths):
            path = take(8)
            (size,) = struct.unpack("<H", take(2))
            tracked += size
            if size > MAX_QUERY_COMBINATIONS or tracked > MAX_TRACKED_COMBINATIONS:
                raise ValueError("too many combinations")
            facets[path] = {take(8) for _ in range(size)}
        if offset != len(body):
            raise ValueError("trailing data")
        return records, facets
