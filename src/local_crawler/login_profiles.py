"""Current-user sign-ins. Only the requested site's browser state crosses the storage boundary."""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from itertools import islice
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import idna

from .desktop.profile import _safe_path
from .errors import CrawlerError
from .urls import is_internal_host, registered_domain

_MAX_STATE = 8 * 1024 * 1024
_MAX_FILE = _MAX_STATE + 65536
_MAX_PROFILES = 128
_ENTROPY = b"local-research-crawler/login-profiles/v1"
_INVALID = "로그인 프로필을 열 수 없습니다. 저장한 Windows 계정과 파일 상태를 확인해 주세요."
_UNAVAILABLE = "이 컴퓨터에서 로그인 정보를 안전하게 보호할 수 없습니다."
_SITE_ERROR = "로그인할 사이트의 웹 주소를 확인해 주세요."
_EMPTY = "이 사이트에서 저장할 로그인 정보를 찾지 못했습니다."
_LOG = logging.getLogger(__name__)


class ProfileProblem(CrawlerError):
    """Safe to show to the person who signed in."""


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    site: str
    created_at: float
    used_at: float | None
    expires_at: float | None = None


class Protector(Protocol):
    def protect(self, raw: bytes) -> bytes: ...
    def unprotect(self, raw: bytes) -> bytes: ...


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    def __init__(self, raw: bytes = b""):
        super().__init__(len(raw), ctypes.cast(ctypes.c_char_p(raw), ctypes.c_void_p) if raw else None)


class _DPAPI:
    def protect(self, raw: bytes) -> bytes:
        return self._crypt(raw, False)

    def unprotect(self, raw: bytes) -> bytes:
        return self._crypt(raw, True)

    @staticmethod
    def _crypt(raw: bytes, decrypt: bool) -> bytes:
        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        call = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
        ptr = ctypes.POINTER(_Blob)
        call.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ptr]
        call.restype = ctypes.c_int
        result = _Blob()
        try:
            # CRYPTPROTECT_UI_FORBIDDEN only. Never use machine-wide protection.
            if not call(_Blob(raw), None, _Blob(_ENTROPY), None, None, 1, result) or not 0 < result.size <= _MAX_FILE:
                raise ProfileProblem(_INVALID)
            return ctypes.string_at(result.data, result.size)
        finally:
            if result.data:
                ctypes.memset(result.data, 0, result.size)
                free(result.data)


def _windows_protector() -> Protector | None:
    if sys.platform == "win32" and os.name == "nt":
        # Restricted Windows accounts can lack a usable DPAPI profile. Check before asking for a login.
        protector = _DPAPI()
        try:
            if protector.unprotect(protector.protect(b"check")) == b"check":
                return protector
        except (OSError, ProfileProblem):
            pass
    return None


class _Private(dict):
    def __repr__(self):
        return "<로그인 정보>"


def _host(value: str) -> str:
    if not isinstance(value, str) or len(value) > 253 or value.endswith("."):
        raise ValueError
    host = idna.encode(value.lower()).decode("ascii")
    if "." not in host or host.rsplit(".", 1)[-1].isdigit() or is_internal_host(host):
        raise ValueError
    return host


def _site(host: str) -> str:
    from courlan import extract_domain

    site = registered_domain(_host(host))
    # A bare public suffix looks like its own registered domain. Probe one label below it.
    probe = "x." + site
    if extract_domain("https://" + probe) in (None, probe):
        raise ValueError
    return site


def _page(url: str) -> tuple[str, str, str]:
    if (not isinstance(url, str) or not 0 < len(url) <= 8192 or "\\" in url
            or re.search(r"[\x00-\x20\x7f]", url)):
        raise ValueError
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc or parts.port == 0:
        raise ValueError
    host = _host(parts.hostname)
    port = parts.port or 0
    default = 443 if parts.scheme == "https" else 80
    origin = f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else "")
    return host, origin, parts.path or "/"


def login_site(url: str) -> str:
    try:
        return _site(_page(url)[0])
    except ValueError:
        raise ProfileProblem(_SITE_ERROR) from None


def profile_name(name: str) -> str:
    if not isinstance(name, str) or len(name) > 100 or not name.strip() or re.search(r"[\x00-\x1f\x7f]", name):
        raise ProfileProblem("로그인 프로필 이름을 1~100자로 입력해 주세요.")
    return name.strip()


def _cookie(item: Mapping, site: str, now: float) -> dict | None:
    # Chrome's leading dot is significant. A partition must never become an ordinary cookie.
    if any(not isinstance(key, str) or len(key) > 64 or "partition" in key.lower() for key in item):
        return None
    domain = item["domain"]
    if not isinstance(domain, str) or len(domain) > 254:
        return None
    dotted = domain.startswith(".")
    host = _host(domain.removeprefix("."))
    host_only = not dotted
    if registered_domain(host) != site or item.get("hostOnly", host_only) is not host_only:
        return None
    # On a shared host even the next label can be somebody else's site.
    if dotted and registered_domain("x." + host) != site:
        return None
    name, value, path = item["name"], item["value"], item.get("path", "/")
    expires = item.get("expires", -1)
    secure, http_only, same_site = item.get("secure", False), item.get("httpOnly", False), item.get("sameSite", "Lax")
    if (not all(isinstance(v, str) and len(v) <= 8192 for v in (name, value, path))
            or not name or not path.startswith("/") or re.search(r"[\x00-\x1f\x7f;]", name + value + path)
            or type(expires) not in (int, float) or not math.isfinite(expires) or (expires != -1 and expires <= now)
            or type(secure) is not bool or type(http_only) is not bool or same_site not in ("Strict", "Lax", "None")):
        return None
    prefix = name.lower()
    if not secure and (same_site == "None" or prefix.startswith(("__host-", "__secure-", "__http-"))):
        return None
    if prefix.startswith("__host-") and (dotted or item.get("path") != "/"):
        return None
    if prefix.startswith(("__http-", "__host-http-")) and not http_only:
        return None
    return _Private(name=name, value=value, domain=("." if dotted else "") + host, path=path,
                    expires=expires, secure=secure, httpOnly=http_only, sameSite=same_site)


def _items(data: Mapping, key: str, limit: int) -> list:
    items = data.get(key, [])
    if not isinstance(items, list) or len(items) > limit:
        raise ProfileProblem("로그인 정보의 형식이나 크기를 확인해 주세요.")
    return items


def _filtered(state: Mapping, site: str, now: float) -> dict:
    if not isinstance(state, Mapping):
        raise ProfileProblem("로그인 정보의 형식을 확인해 주세요.")
    cookies, origins = [], []
    remaining = _MAX_STATE
    for item in _items(state, "cookies", 4096):
        try:
            if isinstance(item, dict) and len(item) <= 20 and (cookie := _cookie(item, site, now)):
                cookies.append(cookie)
                remaining -= len(cookie["name"]) + len(cookie["value"]) + len(cookie["path"]) + 100
        except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
            continue
        if remaining < 0:
            raise ProfileProblem("로그인 정보가 너무 큽니다.")
    for item in _items(state, "origins", 128):
        try:
            url = item["origin"]
            host, origin, path = _page(url)
            if (not origin.startswith("https://") or path != "/" or "?" in url or "#" in url
                    or registered_domain(host) != site):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        entries = []
        for pair in _items(item, "localStorage", 8192):
            if not isinstance(pair, dict):
                continue
            key, value = pair.get("name"), pair.get("value")
            if isinstance(key, str) and isinstance(value, str):
                remaining -= len(key) + len(value) + 24
                if remaining < 0:
                    raise ProfileProblem("로그인 정보가 너무 큽니다.")
                entries.append(_Private(name=key, value=value))
        if entries:
            origins.append(_Private(origin=origin, localStorage=entries))
    return _Private(cookies=cookies, origins=origins)


def _visible(cookie: dict, host: str, origin: str, path: str) -> bool:
    domain = cookie["domain"]
    scope = cookie["path"]
    return ((not cookie["secure"] or origin.startswith("https://"))
            and (host == domain.lstrip(".") or (domain.startswith(".") and host.endswith(domain)))
            and (path == scope or path.startswith(scope if scope.endswith("/") else scope + "/")))


def _entries(state: Mapping) -> dict:
    items = _Private()
    for cookie in state["cookies"]:
        items[cookie["domain"], cookie["name"], cookie["path"]] = cookie
    for origin in state["origins"]:
        for pair in origin["localStorage"]:
            items[origin["origin"], pair["name"]] = pair
    return items


def _merge(current: Mapping, updated: Mapping, previous: Mapping | None) -> dict:
    saved, incoming = _entries(current), _entries(updated)
    if previous is None:
        # Without a snapshot, an omitted key tells us nothing about deletion.
        saved.update(incoming)
    else:
        seen = _entries(previous)
        # A different (or now missing) value belongs to a more recent visit.
        for key, old in seen.items():
            if key not in incoming and saved.get(key) == old:
                del saved[key]
        for key, new in incoming.items():
            if saved.get(key) == seen.get(key):
                saved[key] = new

    cookies, storage = [], _Private()
    for key, item in saved.items():
        if "domain" in item:
            cookies.append(item)
        else:
            storage.setdefault(key[0], []).append(item)
    origins = [_Private(origin=origin, localStorage=entries) for origin, entries in storage.items()]
    return _Private(cookies=cookies, origins=origins)


@contextmanager
def _locked(folder: Path, *, wait: float = 5):
    """A short OS lease across read/modify/replace. A crash releases it, too."""
    _safe_path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _safe_path(folder)
    deadline = time.monotonic() + wait
    while True:
        try:
            if os.name == "nt":
                flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY
                fd = os.open(folder / ".login.lock", flags, 0o600)
            else:
                import fcntl
                fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    os.close(fd)
                    raise
            break
        except (BlockingIOError, PermissionError, FileExistsError):
            if time.monotonic() >= deadline:
                raise ProfileProblem("로그인 프로필을 사용 중입니다. 잠시 후 다시 시도해 주세요.") from None
            time.sleep(0.02)
    try:
        yield
    finally:
        os.close(fd)


class LoginProfiles:
    def __init__(self, folder: Path, *, protector: Protector | None = None):
        self.folder = Path(folder).absolute()
        self._protector = protector if protector is not None else _windows_protector()
        self.available = self._protector is not None
        self.problems: tuple[str, ...] = ()

    @contextmanager
    def _access(self):
        if not self.available:
            raise ProfileProblem(_UNAVAILABLE)
        try:
            with _locked(self.folder):
                yield
        except ProfileProblem:
            raise
        except Exception:
            raise ProfileProblem("로그인 프로필을 처리하지 못했습니다.") from None

    def _path(self, key: str) -> Path:
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key):
            raise ProfileProblem(_INVALID)
        path = self.folder / (key + ".profile")
        _safe_path(path)
        return path

    def _read(self, path: Path, *, as_of: float | None = None) -> tuple[Profile, dict, os.stat_result]:
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= _MAX_FILE:
                raise ValueError
            with path.open("rb") as stream:
                raw = self._protector.unprotect(stream.read(_MAX_FILE + 1))
            data = json.loads(raw)
            profile = Profile(**data["profile"])
            if (profile.id != path.stem or _site(profile.site) != profile.site
                    or profile_name(profile.name) != profile.name or not math.isfinite(profile.created_at)
                    or any(t is not None and not math.isfinite(t) for t in (profile.used_at, profile.expires_at))):
                raise ValueError
            at = time.time() if as_of is None else as_of
            return profile, _filtered(data["state"], profile.site, at), info
        except Exception:
            raise ProfileProblem(_INVALID) from None

    @staticmethod
    def _unchanged(path: Path, original: os.stat_result):
        current = path.lstat()
        if (not os.path.samestat(current, original) or current.st_nlink != 1
                or current.st_mtime_ns != original.st_mtime_ns or current.st_size != original.st_size):
            raise ProfileProblem("로그인 프로필이 변경되었습니다. 다시 확인해 주세요.")

    def _write(self, profile: Profile, state: dict, original: os.stat_result | None = None) -> Profile:
        expiry = max((c["expires"] for c in state["cookies"] if c["expires"] > 0), default=None)
        profile = replace(profile, expires_at=expiry)
        raw = json.dumps({"profile": asdict(profile), "state": state}, ensure_ascii=False).encode()
        if len(raw) > _MAX_STATE:
            raise ProfileProblem("로그인 정보가 너무 큽니다.")
        try:
            sealed = self._protector.protect(raw)
            if not isinstance(sealed, bytes) or not 0 < len(sealed) <= _MAX_FILE or sealed == raw:
                raise ValueError
        except Exception:
            raise ProfileProblem(_UNAVAILABLE) from None
        path = self._path(profile.id)
        temp = tempfile.NamedTemporaryFile(dir=self.folder, delete=False)
        try:
            with temp:
                temp.write(sealed)
                temp.flush()
                os.fsync(temp.fileno())
            if original is not None:
                self._unchanged(path, original)
                os.replace(temp.name, path)
            elif os.name == "nt":
                os.rename(temp.name, path)
            else:
                os.link(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)
        return profile

    def _files(self):
        for path in self.folder.glob("*.profile"):
            if re.fullmatch(r"[a-f0-9]{32}", path.stem):
                yield path

    def list(self) -> list[Profile]:
        if not self.available:
            return []
        profiles, problems = [], []
        with self._access():
            for i, path in enumerate(self._files()):
                if i >= _MAX_PROFILES:
                    problems.append("로그인 프로필이 너무 많아 일부만 표시합니다.")
                    break
                try:
                    profiles.append(self._read(self._path(path.stem))[0])
                except ProfileProblem:
                    problems.append(f"{path.stem} · {_INVALID}")
        self.problems = tuple(problems)
        if problems:
            _LOG.warning("표시하지 못한 로그인 프로필이 있습니다.")
        return sorted(profiles, key=lambda p: p.created_at, reverse=True)

    def save(self, name: str, site: str, state: Mapping) -> Profile:
        name = profile_name(name)
        try:
            site = _site(site)
        except ValueError:
            raise ProfileProblem(_SITE_ERROR) from None
        with self._access():
            now = time.time()
            filtered = _filtered(state, site, now)
            if not any(filtered.values()):
                raise ProfileProblem(_EMPTY)
            if next(islice(self._files(), _MAX_PROFILES - 1, _MAX_PROFILES), None) is not None:
                raise ProfileProblem("저장할 수 있는 로그인 프로필 수를 초과했습니다.")
            return self._write(Profile(secrets.token_hex(16), name, site, now, None), filtered)

    def state_for(self, profile_id: str, url: str) -> dict:
        with self._access():
            profile, state, original = self._read(self._path(profile_id))
            if login_site(url) != profile.site:
                raise ProfileProblem("이 로그인 프로필은 다른 사이트에서 사용할 수 없습니다.")
            host, origin, path = _page(url)
            visible = _Private(cookies=[c for c in state["cookies"] if _visible(c, host, origin, path)],
                               origins=[o for o in state["origins"] if o["origin"] == origin])
            if any(visible.values()):
                self._write(replace(profile, used_at=time.time()), state, original)
            return visible

    def refresh(self, profile_id: str, state: Mapping, *, previous: Mapping | None = None) -> None:
        """Merge rotations, applying deletions only against the original state_for snapshot."""
        with self._access():
            # Compare before pruning expiry: a visit can renew a cookie that expired in flight,
            # but must still distinguish it from one another visit deleted.
            profile, current, original = self._read(self._path(profile_id), as_of=0)
            now = time.time()
            updated = _filtered(state, profile.site, now)
            if not any(updated.values()):
                return
            baseline = _filtered(previous, profile.site, 0) if previous is not None else None
            # Two valid subsets can exceed the limits when combined.
            merged = _filtered(_merge(current, updated, baseline), profile.site, now)
            if any(merged.values()) and merged != current:
                self._write(profile, merged, original)

    def delete(self, profile_id: str) -> bool:
        with self._access():
            path = self._path(profile_id)
            if not path.exists():
                return False
            _, _, original = self._read(path)
            self._unchanged(path, original)
            path.unlink()
            return True
