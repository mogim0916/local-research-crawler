"""Draft private coordinator client; never starts a server on uncertain ownership."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import urlsplit

import httpx


class OwnershipUnavailable(ValueError):
    pass


class OwnershipBusy(ValueError):
    pass


class OwnershipLost(ValueError):
    pass


class OwnershipAuthenticationRejected(OwnershipLost):
    """An explicit HTTP 401/403, eligible for credential repair."""


class OwnershipResponseUnclear(OwnershipUnavailable):
    """Protocol/platform response that cannot establish ownership or auth failure."""


def _unclear():
    return OwnershipResponseUnclear(
        "공유 잠금 응답 형식을 확인할 수 없습니다. 앱을 다시 시도하고, 계속되면 "
        "앱을 종료한 뒤 'repair-connection' 실행으로 연결 설정을 복구하세요.")


_DEVICE_LABEL_RE = re.compile(r"크롤러 PC-[0-9a-f]{4}")
_STATUS_TIMEOUT_SECONDS = 3.0


def _credential(value):
    return isinstance(value, str) and 32 <= len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def _safe_device_label(value):
    return value if type(value) is str and _DEVICE_LABEL_RE.fullmatch(value) else None


def _archive_head(value):
    """Accept only bounded public library metadata, never response prose."""
    if value is None:
        return None
    if (type(value) is not dict or set(value) != {
            "key_id", "head_revision", "head_object", "head_kind", "head_owner_id",
            "head_generation", "updated_at"}):
        raise _unclear()
    for key, length in (("key_id", 64), ("head_object", 32), ("head_owner_id", 32)):
        if type(value[key]) is not str or not re.fullmatch(r"[0-9a-f]{%d}" % length, value[key]):
            raise _unclear()
    if (value["head_kind"] not in ("seed", "final")
            or type(value["head_revision"]) is not int or not 0 < value["head_revision"] <= 2**53 - 1
            or type(value["head_generation"]) is not int or not 0 < value["head_generation"] <= 2**53 - 1
            or type(value["updated_at"]) is not str or not 0 < len(value["updated_at"]) <= 128):
        raise _unclear()
    return dict(value)


def _archive_json(data):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise _unclear()
            value[key] = item
        return value

    def invalid(_):
        raise _unclear()

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


class SharedOwnership:
    """Non-expiring ownership. Call only under the app's local instance lock.

    Persist owner/proof before claim; orderly stop must precede release. A lost
    response is never interpreted as permission, and no request is retried.
    """
    def __init__(self, origin: str, service_token: str, api_key: str, owner_id: str, proof: str,
                 device_label: str, *, client: httpx.AsyncClient | None = None, archive_mode=False):
        if type(archive_mode) is not bool:
            raise ValueError("공유 보관함 연결 모드를 확인하세요.")
        try:
            parts = urlsplit(origin)
            valid_origin = (parts.scheme == "https" and parts.hostname and parts.port in {None, 443}
                            and not parts.username and not parts.password and parts.path in {"", "/"}
                            and not parts.query and not parts.fragment)
        except (ValueError, TypeError):
            valid_origin = False
        if not valid_origin:
            raise ValueError("공유 잠금 서비스의 HTTPS 주소를 확인하세요.")
        if (not _credential(service_token) or not _credential(api_key)
                or not isinstance(owner_id, str) or not re.fullmatch(r"[0-9a-f]{32}", owner_id)
                or not isinstance(proof, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", proof)
                or not isinstance(device_label, str) or not device_label.strip()
                or len(device_label) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in device_label)):
            raise ValueError("공유 잠금 연결 설정이 올바르지 않습니다.")
        self._origin = origin.rstrip("/")
        self._headers = {"OAI-Sites-Authorization": "Bearer " + service_token,
                         "Authorization": "Bearer " + api_key}
        self._owner, self._proof, self._label = owner_id, proof, device_label
        self._generation = None
        self._valid = False
        self._archive_mode = archive_mode
        self._library = None
        self._archive_release = None
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(5, connect=3), trust_env=False, follow_redirects=False)
        self._mutation = asyncio.Lock()

    @property
    def owned(self):
        return self._valid and self._generation is not None

    @property
    def library(self):
        return dict(self._library) if self._library is not None else None

    @property
    def archive_release_ready(self):
        return self._archive_release is not None

    def claim_context(self):
        """Return the current fence to the ciphertext transport; never persist it there."""
        if not self.owned:
            raise OwnershipLost("이 컴퓨터의 실행 권한을 확인할 수 없습니다.")
        return self._body()

    def set_archive_release(self, key_id, known_revision):
        """Called only after the caller confirmed archive sync/unchanged head."""
        if not self._archive_mode or not self.owned:
            raise OwnershipLost("보관함을 반납할 실행 권한을 확인할 수 없습니다.")
        if (type(known_revision) is not int or not 0 <= known_revision <= 2**53 - 1
                or (key_id is None and known_revision != 0)
                or (key_id is not None and (type(key_id) is not str
                    or not re.fullmatch(r"[0-9a-f]{64}", key_id) or known_revision == 0))):
            raise ValueError("보관함 저장 확인 상태를 확인하세요.")
        self._archive_release = (key_id, known_revision)

    def clear_archive_release(self):
        self._archive_release = None

    async def aclose(self):
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, action, body=None, *, method="POST", path_prefix=None, timeout=7,
                       allowed_statuses=(200, 409), strict_json=False):
        try:
            async with asyncio.timeout(timeout):
                if path_prefix is None:
                    prefix = "/api/v2/lock/" if self._archive_mode and action in {"claim", "release"} else "/api/lock/"
                else:
                    prefix = path_prefix
                request_kwargs = {"headers": self._headers, "follow_redirects": False}
                if method != "GET":
                    request_kwargs["json"] = body
                async with self._client.stream(method, self._origin + prefix + action,
                                               **request_kwargs) as response:
                    if response.status_code in {401, 403}:
                        raise OwnershipAuthenticationRejected("공유 연결 인증이 거절됐습니다. 연결 설정을 복구하세요.")
                    if 300 <= response.status_code < 400:
                        raise _unclear()
                    if response.status_code not in allowed_statuses:
                        raise OwnershipUnavailable("공유 잠금을 일시적으로 확인할 수 없습니다. 잠시 뒤 다시 시도하세요.")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 16384:
                            raise _unclear()
                    try:
                        value = _archive_json(data) if (self._archive_mode or strict_json) else json.loads(data)
                    except (ValueError, UnicodeError, RecursionError):
                        raise _unclear() from None
                    if not isinstance(value, dict):
                        raise _unclear()
                    return response.status_code, value
        except (OwnershipUnavailable, OwnershipLost):
            raise
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeError):
            raise OwnershipUnavailable("공유 잠금 서비스에 연결할 수 없습니다.") from None

    async def _lookup_busy_label(self):
        """Perform one bounded read-only status check; never grants ownership."""
        try:
            _, result = await self._request(
                "status", method="GET", path_prefix="/api/lock/",
                timeout=_STATUS_TIMEOUT_SECONDS, allowed_statuses=(200,), strict_json=True)
        except OwnershipUnavailable:
            return None
        if (set(result) != {"active", "holder", "automatic_takeover"}
                or result["active"] is not True or result["automatic_takeover"] is not False):
            return None
        holder = result["holder"]
        if (type(holder) is not dict
                or set(holder) != {"device_label", "acquired_at", "generation"}
                or type(holder["generation"]) is not int or not 0 < holder["generation"] <= 2**53 - 1
                or type(holder["acquired_at"]) is not str or not 0 < len(holder["acquired_at"]) <= 128
                or not holder["acquired_at"].strip()
                or any(ord(c) < 32 or ord(c) == 127 for c in holder["acquired_at"])):
            return None
        return _safe_device_label(holder["device_label"])

    def _busy_message(self, label):
        same_label = label is not None and label == self._label
        if self._archive_mode:
            if same_label:
                return (f"이 PC와 같은 이름({label})이 보관함 사용 권한을 갖고 있는 것으로 확인됐습니다. "
                        "다른 PC의 이름이 같거나 이 PC의 이전 실행 기록이 남아 있을 수 있습니다. "
                        "사용 중인 크롤러가 있다면 ‘앱 종료’로 저장이 끝날 때까지 기다려 주세요. "
                        "이후 이 창을 닫고 이 PC의 연결 상태를 확인한 뒤 다시 여세요. 복구 기록은 보존됩니다.")
            if label is not None:
                return (f"{label}가 보관함 사용 권한을 갖고 있습니다. "
                        "그 PC에서 크롤러를 열고 ‘앱 종료’를 눌러 저장이 끝날 때까지 기다려 주세요. "
                        "이후 이 창을 닫고 이 PC에서 크롤러를 다시 여세요.")
            return ("다른 PC가 보관함 사용 권한을 갖고 있을 수 있습니다. "
                    "사용 중인 PC에서 크롤러를 열고 ‘앱 종료’를 눌러 저장이 끝날 때까지 기다려 주세요. "
                    "이후 이 창을 닫고 이 PC에서 크롤러를 다시 여세요.")
        if same_label:
            return (f"이 PC와 같은 이름({label})의 실행 권한 기록이 남아 있습니다. "
                    "다른 컴퓨터의 이름이 같거나 이전 실행 기록일 수 있으니 열려 있는 앱을 종료하고 "
                    "복구 기록을 보존한 채 다시 열어주세요.")
        if label is not None:
            return f"{label}에서 사용 중입니다. 그 컴퓨터의 앱을 종료한 뒤 다시 열어주세요."
        return "다른 컴퓨터가 사용 중입니다. 그 컴퓨터의 앱을 종료한 뒤 다시 열어주세요."

    def _body(self):
        return {"owner_id": self._owner, "proof": self._proof, "generation": self._generation}

    async def claim(self):
        async with self._mutation:
            self._valid = False
            self._library = None
            self.clear_archive_release()
            status, result = await self._request("claim", {
                "owner_id": self._owner, "proof": self._proof, "device_label": self._label})
            if status == 409:
                if "holder" in result:
                    holder = result.get("holder")
                    label = _safe_device_label(holder.get("device_label")) if isinstance(holder, dict) else None
                elif result.get("error") == "in_use" and result.get("automatic_takeover", False) is False:
                    label = await self._lookup_busy_label()
                else:
                    label = None
                raise OwnershipBusy(self._busy_message(label))
            generation = result.get("generation")
            if (result.get("status") != "owned" or type(generation) is not int
                    or not 0 < generation <= 2**53 - 1 or result.get("automatic_takeover") is not False):
                raise _unclear()
            if self._archive_mode:
                if set(result) != {"status", "generation", "automatic_takeover", "library"}:
                    raise _unclear()
                self._library = _archive_head(result["library"])
            self._generation, self._valid = generation, True
            result = {"generation": generation, "owned": True}
            if self._archive_mode:
                result["library"] = self.library
            return result

    async def verify(self):
        if not self.owned:
            raise OwnershipLost("이 컴퓨터의 실행 권한을 확인할 수 없습니다.")
        expected_generation = self._generation
        try:
            status, result = await self._request("verify", self._body())
            if not self.owned or self._generation != expected_generation:
                raise OwnershipLost("이 컴퓨터의 실행 권한이 유효하지 않습니다.")
            if status == 409 and result.get("error") == "not_owned":
                raise OwnershipLost("이 컴퓨터의 실행 권한이 유효하지 않습니다.")
            if (status != 200 or result.get("status") != "owned"
                    or type(result.get("generation")) is not int
                    or result.get("automatic_takeover") is not False):
                raise _unclear()
            if result["generation"] != expected_generation:
                raise OwnershipLost("이 컴퓨터의 실행 권한이 유효하지 않습니다.")
        except OwnershipLost:
            self._valid = False
            raise
        return True

    async def release_after_stop(self, *, quiesced: bool):
        if quiesced is not True:
            raise ValueError("소유한 서버와 연결이 종료된 뒤에만 실행 권한을 반납합니다.")
        async with self._mutation:
            if self._archive_mode and not self.archive_release_ready:
                raise OwnershipUnavailable("보관함 저장 확인 뒤에 실행 권한을 반납합니다.")
            self._valid = False
            if self._generation is None:
                raise OwnershipLost("반납할 실행 권한을 확인할 수 없습니다.")
            body = self._body()
            if self._archive_mode:
                body.update(key_id=self._archive_release[0], known_revision=self._archive_release[1])
            status, result = await self._request("release", body)
            if (status != 200 or result.get("status") != "released"
                    or type(result.get("generation")) is not int
                    or result.get("generation") != self._generation):
                raise OwnershipLost("실행 권한 반납을 확인하지 못했습니다. 이 PC에서 다시 확인하세요.")
            self._generation = None
            self.clear_archive_release()
            return True
