"""Synthetic credentials only; local DPAPI tests never touch a real user profile."""
import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess

import pytest

from local_crawler.desktop import profile
from local_crawler.desktop.profile import (
    ClaimState,
    ConnectionSettings,
    PrivateProfileStore,
    ProfileError,
    export_activation,
    import_activation,
)


PASSWORD = "synthetic-password-for-tests"
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Real current-user DPAPI requires Windows")


@pytest.fixture
def settings():
    return ConnectionSettings("https://coordinator.example.invalid", "s" * 40, "a" * 40,
                              "tunnel_ab12_" + "b" * 32, "t" * 40)


def document(value):
    return json.dumps(value, separators=(",", ":")).encode()


def test_settings_roundtrip_exact_fields_and_redaction(settings):
    assert ConnectionSettings.from_mapping(settings._mapping()) == settings
    for invalid in ({}, {**settings._mapping(), "unknown": "sensitive"}):
        with pytest.raises(ProfileError) as error:
            ConnectionSettings.from_mapping(invalid)
        assert "sensitive" not in str(error.value)
    for secret in (settings.coordinator_service_token, settings.coordinator_api_key,
                   settings.tunnel_api_key, settings.tunnel_id):
        assert secret not in repr(settings)
        assert secret not in repr(settings.public_summary())


@pytest.mark.parametrize("origin", [
    "http://example.invalid", "https://user:password@example.invalid", "https://example.invalid/api",
    "https://example.invalid:444", "https://example.invalid?", "https://example.invalid#",
    "https://example.invalid:", "https://example.invalid\\evil", "https://exa mple.invalid",
    "https://example%00.invalid", "https://-invalid.example", "https:///example.invalid",
])
def test_invalid_origin_is_redacted(settings, origin):
    with pytest.raises(ProfileError) as error:
        replace(settings, coordinator_origin=origin)
    assert origin not in str(error.value)


@pytest.mark.parametrize("value", ["x" * 31, "x" * 4097, "x" * 31 + " ", "x" * 31 + "한", 123])
def test_invalid_credentials(settings, value):
    for field in ("coordinator_service_token", "coordinator_api_key", "tunnel_api_key"):
        with pytest.raises(ProfileError):
            replace(settings, **{field: value})


@pytest.mark.parametrize("value", ["tunnel_" + "A" * 32, "tunnel_bad_" + "b" * 32,
                                   "tunnel_" + "b" * 31, "tunnel_" + "b" * 33])
def test_invalid_tunnel_id(settings, value):
    with pytest.raises(ProfileError):
        replace(settings, tunnel_id=value)


def test_coordinator_key_matches_service_protocol_bound(settings):
    assert replace(settings, coordinator_api_key="a" * 256)
    with pytest.raises(ProfileError):
        replace(settings, coordinator_api_key="a" * 257)


def test_activation_is_settings_only_and_cross_platform(settings):
    raw = export_activation(settings, PASSWORD)
    assert len(raw) < profile.MAX_BYTES
    assert import_activation(raw, PASSWORD) == settings
    assert export_activation(settings, PASSWORD) != raw
    envelope = json.loads(raw)
    assert set(envelope) == {"version", "salt", "nonce", "ciphertext"}
    for value in settings._mapping().values():
        assert value.encode() not in raw
    # Independently authenticate/decrypt to inspect the actual plaintext field set.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = profile._activation_key(PASSWORD.encode(), base64.b64decode(envelope["salt"]))
    plain = AESGCM(key).decrypt(base64.b64decode(envelope["nonce"]),
                              base64.b64decode(envelope["ciphertext"]), profile._AAD)
    assert set(json.loads(plain)) == set(settings._mapping())
    assert all(word not in plain for word in (b"owner_id", b"proof", b"generation", b"control.key"))


def test_activation_wrong_password_tampering_and_malformed_share_error(settings):
    raw = export_activation(settings, PASSWORD)
    envelope = json.loads(raw)
    ciphertext = bytearray(base64.b64decode(envelope["ciphertext"]))
    ciphertext[-1] ^= 1
    envelope["ciphertext"] = base64.b64encode(ciphertext).decode()
    invalid = [(raw, "wrong-password-long-enough"), (document(envelope), PASSWORD),
               (b"not-json", PASSWORD), (b"{}", PASSWORD), (b"x" * 65537, PASSWORD)]
    messages = set()
    for payload, password in invalid:
        with pytest.raises(ProfileError) as error:
            import_activation(payload, password)
        messages.add(str(error.value))
        assert settings.coordinator_api_key not in str(error.value)
        assert password not in str(error.value)
    assert messages == {profile._ACTIVATION_INVALID}


@pytest.mark.parametrize("change", [
    {"version": True}, {"version": 2}, {"iterations": 1}, {"salt": "A" * 20},
    {"nonce": "A" * 20}, {"ciphertext": "A" * 32004}, {"salt": "!" * 24},
    {"salt": "A" * 22 + "B="},  # Noncanonical pad bits.
])
def test_activation_rejects_envelope_before_kdf(settings, monkeypatch, change):
    envelope = json.loads(export_activation(settings, PASSWORD))
    envelope.update(change)
    def forbidden(*args):
        pytest.fail("Malformed activation invoked the KDF")
    monkeypatch.setattr(profile, "_activation_key", forbidden)
    with pytest.raises(ProfileError):
        import_activation(document(envelope), PASSWORD)


def test_activation_rejects_duplicates_nested_recursion_and_invalid_password(settings):
    for raw in (b'{"version":1,"version":1}', b"[" * 1100 + b"]" * 1100):
        with pytest.raises(ProfileError):
            import_activation(raw, PASSWORD)
    for password in ("short", "x" * 1025, "\ud800" * 12):
        with pytest.raises(ProfileError):
            export_activation(settings, password)


def test_kdf_parameters_are_fixed(monkeypatch):
    captured = {}
    class FakeKDF:
        def __init__(self, **kwargs):
            captured.update(kwargs)
        def derive(self, password):
            assert password == b"synthetic"
            return b"x" * 32
    monkeypatch.setattr("cryptography.hazmat.primitives.kdf.pbkdf2.PBKDF2HMAC", FakeKDF)
    assert profile._activation_key(b"synthetic", b"s" * 16) == b"x" * 32
    assert captured["iterations"] == 600000
    assert captured["length"] == 32
    assert captured["algorithm"].name == "sha256"


@WINDOWS
def test_private_dpapi_roundtrip_overwrite_and_preservation(tmp_path, settings):
    store = PrivateProfileStore(tmp_path / "private")
    assert store.load_settings() is None
    store.save_settings(settings)
    assert store.load_settings() == settings
    original = (tmp_path / "private" / "profile.dpapi").read_bytes()
    assert settings.coordinator_api_key.encode() not in original
    with pytest.raises(ProfileError):
        store.save_settings(replace(settings, coordinator_api_key="n" * 40))
    assert (tmp_path / "private" / "profile.dpapi").read_bytes() == original
    replacement = replace(settings, coordinator_api_key="n" * 40)
    store.save_settings(replacement, overwrite=True)
    assert store.load_settings() == replacement
    preserved = list((tmp_path / "private").glob("profile.preserved-*.dpapi"))
    assert len(preserved) == 1 and preserved[0].read_bytes() == original
    assert not list((tmp_path / "private").glob(".pending-*"))


@WINDOWS
def test_dpapi_domains_tampering_and_existing_corruption_fail_closed(tmp_path, settings):
    raw = profile._dpapi(b"synthetic", "profile")
    assert profile._dpapi(raw, "profile", decrypt=True) == b"synthetic"
    for purpose, payload in [("device", raw), ("claim", raw), ("profile", raw[:-1])]:
        with pytest.raises(ProfileError):
            profile._dpapi(payload, purpose, decrypt=True)
    store = PrivateProfileStore(tmp_path / "private")
    store.save_settings(settings)
    path = tmp_path / "private" / "profile.dpapi"
    path.write_bytes(b"corrupt-synthetic")
    for operation in (store.load_settings, lambda: store.save_settings(settings, overwrite=True)):
        with pytest.raises(ProfileError):
            operation()
    assert path.read_bytes() == b"corrupt-synthetic"


@WINDOWS
def test_device_claim_durability_recovery_and_transfer_separation(tmp_path, settings):
    store = PrivateProfileStore(tmp_path / "pc-one")
    first = store.prepare_claim()
    assert first.phase == "claiming" and first.generation is None
    reopened = PrivateProfileStore(tmp_path / "pc-one")
    assert reopened.prepare_claim() == first
    assert reopened.load_or_create_device().proof == first.proof
    owned = replace(first, generation=7, phase="owned")
    reopened.save_claim(owned)
    assert reopened.load_claim() == owned
    reopened.save_claim(replace(owned, phase="releasing"))
    for quiesced, released in ((False, True), (True, False), (False, False)):
        with pytest.raises(ProfileError):
            reopened.clear_claim_after_release(quiesced=quiesced, released=released)
        assert reopened.load_claim() is not None
    second = PrivateProfileStore(tmp_path / "pc-two")
    second.save_settings(import_activation(export_activation(settings, PASSWORD), PASSWORD))
    other = second.prepare_claim()
    assert other.owner_id != first.owner_id and other.proof != first.proof
    reopened.clear_claim_after_release(quiesced=True, released=True)
    assert reopened.load_claim() is None
    assert reopened.load_or_create_device().owner_id == first.owner_id
    assert first.owner_id not in repr(first) and first.proof not in repr(first)


@WINDOWS
@pytest.mark.parametrize("kind", ["device", "claim"])
def test_unknown_existing_identity_or_claim_never_resets(tmp_path, kind):
    store = PrivateProfileStore(tmp_path / "private")
    store.prepare_claim()
    path = tmp_path / "private" / (kind + ".dpapi")
    path.write_bytes(b"synthetic-corruption")
    with pytest.raises(ProfileError):
        store.prepare_claim()
    assert path.read_bytes() == b"synthetic-corruption"


@WINDOWS
def test_null_or_missing_device_and_mismatched_claim_fail_closed(tmp_path):
    store = PrivateProfileStore(tmp_path / "private")
    first = store.prepare_claim()
    (tmp_path / "private" / "device.dpapi").unlink()
    with pytest.raises(ProfileError):
        store.load_or_create_device()
    # Even a valid DPAPI envelope with null data cannot mean missing identity.
    for data in (None, {"owner_id": "f" * 32, "proof": first.proof}):
        raw = profile._dpapi(document({"version": 1, "kind": "device", "data": data}), "device")
        (tmp_path / "private" / "device.dpapi").write_bytes(raw)
        with pytest.raises(ProfileError):
            store.prepare_claim()


@pytest.mark.parametrize("generation,phase", [(True, "owned"), (0, "owned"), (-1, "claiming"),
                                           (2**53, "owned"), (None, "owned"), (None, "other"),
                                           (None, [])])
def test_claim_validation(generation, phase):
    with pytest.raises(ProfileError):
        ClaimState("a" * 32, "b" * 43, generation, phase)


def test_path_escape_ads_and_root_symlink_rejected(tmp_path):
    for path in (Path("relative-private"), tmp_path / "secret:stream", tmp_path / "bad.",
                 tmp_path / ".." / "escape"):
        with pytest.raises(ProfileError):
            PrivateProfileStore(path)
    real = tmp_path / "actual"
    real.mkdir()
    link = tmp_path / "linked"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink permission unavailable; junction has a separate test")
    with pytest.raises(ProfileError):
        PrivateProfileStore(link)


@WINDOWS
def test_junction_root_or_ancestor_rejected(tmp_path):
    actual, junction = tmp_path / "actual", tmp_path / "junction"
    actual.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(actual)],
                   check=True, capture_output=True)
    for path in (junction, junction / "private"):
        with pytest.raises(ProfileError):
            PrivateProfileStore(path)
    assert not (actual / "private").exists()


@WINDOWS
def test_hardlinked_record_rejected(tmp_path, settings):
    store = PrivateProfileStore(tmp_path / "private")
    store.save_settings(settings)
    os.link(tmp_path / "private" / "profile.dpapi", tmp_path / "alias")
    with pytest.raises(ProfileError):
        store.load_settings()


@WINDOWS
def test_private_root_has_protected_current_user_and_system_dacl(tmp_path, settings):
    import ctypes
    from ctypes import wintypes

    store = PrivateProfileStore(tmp_path / "private")
    store.save_settings(settings)
    advapi, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")

    class ACL(ctypes.Structure):
        _fields_ = [("revision", wintypes.BYTE), ("reserved", wintypes.BYTE),
                    ("size", wintypes.WORD), ("ace_count", wintypes.WORD),
                    ("reserved2", wintypes.WORD)]

    class AceHeader(ctypes.Structure):
        _fields_ = [("type", wintypes.BYTE), ("flags", wintypes.BYTE), ("size", wintypes.WORD)]

    class AllowedAce(ctypes.Structure):
        _fields_ = [("header", AceHeader), ("mask", wintypes.DWORD), ("sid_start", wintypes.DWORD)]

    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p,
                                       wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                                                ctypes.POINTER(ctypes.c_void_p),
                                                ctypes.POINTER(wintypes.BOOL)]
    advapi.GetSecurityDescriptorControl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.WORD),
                                                   ctypes.POINTER(wintypes.DWORD)]
    advapi.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    advapi.IsValidSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.restype = wintypes.DWORD
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p

    def dacl_of(descriptor):
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
        assert advapi.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present),
                                               ctypes.byref(dacl), ctypes.byref(defaulted))
        assert present.value and dacl.value  # A null DACL would grant unrestricted access.
        return dacl

    def allowed_ace(dacl, index):
        pointer = ctypes.c_void_p()
        assert advapi.GetAce(dacl, index, ctypes.byref(pointer))
        ace = ctypes.cast(pointer, ctypes.POINTER(AllowedAce)).contents
        assert ace.header.type == 0  # ACCESS_ALLOWED_ACE_TYPE, not deny/object/callback.
        assert ace.mask == 0x001F01FF  # FILE_ALL_ACCESS.
        sid = ctypes.c_void_p(pointer.value + AllowedAce.sid_start.offset)
        assert advapi.IsValidSid(sid)
        assert AllowedAce.sid_start.offset + advapi.GetLengthSid(sid) <= ace.header.size
        return sid

    token, system_sid = wintypes.HANDLE(), ctypes.c_void_p()
    alias_descriptor, raw_descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    raw_sid_text = wintypes.LPWSTR()
    try:
        assert advapi.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token))
        length = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        assert 0 < length.value <= 65536
        token_user = ctypes.create_string_buffer(length.value)
        assert advapi.GetTokenInformation(token, 1, token_user, length, ctypes.byref(length))
        current_sid = ctypes.cast(token_user, ctypes.POINTER(ctypes.c_void_p))[0]
        assert advapi.IsValidSid(current_sid)
        assert advapi.ConvertStringSidToSidW("S-1-5-18", ctypes.byref(system_sid))

        for path in (tmp_path / "private", tmp_path / "private" / "profile.dpapi"):
            length = wintypes.DWORD()
            advapi.GetFileSecurityW(str(path), 4, None, 0, ctypes.byref(length))
            assert 0 < length.value <= 65536
            descriptor = ctypes.create_string_buffer(length.value)
            assert advapi.GetFileSecurityW(str(path), 4, descriptor, length, ctypes.byref(length))
            dacl = dacl_of(descriptor)
            assert ctypes.cast(dacl, ctypes.POINTER(ACL)).contents.ace_count == 2
            matches = []
            for index in range(2):
                sid = allowed_ace(dacl, index)
                matches.append((bool(advapi.EqualSid(sid, current_sid)),
                                bool(advapi.EqualSid(sid, system_sid))))
            assert sorted(matches) == [(False, True), (True, False)]
            if path.is_dir():
                control, revision = wintypes.WORD(), wintypes.DWORD()
                assert advapi.GetSecurityDescriptorControl(descriptor, ctypes.byref(control),
                                                           ctypes.byref(revision))
                assert control.value & 0x1000  # SE_DACL_PROTECTED.

        # SDDL may render the local Administrator account as LA rather than its raw
        # SID (CI runs as RID 500). Exercise both spellings without assuming that
        # the current local developer account is itself the Administrator account.
        assert advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;OICI;FA;;;LA)(A;OICI;FA;;;SY)", 1, ctypes.byref(alias_descriptor), None)
        alias_sid = allowed_ace(dacl_of(alias_descriptor), 0)
        assert advapi.ConvertSidToStringSidW(alias_sid, ctypes.byref(raw_sid_text))
        raw_sddl = "D:P(A;OICI;FA;;;" + raw_sid_text.value + ")(A;OICI;FA;;;S-1-5-18)"
        assert advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            raw_sddl, 1, ctypes.byref(raw_descriptor), None)
        for index in range(2):
            assert advapi.EqualSid(allowed_ace(dacl_of(alias_descriptor), index),
                                   allowed_ace(dacl_of(raw_descriptor), index))
    finally:
        if token:
            kernel.CloseHandle(token)
        for allocated in (system_sid, alias_descriptor, raw_descriptor):
            if allocated:
                kernel.LocalFree(allocated)
        if raw_sid_text:
            kernel.LocalFree(ctypes.cast(raw_sid_text, ctypes.c_void_p))


def test_unsupported_platform_dpapi_fails_closed(monkeypatch):
    monkeypatch.setattr(profile.os, "name", "unsupported")
    with pytest.raises(ProfileError):
        profile._dpapi(b"synthetic", "device")
