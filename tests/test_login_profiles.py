"""Only synthetic login state. The non-Windows stand-in also authenticates every byte."""

from __future__ import annotations

import json
import multiprocessing
import os
import secrets
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from threading import Barrier

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from local_crawler import login_profiles as profiles
from local_crawler.login_profiles import LoginProfiles, ProfileProblem

SITE = "example.co.kr"
URL = "https://app.example.co.kr/account"
SECRET = "cookie-" + secrets.token_hex(20)
TOKEN = "storage-" + secrets.token_hex(20)
KEY = AESGCM.generate_key(bit_length=128)


class Sealer:
    def __init__(self, key=KEY):
        self.cipher = AESGCM(key)

    def protect(self, raw):
        nonce = os.urandom(12)
        return nonce + self.cipher.encrypt(nonce, raw, None)

    def unprotect(self, raw):
        return self.cipher.decrypt(raw[:12], raw[12:], None)


@pytest.fixture
def store(tmp_path):
    return LoginProfiles(tmp_path, protector=Sealer())


def cookie(name="sid", domain=".example.co.kr", **other):
    return dict({"name": name, "domain": domain, "value": SECRET, "path": "/", "expires": -1,
                 "secure": True, "httpOnly": True, "sameSite": "Lax"}, **other)


def storage(origin="https://app.example.co.kr"):
    return {"origin": origin, "localStorage": [{"name": "인증", "value": TOKEN}]}


def state(*cookies):
    return {"cookies": list(cookies) or [cookie()], "origins": [storage()]}


def test_metadata_and_storage_never_escape(tmp_path, store, caplog, monkeypatch):
    writes = []
    real_replace = os.replace

    def check_tmp(src, dst):
        writes.append(Path(src).read_bytes())
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", check_tmp)
    expiry = time.time() + 3600
    profile = store.save("연구용 研究", "app.example.co.kr",
                         state(cookie(expires=expiry), cookie("short", expires=expiry - 100)))
    assert profile.site == SITE and profile.used_at is None and profile.expires_at == expiry
    loaded = LoginProfiles(tmp_path, protector=Sealer()).state_for(profile.id, URL)
    assert loaded["cookies"][0]["value"] == SECRET and loaded["origins"] == [storage()]
    current, = store.list()
    assert current.used_at >= current.created_at
    assert writes and len(list(tmp_path.iterdir())) == 1
    for path in tmp_path.rglob("*"):
        assert SITE not in path.name and profile.name not in path.name
        if path.is_file():
            writes.append(path.read_bytes())
    for raw in writes:
        for private in (SECRET, TOKEN, SITE, profile.name, profile.id):
            assert private.encode() not in raw
    output = repr([store, loaded, loaded["cookies"], loaded["origins"], current]) + caplog.text
    output += json.dumps(asdict(current))
    assert SECRET not in output and TOKEN not in output


def test_cookie_scope_and_storage_origin(store):
    cookies = [
        cookie("domain"), cookie("host", "app.example.co.kr"), cookie("parent", SITE),
        cookie("sub", ".app.example.co.kr"), cookie("plain", secure=False),
        cookie("admin", path="/admin"), cookie("inside", path="/admin/"),
        cookie("old", expires=time.time() - 1),
    ]
    origins = [storage(), storage("https://example.co.kr"), storage("https://app.example.co.kr:8443"),
               storage("http://app.example.co.kr"), storage("https://app.example.co.kr/other")]
    profile = store.save("검사", SITE, {"cookies": cookies, "origins": origins})

    def check(url, expected, origin=None):
        result = store.state_for(profile.id, url)
        assert [c["name"] for c in result["cookies"]] == expected.split()
        assert result["origins"] == ([storage(origin)] if origin else [])

    check(URL, "domain host sub plain", "https://app.example.co.kr")
    check("https://app.example.co.kr:8443/admin", "domain host sub plain admin", origins[2]["origin"])
    check("https://app.example.co.kr:443/admin/edit", "domain host sub plain admin inside", origins[0]["origin"])
    check("https://m.app.example.co.kr/administer", "domain sub plain")
    check("https://example.co.kr/", "domain parent plain", origins[1]["origin"])
    check("http://app.example.co.kr/", "plain")


def test_prefixes_partitions_and_expiry_after_save(store, monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    host = "app.example.co.kr"
    valid = [cookie("__Host-good", host), cookie("__Secure-good"), cookie("exp", expires=now + 5)]
    invalid = [cookie("__Host-domain"), cookie("__Host-path", host, path="/account"), cookie("__Host-no", host,
               secure=False), cookie("__Secure-no", secure=False), cookie("__secure-mixed", secure=False),
               cookie("partition", partitionKey="https://example.co.kr"), cookie("opaque", partitionKeyOpaque=True),
               cookie("partition2", partitioned=True), cookie("deleted", expires=0),
               cookie("x", secure="false"), cookie("z", expires=float("nan")), cookie("q", expires=True)]
    profile = store.save("세션", SITE, state(*valid, *invalid))
    assert store.state_for(profile.id, URL)["cookies"] == valid
    now += 6
    assert store.state_for(profile.id, URL)["cookies"] == valid[:-1]


@pytest.mark.parametrize("bad", ["evil-example.co.kr", "example.co.kr.evil.net", "co.kr", "login.provider.net",
                                 "example.co.kr.", "example.co.kr@other.net", "앱.example.net"])
def test_no_foreign_login_state(store, bad):
    foreign = {"cookies": [cookie(domain=bad)], "origins": [storage("https://" + bad)]}
    with pytest.raises(ProfileProblem, match="찾지 못"):
        store.save("연구", SITE, foreign)
    profile = store.save("연구", SITE, state())
    with pytest.raises(ProfileProblem):
        store.state_for(profile.id, "https://" + bad)
    store.refresh(profile.id, foreign)
    assert store.state_for(profile.id, URL) == state()


@pytest.mark.parametrize("site", ["co.kr", "com", "co.uk", "127.0.0.1", "a.localhost", "a..com", "a/b.com"])
def test_cannot_claim_a_suffix_or_local_address(store, site):
    with pytest.raises(ProfileProblem):
        store.save("가", site, {"cookies": [cookie(domain=site)]})


def test_unicode_shared_host_and_rotation(store):
    profile = store.save("한국어", "한글.한국", {"origins": [storage("https://앱.한글.한국")]})
    result = store.state_for(profile.id, "https://앱.한글.한국/소식")
    assert result["origins"][0]["localStorage"] == storage()["localStorage"]
    assert store.state_for(profile.id, "https://한글.한국/")["origins"] == []
    own = cookie(domain="mine.github.io")
    profile = store.save("공유", "mine.github.io",
                         {"cookies": [own, cookie(domain=".github.io"), cookie(domain=".mine.github.io")]})
    assert store.state_for(profile.id, "https://mine.github.io/")["cookies"] == [own]
    with pytest.raises(ProfileProblem):
        store.state_for(profile.id, "https://other.github.io/")
    profile = store.save("연구용", SITE, state())
    rotated = state(cookie(value="rotated"))
    store.refresh(profile.id, rotated)
    store.refresh(profile.id, {})
    assert store.state_for(profile.id, URL) == rotated
    assert store.delete(profile.id) and not store.delete(profile.id)


def test_partial_refresh_preserves_other_sign_ins(store):
    app, identity = "https://app.example.com", "https://id.example.com"
    common = cookie(domain=".example.com")
    login = cookie(domain="id.example.com")
    cart = cookie(domain="app.example.com", path="/cart")
    saved = store.save("개인", "example.com", {"cookies": [common, login, cart],
                                             "origins": [storage(app), storage(identity)]})
    expected = [store.state_for(saved.id, url) for url in (identity, app + "/cart")]
    home = store.state_for(saved.id, app + "/home")
    assert home["cookies"] == [common]
    home["cookies"][0]["value"] = "rotated"
    store.refresh(saved.id, home)
    for snapshot, url in zip(expected, (identity, app + "/cart")):
        assert len(snapshot["cookies"]) == 2 and len(snapshot["origins"]) == 1
        snapshot["cookies"][0]["value"] = "rotated"
        assert store.state_for(saved.id, url) == snapshot


def test_scoped_refresh_respects_newer_edits_and_deletions(store, tmp_path, caplog):
    other = LoginProfiles(tmp_path, protector=Sealer())
    initial = state(cookie(), cookie("remove"), cookie("independent"), cookie(path="/cart"))
    initial["origins"][0]["localStorage"] += [{"name": "remove", "value": TOKEN}, {"name": "언어", "value": "ko"}]
    key = store.save("두 창", SITE, initial).id
    early = store.state_for(key, URL)
    later = other.state_for(key, URL)
    current = deepcopy(later)
    current["cookies"][0]["value"] = "latest"
    current["cookies"].pop(1)
    entries = current["origins"][0]["localStorage"]
    entries[0]["value"] = "latest"
    entries.pop(1)
    entries.append({"name": "new", "value": "latest"})
    other.refresh(key, current, previous=later)
    stale = deepcopy(early)
    stale["cookies"][0]["value"] = "older"
    stale["cookies"][1]["value"] = "removed"
    stale["cookies"][2]["value"] = "fresh"
    stale["origins"][0]["localStorage"][2]["value"] = "ja"
    stale["origins"][0]["localStorage"].append({"name": "new", "value": "older"})
    store.refresh(key, stale, previous=early)
    result = other.state_for(key, "https://app.example.co.kr/cart")
    assert result["cookies"] == [cookie(value="latest"), cookie("independent", value="fresh"), cookie(path="/cart")]
    assert result["origins"][0]["localStorage"] == [
        {"name": "인증", "value": "latest"}, {"name": "언어", "value": "ja"}, {"name": "new", "value": "latest"},
    ]
    for secret in (SECRET, TOKEN):
        assert secret not in repr((early, later, result, store, other)) + caplog.text
        assert all(secret.encode() not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


def test_two_stores_rotate_in_parallel(store, tmp_path):
    other = LoginProfiles(tmp_path, protector=Sealer())
    identity = "https://id.example.co.kr"
    initial = state(cookie(), cookie(domain="id.example.co.kr"), cookie(path="/cart"))
    initial["origins"].append(storage(identity))
    key = store.save("동시 갱신", SITE, initial).id
    together = Barrier(2, timeout=10)

    def rotate(client, url, index, value):
        previous = client.state_for(key, url)
        updated = deepcopy(previous)
        updated["cookies"][index]["value"] = value
        updated["origins"][0]["localStorage"][0]["value"] = value
        together.wait()
        client.refresh(key, updated, previous=previous)

    with ThreadPoolExecutor(max_workers=2) as pool:
        app = pool.submit(rotate, store, URL, 0, "앱")
        login = pool.submit(rotate, other, identity, 1, "로그인")
        app.result(timeout=20)
        login.result(timeout=20)
    for url, expected in ((identity, "로그인"), ("https://app.example.co.kr/cart", "앱")):
        result = store.state_for(key, url)
        assert result["cookies"][0]["value"] == "앱"
        assert result["origins"][0]["localStorage"][0]["value"] == expected
        assert result["cookies"][1]["value"] == ("로그인" if url == identity else SECRET)


def test_stale_refresh_after_cookie_expiry(store, tmp_path, monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    other = LoginProfiles(tmp_path, protector=Sealer())
    key = store.save("만료", SITE, state(cookie(expires=now + 5), cookie("keep", expires=now + 5))).id
    before = store.state_for(key, URL)
    other.refresh(key, state(cookie("keep", expires=now + 5)), previous=other.state_for(key, URL))
    now += 6
    store.refresh(key, state(cookie(value="old"), cookie("keep", value="renewed")), previous=before)
    assert other.state_for(key, URL)["cookies"] == [cookie("keep", value="renewed")]


def test_concurrent_deletions_never_empty_a_working_profile(store, tmp_path):
    other = LoginProfiles(tmp_path, protector=Sealer())
    key = store.save("유지", SITE, {"cookies": [cookie("a"), cookie("b")]}).id
    earlier = store.state_for(key, URL)
    other.refresh(key, {"cookies": [cookie("a")]}, previous=other.state_for(key, URL))
    store.refresh(key, {"cookies": [cookie("b")]}, previous=earlier)
    assert other.state_for(key, URL)["cookies"] == [cookie("a")]


def test_stale_refresh_cannot_recreate_profile(store, tmp_path):
    other = LoginProfiles(tmp_path, protector=Sealer())
    key = store.save("삭제", SITE, state()).id
    previous = store.state_for(key, URL)
    store.refresh(key, {}, previous=previous)
    assert other.state_for(key, URL) == previous
    assert other.delete(key)
    with pytest.raises(ProfileProblem):
        store.refresh(key, state(cookie(value="rotated")), previous=previous)
    assert not store.list() and not list(tmp_path.glob("*.profile"))


def test_partial_refresh_checks_combined_limit(store):
    origins = [storage(f"https://o{i}.{SITE}") for i in range(128)]
    key = store.save("크기 제한", SITE, {"origins": origins}).id
    with pytest.raises(ProfileProblem):
        store.refresh(key, {"origins": [storage()]})
    assert store.state_for(key, origins[0]["origin"])["origins"] == origins[:1]


def test_unreadable_never_deleted_or_replaced(store, tmp_path, caplog):
    good = store.save("정상", SITE, state())
    bad = store.save("손상", SITE, state())
    file = next(tmp_path.glob(bad.id + ".*"))
    damaged = file.read_bytes()[10:]
    file.write_bytes(damaged)
    assert store.list() == [good]
    assert bad.id in str(store.problems) and caplog.text
    for operation in [lambda: store.delete(bad.id), lambda: store.refresh(bad.id, state()),
                      lambda: store.state_for(bad.id, URL), lambda: store.delete("../" + good.id)]:
        with pytest.raises(ProfileProblem):
            operation()
    assert file.read_bytes() == damaged
    other = LoginProfiles(tmp_path, protector=Sealer(os.urandom(16)))
    assert not other.list() and len(other.problems) == 2
    assert store.state_for(good.id, URL) == state()


def test_no_overwrite_on_collision_or_replace_error(store, tmp_path, monkeypatch):
    profile = store.save("먼저", SITE, state())
    path, = tmp_path.iterdir()
    before = path.read_bytes()
    monkeypatch.setattr(secrets, "token_hex", lambda n: profile.id)
    with pytest.raises(ProfileProblem):
        store.save("나중", SITE, state(cookie(value="x")))

    def refuse(*args):
        raise OSError(TOKEN)

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(ProfileProblem):
        store.refresh(profile.id, state(cookie(value="new")))
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == before


def test_file_exchanged_after_decryption_is_left_alone(tmp_path):
    class Swap(Sealer):
        def protect(self, raw):
            path, = tmp_path.glob("*.profile")
            replacement = tmp_path / "swap"
            replacement.write_bytes(b"foreign")
            os.replace(replacement, path)
            return super().protect(raw)

    profile = LoginProfiles(tmp_path, protector=Sealer()).save("검사", SITE, state())
    store = LoginProfiles(tmp_path, protector=Swap())
    with pytest.raises(ProfileProblem, match="변경"):
        store.refresh(profile.id, state(cookie(value="rotated")))
    path, = tmp_path.iterdir()
    assert path.read_bytes() == b"foreign"


def test_preserve_other_files_and_hard_links(store, tmp_path):
    unrelated = tmp_path / "my.profile"
    unrelated.write_bytes(b"mine")
    profile = store.save("가", SITE, state())
    path = next(tmp_path.glob(profile.id + ".*"))
    other = tmp_path / "other"
    try:
        os.link(path, other)
    except OSError:
        pytest.skip("Hard links are unavailable on the test volume")
    with pytest.raises(ProfileProblem):
        store.delete(profile.id)
    assert path.samefile(other) and unrelated.read_bytes() == b"mine"


def test_invalid_oversized_and_failing_protection_are_redacted(store, tmp_path, caplog, monkeypatch):
    profile = store.save("검사", SITE, state())

    def refuse(*args):
        raise ValueError(SECRET + TOKEN)

    broken = Sealer()
    monkeypatch.setattr(broken, "protect", refuse)
    monkeypatch.setattr(broken, "unprotect", refuse)
    other = LoginProfiles(tmp_path, protector=broken)
    huge = {"origins": [{"origin": "https://app.example.co.kr",
                         "localStorage": [{"name": "x", "value": TOKEN * 220000}]}]}
    for operation in (lambda: other.save("검사", SITE, state()), lambda: other.state_for(profile.id, URL),
                      lambda: store.refresh(profile.id, huge), lambda: store.save("검사", SITE, {"cookies": [1] * 4097}),
                      lambda: store.save("검사", SITE, {"cookies": [None, {}, {"domain": 3}]}),
                      lambda: store.state_for(profile.id, "https://x:" + SECRET + "@example.co.kr")):
        with pytest.raises(ProfileProblem) as error:
            operation()
        message = "".join(traceback.format_exception(error.value)) + repr(error.value) + caplog.text
        assert SECRET not in message and TOKEN not in message
    assert store.state_for(profile.id, URL) == state()


def test_non_windows_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    store = LoginProfiles(tmp_path)
    assert not store.available and not store.list()
    with pytest.raises(ProfileProblem):
        store.save("가", SITE, state())
    assert not list(tmp_path.iterdir())


def test_dpapi_call_contract(monkeypatch):
    # Exercise the native call boundary even on a machine where no Windows user profile is loaded.
    import ctypes
    from unittest.mock import Mock

    native = Mock()
    allocations = {}
    calls = []

    def call(source, description, entropy, reserved, prompt, flags, result):
        calls.append((description, reserved, prompt, flags, ctypes.string_at(entropy.data, entropy.size)))
        value = ctypes.string_at(source.data, source.size)
        buffer = ctypes.create_string_buffer(value[::-1])
        result.data, result.size = ctypes.addressof(buffer), len(value)
        allocations[result.data] = buffer
        return True

    def free(address):
        assert not any(allocations.pop(address).raw)

    native.CryptProtectData.side_effect = native.CryptUnprotectData.side_effect = call
    native.LocalFree.side_effect = free
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: native, raising=False)
    protector = profiles._DPAPI()
    value = b"a\0bc"
    sealed = protector.protect(value)
    assert sealed != value and protector.unprotect(sealed) == value
    assert calls == [(None, None, None, 1, profiles._ENTROPY)] * 2
    assert profiles._ENTROPY and not allocations
    assert native.CryptProtectData.call_count == native.CryptUnprotectData.call_count == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows current-user DPAPI")
def test_windows_dpapi_and_other_purpose(tmp_path, monkeypatch):
    from local_crawler.desktop.profile import ProfileError, _dpapi

    store = LoginProfiles(tmp_path)
    try:
        _dpapi(b"test", "profile")
    except ProfileError:
        assert not store.available
        with pytest.raises(ProfileProblem):
            store.save("검사", SITE, state())
        assert not list(tmp_path.iterdir())
        pytest.skip("Windows user DPAPI is unavailable to the existing desktop protector too")
    assert store.available
    profile = store.save("검사", SITE, state())
    assert LoginProfiles(tmp_path).state_for(profile.id, URL) == state()
    path, = tmp_path.iterdir()
    sealed = path.read_bytes()
    assert SECRET.encode() not in sealed and TOKEN.encode() not in sealed
    with monkeypatch.context() as patch:
        patch.setattr(profiles, "_ENTROPY", b"different purpose")
        assert store.list() == [] and store.problems
        with pytest.raises(ProfileProblem):
            store.delete(profile.id)
    assert path.read_bytes() == sealed and store.list()[0].id == profile.id


def _writer(folder, key, barrier, name):
    store = LoginProfiles(folder, protector=Sealer(key))
    barrier.wait(timeout=25)
    for _ in range(5):
        saved = store.save(name, SITE, state())
        assert store.state_for(saved.id, URL) == state()


def test_two_processes(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    children = [ctx.Process(target=_writer, args=(tmp_path, KEY, barrier, name)) for name in ("甲", "을")]
    for child in children:
        child.start()
    try:
        for child in children:
            child.join(timeout=45)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join(timeout=5)
    saved = LoginProfiles(tmp_path, protector=Sealer()).list()
    assert len({p.id for p in saved}) == 10 and {p.name for p in saved} == {"甲", "을"}
