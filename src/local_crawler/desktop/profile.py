"""Private, current-user connection settings and durable ownership recovery state.

No operational settings are discovered here. The caller explicitly supplies a
private root outside the installed bundle. Hold the application's local OS mutex
through every store operation and the corresponding claim/stop/release sequence.
Activation export is an explicit, password-encrypted transfer of settings only.
"""
from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass, fields
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
from urllib.parse import urlsplit


MAX_BYTES = 65536
_AAD = b"local-research-crawler/activation/v1"
_ITERATIONS = 600000  # Fixed PBKDF2-SHA256 cost; never read from an input file.
_INVALID = "연결 설정 또는 보호된 상태를 확인할 수 없습니다."
_ACTIVATION_INVALID = "활성화 파일 또는 암호를 확인할 수 없습니다."
_PURPOSES = {"profile", "device", "claim"}


class ProfileError(ValueError):
    """A deliberately redacted validation, protection or persistence failure."""


def _json(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ProfileError(_INVALID)
            result[key] = value
        return result

    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise ProfileError(_INVALID)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if type(value) is not dict:
            raise ProfileError(_INVALID)
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise ProfileError(_INVALID) from None


def _encode(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def _exact(value, expected):
    if type(value) is not dict or set(value) != set(expected):
        raise ProfileError(_INVALID)


def _origin(value):
    if (type(value) is not str or not value or len(value) > 2048
            or any(ord(c) <= 32 or ord(c) >= 127 or c == "\\" for c in value)):
        raise ProfileError(_INVALID)
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        if (parts.scheme != "https" or not hostname or parts.username is not None
                or parts.password is not None or parts.port not in {None, 443}
                or parts.path not in {"", "/"} or parts.query or parts.fragment
                or "?" in value or "#" in value or parts.netloc.endswith(":")):
            raise ValueError
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            if (len(hostname) > 253 or not all(re.fullmatch(
                    r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in hostname.split("."))):
                raise ValueError
    except (ValueError, TypeError):
        raise ProfileError(_INVALID) from None


def _credential(value):
    if (type(value) is not str or not 32 <= len(value) <= 4096
            or any(not 33 <= ord(c) <= 126 for c in value)):
        raise ProfileError(_INVALID)


@dataclass(frozen=True, slots=True, repr=False)
class ConnectionSettings:
    """Validated connection credentials. Never log or serialize this object implicitly.

    The three credentials require at least 32 printable ASCII characters,
    including the tunnel key (stricter than runtime's 20-character floor). The
    coordinator app key is at most 256 characters; the other keys allow 4096.
    """

    coordinator_origin: str
    coordinator_service_token: str
    coordinator_api_key: str
    tunnel_id: str
    tunnel_api_key: str

    def __post_init__(self):
        _origin(self.coordinator_origin)
        for value in (self.coordinator_service_token, self.coordinator_api_key, self.tunnel_api_key):
            _credential(value)
        if len(self.coordinator_api_key) > 256:
            raise ProfileError(_INVALID)
        if (type(self.tunnel_id) is not str or not re.fullmatch(
                r"tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}", self.tunnel_id)):
            raise ProfileError(_INVALID)

    @classmethod
    def from_mapping(cls, value: dict) -> ConnectionSettings:
        """Validate exactly the five documented fields; reject unknown/missing fields."""
        _exact(value, (field.name for field in fields(cls)))
        return cls(**value)

    def public_summary(self) -> dict:
        """Return status only, without any credentials or transferable identifiers."""
        return {"configured": True, "coordinator_origin": self.coordinator_origin}

    def _mapping(self):
        return {field.name: getattr(self, field.name) for field in fields(self)}


def _password(value):
    if type(value) is not str or not 12 <= len(value) <= 1024:
        raise ProfileError(_ACTIVATION_INVALID)
    try:
        return value.encode("utf-8")
    except UnicodeError:
        raise ProfileError(_ACTIVATION_INVALID) from None


def _activation_key(password: bytes, salt: bytes) -> bytes:
    # Lazy imports keep local DPAPI state available if activation support is absent.
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                      iterations=_ITERATIONS).derive(password)


def export_activation(settings: ConnectionSettings, password: str) -> bytes:
    """Explicitly export settings only as a v1 AES-256-GCM activation file.

    Never include device identity, claim state, control keys, paths or archive data.
    Password handling and writing the returned bytes are the caller's explicit UI.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    encoded = _password(password)
    if type(settings) is not ConnectionSettings:
        raise ProfileError(_ACTIVATION_INVALID)
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    ciphertext = AESGCM(_activation_key(encoded, salt)).encrypt(nonce, _encode(settings._mapping()), _AAD)
    return _encode({"version": 1, "salt": base64.b64encode(salt).decode(),
                    "nonce": base64.b64encode(nonce).decode(),
                    "ciphertext": base64.b64encode(ciphertext).decode()})


def _base64(value, minimum, maximum):
    if (type(value) is not str or not value.isascii()
            or not 4 * ((minimum + 2) // 3) <= len(value) <= 4 * ((maximum + 2) // 3)):
        raise ProfileError(_INVALID)
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise ProfileError(_INVALID) from None
    if not minimum <= len(raw) <= maximum or base64.b64encode(raw).decode() != value:
        raise ProfileError(_INVALID)
    return raw


def import_activation(raw: bytes, password: str) -> ConnectionSettings:
    """Decrypt v1 settings; wrong passwords, tampering and malformed input look alike.

    Parsing and all size checks precede the fixed-cost KDF. No device identity is
    imported: each PC creates its own DPAPI-protected identity separately.
    """
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        encoded = _password(password)
        data = _json(raw)
        _exact(data, {"version", "salt", "nonce", "ciphertext"})
        if type(data["version"]) is not int or data["version"] != 1:
            raise ProfileError(_INVALID)
        salt = _base64(data["salt"], 16, 16)
        nonce = _base64(data["nonce"], 12, 12)
        ciphertext = _base64(data["ciphertext"], 17, 24000)
        plaintext = AESGCM(_activation_key(encoded, salt)).decrypt(nonce, ciphertext, _AAD)
        return ConnectionSettings.from_mapping(_json(plaintext))
    except (ValueError, TypeError, KeyError, InvalidTag, OverflowError, RecursionError):
        raise ProfileError(_ACTIVATION_INVALID) from None


def _dpapi(raw: bytes, purpose: str, *, decrypt: bool = False) -> bytes:
    """Windows current-user DPAPI; UI forbidden and machine protection never used."""
    if os.name != "nt" or purpose not in _PURPOSES or not 0 < len(raw) <= MAX_BYTES:
        raise ProfileError(_INVALID)
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    def blob(value):
        buffer = ctypes.create_string_buffer(value)
        return Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer

    source, source_buffer = blob(raw)
    entropy, entropy_buffer = blob(b"local-research-crawler/private/v1/" + purpose.encode())
    output = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    protect = crypt.CryptProtectData
    protect.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob),
                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    protect.restype = wintypes.BOOL
    unprotect = crypt.CryptUnprotectData
    unprotect.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    unprotect.restype = wintypes.BOOL
    try:
        if decrypt:
            ok = unprotect(ctypes.byref(source), None, ctypes.byref(entropy), None, None,
                           1, ctypes.byref(output))
        else:
            ok = protect(ctypes.byref(source), None, ctypes.byref(entropy), None, None,
                         1, ctypes.byref(output))
        if not ok or not 0 < output.cbData <= MAX_BYTES:
            raise ProfileError(_INVALID)
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        if output.pbData:
            kernel.LocalFree(output.pbData)


@dataclass(frozen=True, slots=True, repr=False)
class DeviceIdentity:
    """Per-installation random identity, independent of exported settings."""

    owner_id: str
    proof: str

    def __post_init__(self):
        if (type(self.owner_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", self.owner_id)
                or type(self.proof) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{43}", self.proof)):
            raise ProfileError(_INVALID)


@dataclass(frozen=True, slots=True, repr=False)
class ClaimState:
    """Durable recovery state. This local record alone never authorizes execution."""

    owner_id: str
    proof: str
    generation: int | None = None
    phase: str = "claiming"

    def __post_init__(self):
        DeviceIdentity(self.owner_id, self.proof)
        if (type(self.phase) is not str or self.phase not in {"claiming", "owned", "releasing"}
                or (self.generation is not None and (type(self.generation) is not int
                    or not 0 < self.generation <= 2**53 - 1))
                or (self.phase in {"owned", "releasing"} and self.generation is None)):
            raise ProfileError(_INVALID)


def _secure_root(path: Path):
    """Protect the authorized directory's DACL before writing any private files."""
    if os.name != "nt":
        path.chmod(0o700)
        return
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    token, descriptor, sid_text = wintypes.HANDLE(), ctypes.c_void_p(), wintypes.LPWSTR()
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    try:
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
            raise ProfileError(_INVALID)
        needed = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not 0 < needed.value <= 65536:
            raise ProfileError(_INVALID)
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buffer, needed, ctypes.byref(needed)):
            raise ProfileError(_INVALID)
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            raise ProfileError(_INVALID)
        sddl = "D:P(A;OICI;FA;;;" + sid_text.value + ")(A;OICI;FA;;;SY)"
        if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(descriptor), None):
            raise ProfileError(_INVALID)
        if not advapi.SetFileSecurityW(str(path), 0x80000004, descriptor):
            raise ProfileError(_INVALID)
    finally:
        if token:
            kernel.CloseHandle(token)
        if descriptor:
            kernel.LocalFree(descriptor)
        if sid_text:
            kernel.LocalFree(ctypes.cast(sid_text, ctypes.c_void_p))


def _safe_path(path: Path):
    # Inspect lexical ancestors before resolve(), which would hide a symlink.
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ProfileError(_INVALID)
    for part in path.parts[1:]:
        if (":" in part or part in {".", ".."} or part.rstrip(" .") != part
                or any(ord(c) < 32 or c in '<>"|?*' for c in part)):
            raise ProfileError(_INVALID)
    for item in [*reversed(path.parents), path]:
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ProfileError(_INVALID)


class PrivateProfileStore:
    """Read/write only fixed private filenames under an explicitly authorized root.

    The caller must hold the local OS mutex for *all* operations. Supply a new
    user-private folder outside installation/data/sync folders. No existing files
    are opened in __init__. Corrupt or wrong-user DPAPI records fail closed; never
    delete them or silently regenerate identity. A claim is persisted before any
    request. Uncertain network outcomes must retain both device and claim files.
    """

    def __init__(self, private_root: Path):
        self._root = Path(private_root)
        try:
            _safe_path(self._root)
            if self._root == Path(self._root.anchor):
                raise ProfileError(_INVALID)
            if not self._root.exists():
                self._root.mkdir(mode=0o700)  # Parent must already exist.
            _safe_path(self._root)
            if not self._root.is_dir():
                raise ProfileError(_INVALID)
            _secure_root(self._root)
        except (OSError, ValueError):
            raise ProfileError(_INVALID) from None

    def _path(self, kind):
        if kind not in _PURPOSES:
            raise ProfileError(_INVALID)
        path = self._root / (kind + ".dpapi")
        _safe_path(path)
        return path

    def _raw_record(self, kind):
        try:
            path = self._path(kind)
            if not path.exists():
                return None
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
                raise ProfileError(_INVALID)
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                _safe_path(path)
                if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                        or opened.st_size > MAX_BYTES
                        or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
                    raise ProfileError(_INVALID)
                return stream.read(MAX_BYTES + 1)
        except (OSError, ValueError):
            raise ProfileError(_INVALID) from None

    def _read(self, kind):
        try:
            raw = self._raw_record(kind)
            if raw is None:
                return None
            value = _json(_dpapi(raw, kind, decrypt=True))
            _exact(value, {"version", "kind", "data"})
            if (type(value["version"]) is not int or value["version"] != 1
                    or value["kind"] != kind or type(value["data"]) is not dict):
                raise ProfileError(_INVALID)
            return value["data"]
        except (OSError, ValueError):
            raise ProfileError(_INVALID) from None

    def _write(self, kind, data, *, overwrite=False, backup=False):
        temporary = None
        try:
            target = self._path(kind)
            if target.exists() and not overwrite:
                raise ProfileError("기존 보호된 설정을 덮어쓰지 않습니다.")
            raw = _dpapi(_encode({"version": 1, "kind": kind, "data": data}), kind)
            if target.exists():
                # Validate before replacing even when overwrite was explicit.
                self._read(kind)
                if backup:
                    original = self._raw_record(kind)
                    if original is None:
                        raise ProfileError(_INVALID)
                    preserved = self._root / (kind + ".preserved-" + secrets.token_hex(16) + ".dpapi")
                    _safe_path(preserved)
                    with preserved.open("xb") as stream:
                        stream.write(original)
                        stream.flush()
                        os.fsync(stream.fileno())
            temporary = self._root / (".pending-" + secrets.token_hex(16))
            _safe_path(temporary)
            with temporary.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            self._path(kind)
            if overwrite:
                os.replace(temporary, target)
            elif os.name == "nt":
                os.rename(temporary, target)  # Atomic and refuses existing target on Windows.
            else:
                os.link(temporary, target)  # Atomic no-clobber publication on POSIX.
                temporary.unlink()
        except (OSError, ValueError):
            raise ProfileError(_INVALID) from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def load_settings(self) -> ConnectionSettings | None:
        """Load configured settings; missing is None, unreadable is an error."""
        value = self._read("profile")
        return None if value is None else ConnectionSettings.from_mapping(value)

    def save_settings(self, settings: ConnectionSettings, *, overwrite: bool = False) -> None:
        """Save settings; explicit overwrite preserves the exact old encrypted bytes."""
        if type(settings) is not ConnectionSettings or type(overwrite) is not bool:
            raise ProfileError(_INVALID)
        self._write("profile", settings._mapping(), overwrite=overwrite, backup=overwrite)

    def repair_credentials(self, settings: ConnectionSettings) -> None:
        """Correct credentials for this binding while preserving device/claim bytes.

        The caller holds the fixed local OS mutex. This is not service migration
        or permission to abandon an uncertain claim on a different coordinator.
        """
        if type(settings) is not ConnectionSettings:
            raise ProfileError(_INVALID)
        current = self.load_settings()
        if (current is None or current.coordinator_origin != settings.coordinator_origin
                or current.tunnel_id != settings.tunnel_id):
            raise ProfileError(_INVALID)
        self.load_claim()  # Validate recovery state before touching credentials.
        self.save_settings(settings, overwrite=True)

    def load_or_create_device(self) -> DeviceIdentity:
        """Under the OS mutex, load identity or persist a new one before any claim."""
        value = self._read("device")
        if value is not None:
            _exact(value, {"owner_id", "proof"})
            return DeviceIdentity(**value)
        if self._path("claim").exists():
            raise ProfileError(_INVALID)  # Do not orphan an existing server ownership proof.
        identity = DeviceIdentity(secrets.token_hex(16), secrets.token_urlsafe(32))
        self._write("device", {"owner_id": identity.owner_id, "proof": identity.proof})
        return identity

    def load_claim(self) -> ClaimState | None:
        """Load recoverable state and require it to match the existing device file."""
        value = self._read("claim")
        if value is None:
            return None
        _exact(value, {"owner_id", "proof", "generation", "phase"})
        state = ClaimState(**value)
        identity = self._read("device")
        _exact(identity, {"owner_id", "proof"})
        if identity != {"owner_id": state.owner_id, "proof": state.proof}:
            raise ProfileError(_INVALID)
        return state

    def prepare_claim(self) -> ClaimState:
        """Persist nonce/proof BEFORE the first claim request; reuse after response loss.

        Call only under the caller's OS mutex. Returning a previous owned/releasing
        record means recover its server state; it does not itself grant permission.
        """
        prior = self.load_claim()
        if prior is not None:
            return prior
        identity = self.load_or_create_device()
        state = ClaimState(identity.owner_id, identity.proof)
        self.save_claim(state)
        return state

    def save_claim(self, state: ClaimState) -> None:
        """Persist confirmed generation/phase while retaining the same identity/proof."""
        if type(state) is not ClaimState:
            raise ProfileError(_INVALID)
        identity = self._read("device")
        _exact(identity, {"owner_id", "proof"})
        if identity != {"owner_id": state.owner_id, "proof": state.proof}:
            raise ProfileError(_INVALID)
        if self._path("claim").exists():
            self.load_claim()  # Never overwrite an unrecognized recovery record.
        self._write("claim", {"owner_id": state.owner_id, "proof": state.proof,
                              "generation": state.generation, "phase": state.phase}, overwrite=True)

    def clear_claim_after_release(self, *, quiesced: bool, released: bool) -> None:
        """Explicitly clear only after managed processes stopped AND server release succeeded.

        Retain state on every uncertain outcome. Device identity is never removed.
        """
        if quiesced is not True or released is not True:
            raise ProfileError(_INVALID)
        self.load_claim()
        try:
            self._path("claim").unlink(missing_ok=True)
        except OSError:
            raise ProfileError(_INVALID) from None
