"""Independent archive credentials, synthetic activation and private temp records only."""
import base64
from dataclasses import replace
import json
import os

import pytest

from local_crawler import archive_key
from local_crawler.desktop import connection, profile
from local_crawler.desktop.profile import (
    ActivationProfile, ArchiveCredentials, ConnectionSettings, PrivateProfileStore,
    ProfileError, export_activation, import_activation, import_activation_profile,
)
from local_crawler.desktop.setup_host import SetupProxy

PASSWORD = "synthetic-archive-transfer-password"
SECRET = base64.urlsafe_b64encode(b"a" * 32).rstrip(b"=").decode()
OTHER = base64.urlsafe_b64encode(b"b" * 32).rstrip(b"=").decode()
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Current-user DPAPI requires Windows")


@pytest.fixture
def settings():
    return ConnectionSettings("https://coordinator.example.invalid", "s" * 40, "a" * 40,
                              "tunnel_" + "f" * 32, "t" * 40)


@pytest.fixture
def no_key_generation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Loading or importing must never generate an archive key")
    monkeypatch.setattr(archive_key, "generate_archive_key", forbidden)
    monkeypatch.setattr(profile.secrets, "token_urlsafe", forbidden)


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode()


def plaintext(raw):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    outer = json.loads(raw)
    key = profile._activation_key(PASSWORD.encode(), base64.b64decode(outer["salt"]))
    return AESGCM(key).decrypt(base64.b64decode(outer["nonce"]),
                              base64.b64decode(outer["ciphertext"]), profile._AAD_V2)


def activation_with_plaintext(settings, raw_plaintext):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    outer = json.loads(export_activation(settings, PASSWORD, archive_secret=SECRET))
    key = profile._activation_key(PASSWORD.encode(), base64.b64decode(outer["salt"]))
    outer["ciphertext"] = base64.b64encode(AESGCM(key).encrypt(
        base64.b64decode(outer["nonce"]), raw_plaintext, profile._AAD_V2)).decode()
    return encode(outer)


def snapshot(root):
    return {name: (root / (name + ".dpapi")).read_bytes() for name in ("profile", "device", "claim")}


def seeded_store(tmp_path, settings, *, role="seed_candidate"):
    root = tmp_path / "p"
    store = PrivateProfileStore(root)
    store.save_settings(settings)
    store.prepare_claim()
    if role is not None:
        store.save_archive_credentials(ArchiveCredentials(SECRET, role))
    return store, root


def test_archive_credentials_redact_validate_and_use_shared_id(settings, no_key_generation):
    credentials = ArchiveCredentials(SECRET, "seed_candidate")
    assert credentials.key_id == archive_key.archive_key_id(SECRET)
    for value in (credentials, ActivationProfile(settings, SECRET), profile.Profile(settings, credentials)):
        assert SECRET not in repr(value)
    for secret in (None, 1, "a" * 42, "a" * 44, SECRET + "=", "A" * 42 + "B"):
        with pytest.raises(ProfileError) as caught:
            ArchiveCredentials(secret, "replica")
        assert str(secret) not in str(caught.value)
    for role in (None, [], "seed", ""):
        with pytest.raises(ProfileError):
            ArchiveCredentials(SECRET, role)


def test_activation_v1_v2_exact_plaintext_roundtrip_no_generation(settings, no_key_generation):
    legacy = export_activation(settings, PASSWORD)
    assert json.loads(legacy)["version"] == 1
    assert import_activation(legacy, PASSWORD) == settings
    assert import_activation_profile(legacy, PASSWORD) == ActivationProfile(settings)
    raw = export_activation(settings, PASSWORD, archive_secret=SECRET)
    assert json.loads(raw)["version"] == 2
    assert import_activation_profile(raw, PASSWORD) == ActivationProfile(settings, SECRET)
    decoded = json.loads(plaintext(raw))
    assert decoded == {**settings._mapping(), "archive_key": SECRET}
    for word in ("role", "owner_id", "proof", "path", "data", "identity"):
        assert word not in decoded
    assert SECRET.encode() not in raw
    with pytest.raises(ProfileError):
        import_activation(raw, PASSWORD)  # Legacy caller must not discard the key.


@pytest.mark.parametrize("mutation", ["ciphertext", "downgrade", "upgrade", "duplicate"])
def test_activation_versions_and_tampering(settings, mutation, no_key_generation):
    raw = export_activation(settings, PASSWORD, archive_secret=SECRET)
    outer = json.loads(raw)
    if mutation == "ciphertext":
        payload = bytearray(base64.b64decode(outer["ciphertext"]))
        payload[-1] ^= 1
        outer["ciphertext"] = base64.b64encode(payload).decode()
    elif mutation == "downgrade":
        outer["version"] = 1
    elif mutation == "upgrade":
        outer = json.loads(export_activation(settings, PASSWORD))
        outer["version"] = 2
    else:
        raw = raw[:-1] + b',"version":2}'
    with pytest.raises(ProfileError) as caught:
        import_activation_profile(raw if mutation == "duplicate" else encode(outer), PASSWORD)
    assert str(caught.value) == profile._ACTIVATION_INVALID


@pytest.mark.parametrize("invalid", ["short", "a" * 44, SECRET + "=", None, 32])
def test_authenticated_v2_rejects_invalid_key(settings, invalid, no_key_generation):
    raw = activation_with_plaintext(settings, encode({**settings._mapping(), "archive_key": invalid}))
    with pytest.raises(ProfileError):
        import_activation_profile(raw, PASSWORD)
    if invalid is not None:
        with pytest.raises(ProfileError):
            export_activation(settings, PASSWORD, archive_secret=invalid)


def test_authenticated_v2_rejects_duplicate_secret_and_extra_fields(settings):
    value = encode({**settings._mapping(), "archive_key": SECRET})
    duplicate = value[:-1] + b',"archive_key":"' + SECRET.encode() + b'"}'
    for raw_plaintext in (duplicate, encode({**settings._mapping(), "archive_key": SECRET, "role": "replica"}),
                          encode(settings._mapping())):
        with pytest.raises(ProfileError):
            import_activation_profile(activation_with_plaintext(settings, raw_plaintext), PASSWORD)


@WINDOWS
def test_private_v1_read_single_v2_record_and_explicit_key_save(tmp_path, settings, no_key_generation):
    root = tmp_path / "p"
    store = PrivateProfileStore(root)
    assert store.load_archive_credentials() is None
    store.save_settings(settings)
    legacy = (root / "profile.dpapi").read_bytes()
    assert json.loads(profile._dpapi(legacy, "profile", decrypt=True)) == {
        "version": 1, "kind": "profile", "data": settings._mapping()}
    store.save_archive_credentials(ArchiveCredentials(SECRET, "seed_candidate"))
    assert store.load_settings() == settings
    assert store.load_archive_credentials() == ArchiveCredentials(SECRET, "seed_candidate")
    outer = json.loads(profile._dpapi((root / "profile.dpapi").read_bytes(), "profile", decrypt=True))
    assert outer == {"version": 2, "kind": "profile", "data": {
        "connection": settings._mapping(), "archive": {"secret": SECRET, "role": "seed_candidate"}}}
    assert not (root / "archive.dpapi").exists()
    assert [p.read_bytes() for p in root.glob("profile.preserved-*.dpapi")] == [legacy]
    prior = (root / "profile.dpapi").read_bytes()
    store.save_archive_credentials(ArchiveCredentials(SECRET, "seed_candidate"))
    assert (root / "profile.dpapi").read_bytes() == prior
    for value in (ArchiveCredentials(OTHER, "seed_candidate"), ArchiveCredentials(SECRET, "replica")):
        with pytest.raises(ProfileError):
            store.save_archive_credentials(value)
    assert (root / "profile.dpapi").read_bytes() == prior


@WINDOWS
@pytest.mark.parametrize("incoming_secret", [None, SECRET])
def test_repair_retains_key_role_device_claim_and_exact_backup(tmp_path, settings, monkeypatch, incoming_secret):
    store, root = seeded_store(tmp_path, settings)
    previous = snapshot(root)
    def forbidden(*args, **kwargs):
        pytest.fail("Repair generated a key or device")
    monkeypatch.setattr(archive_key, "generate_archive_key", forbidden)
    monkeypatch.setattr(profile.secrets, "token_urlsafe", forbidden)
    repaired = replace(settings, coordinator_api_key="n" * 40, tunnel_api_key="z" * 40)
    store.repair_profile(ActivationProfile(repaired, incoming_secret))
    assert store.load_settings() == repaired
    assert store.load_archive_credentials() == ArchiveCredentials(SECRET, "seed_candidate")
    assert snapshot(root)["device"] == previous["device"]
    assert snapshot(root)["claim"] == previous["claim"]
    assert previous["profile"] in [p.read_bytes() for p in root.glob("profile.preserved-*.dpapi")]
    store.repair_credentials(settings)
    assert store.load_archive_credentials().secret == SECRET


@WINDOWS
@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize("change", ["key", "origin", "tunnel"])
def test_conflicting_import_has_zero_writes(tmp_path, settings, monkeypatch, repair, change):
    store, root = seeded_store(tmp_path, settings)
    prior = snapshot(root)
    incoming = settings
    secret = OTHER if change == "key" else SECRET
    if change == "origin":
        incoming = replace(settings, coordinator_origin="https://other.example.invalid")
    elif change == "tunnel":
        incoming = replace(settings, tunnel_id="tunnel_" + "c" * 32)
    def forbidden(*args, **kwargs):
        pytest.fail("Rejected profile reached a write")
    monkeypatch.setattr(store, "_write", forbidden)
    monkeypatch.setattr(archive_key, "generate_archive_key", forbidden)
    with pytest.raises(ProfileError):
        store.import_profile(ActivationProfile(incoming, secret), repair=repair, overwrite=True)
    assert snapshot(root) == prior


@WINDOWS
@pytest.mark.parametrize("stage", ["protect", "flush", "replace"])
@pytest.mark.parametrize("role", [None, "seed_candidate"])
def test_failed_atomic_import_preserves_all_exact_ciphertext(tmp_path, settings, monkeypatch, stage, role):
    store, root = seeded_store(tmp_path, settings, role=role)
    prior = snapshot(root)
    def fail(*args, **kwargs):
        raise OSError("synthetic persistence failure")
    if stage == "protect":
        original = profile._dpapi
        def encrypt_failure(raw, purpose, *, decrypt=False):
            if not decrypt:
                fail()
            return original(raw, purpose, decrypt=True)
        monkeypatch.setattr(profile, "_dpapi", encrypt_failure)
    else:
        monkeypatch.setattr(profile.os, "fsync" if stage == "flush" else "replace", fail)
    with pytest.raises(ProfileError):
        store.import_profile(ActivationProfile(replace(settings, coordinator_api_key="n" * 40), SECRET), repair=True)
    assert snapshot(root) == prior
    assert not list(root.glob(".pending-*"))


@WINDOWS
def test_settings_overwrite_preserves_key_and_binding(tmp_path, settings):
    store, root = seeded_store(tmp_path, settings)
    before = snapshot(root)
    updated = replace(settings, coordinator_service_token="n" * 40)
    store.save_settings(updated, overwrite=True)
    assert store.load_settings() == updated
    assert store.load_archive_credentials() == ArchiveCredentials(SECRET, "seed_candidate")
    current = snapshot(root)
    assert before["device"] == current["device"] and before["claim"] == current["claim"]
    with pytest.raises(ProfileError):
        store.save_settings(replace(updated, coordinator_origin="https://other.example.invalid"), overwrite=True)
    assert snapshot(root) == current


@WINDOWS
def test_v2_import_binding_guard_and_pure_v1_overwrite_compatibility(tmp_path, settings):
    store, root = seeded_store(tmp_path, settings, role=None)
    before = snapshot(root)
    other = replace(settings, coordinator_origin="https://other.example.invalid")
    with pytest.raises(ProfileError):
        store.import_profile(ActivationProfile(other, SECRET), overwrite=True)
    assert snapshot(root) == before
    store.import_profile(ActivationProfile(other), overwrite=True)
    assert store.load_settings() == other and store.load_archive_credentials() is None


@WINDOWS
def test_corrupt_claim_prevents_repair_before_write(tmp_path, settings, monkeypatch):
    store, root = seeded_store(tmp_path, settings)
    (root / "claim.dpapi").write_bytes(b"corrupt-synthetic")
    before = snapshot(root)
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid recovery state reached a write")
    monkeypatch.setattr(store, "_write", forbidden)
    with pytest.raises(ProfileError):
        store.import_profile(ActivationProfile(settings, SECRET), repair=True)
    assert snapshot(root) == before


@WINDOWS
@pytest.mark.parametrize("repair", [False, True])
def test_import_new_key_always_replica_without_generation(tmp_path, settings, monkeypatch, repair):
    if repair:
        store, root = seeded_store(tmp_path, settings, role=None)
        prior = snapshot(root)
    else:
        root = tmp_path / "p"
        store = PrivateProfileStore(root)
    def forbidden(*args, **kwargs):
        pytest.fail("Import generated a key or device")
    monkeypatch.setattr(archive_key, "generate_archive_key", forbidden)
    monkeypatch.setattr(profile.secrets, "token_urlsafe", forbidden)
    writes = []
    original = store._write
    def record(*args, **kwargs):
        writes.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "_write", record)
    store.import_profile(ActivationProfile(settings, SECRET), repair=repair)
    assert writes == ["profile"]
    assert store.load_archive_credentials() == ArchiveCredentials(SECRET, "replica")
    if repair:
        assert snapshot(root)["device"] == prior["device"]
        assert snapshot(root)["claim"] == prior["claim"]
    else:
        assert not (root / "device.dpapi").exists() and not (root / "claim.dpapi").exists()


@WINDOWS
@pytest.mark.parametrize("kind", ["profile", "device", "claim"])
def test_private_version_guards_are_strict(tmp_path, settings, kind):
    store = PrivateProfileStore(tmp_path / "p")
    mapping = {"version": 2, "kind": kind, "data": settings._mapping()}
    path = tmp_path / "p" / (kind + ".dpapi")
    path.write_bytes(profile._dpapi(encode(mapping), kind))
    with pytest.raises(ProfileError):
        store._read(kind)
    if kind == "profile":
        mapping["data"] = {"connection": settings._mapping(), "archive": None}
        path.write_bytes(profile._dpapi(encode(mapping), kind))
        with pytest.raises(ProfileError):
            store.load_settings()
        mapping["version"] = 1
        mapping["data"]["archive"] = {"secret": SECRET, "role": "replica"}
        path.write_bytes(profile._dpapi(encode(mapping), kind))
        with pytest.raises(ProfileError):
            store.load_settings()


async def test_connection_provider_exports_current_archive_key(settings, no_key_generation):
    calls = []
    def provider():
        calls.append(1)
        return ArchiveCredentials(SECRET, "seed_candidate")
    action = connection.ConnectionActions(settings, archive_credentials_provider=provider)
    result = await action("connection_export", {"password": PASSWORD})
    assert calls == [1]
    assert import_activation_profile(result["activation"].encode(), PASSWORD) == ActivationProfile(settings, SECRET)


@WINDOWS
async def test_setup_v2_atomic_import_and_v1_repair_keep_key(tmp_path, settings):
    store, root = seeded_store(tmp_path, settings)
    before = snapshot(root)
    transfer = export_activation(replace(settings, coordinator_api_key="n" * 40), PASSWORD, archive_secret=SECRET)
    proxy = SetupProxy(store, repair=True)
    await proxy.call("connection_import", {"activation": transfer.decode(), "password": PASSWORD})
    assert store.load_archive_credentials() == ArchiveCredentials(SECRET, "seed_candidate")
    assert snapshot(root)["device"] == before["device"] and snapshot(root)["claim"] == before["claim"]
    await SetupProxy(store, repair=True).call("connection_import", {
        "activation": export_activation(settings, PASSWORD).decode(), "password": PASSWORD})
    assert store.load_archive_credentials().secret == SECRET
    replica = PrivateProfileStore(tmp_path / "r")
    await SetupProxy(replica).call("connection_import", {"activation": transfer.decode(), "password": PASSWORD})
    assert replica.load_archive_credentials() == ArchiveCredentials(SECRET, "replica")
