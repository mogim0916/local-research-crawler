"""Synthetic-only provisioning checks; every managed path is isolated in tmp_path."""
from contextlib import contextmanager, nullcontext
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_crawler.desktop import connection, profile
from local_crawler.desktop.instance_lock import InstanceLock


_SPEC = importlib.util.spec_from_file_location(
    "windows_provision", Path(__file__).parents[1] / "scripts/provision_windows_connection.py")
helper = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(helper)
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Real current-user DPAPI requires Windows")


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    private, runtime = tmp_path / "private", tmp_path / "runtime"
    monkeypatch.setattr(connection, "managed_paths", lambda: (private, runtime))
    return private, runtime


@pytest.fixture
def values():
    return {"coordinator_origin": "https://coordinator.example.invalid",
            "coordinator_service_token": "s" * 40, "coordinator_api_key": "a" * 40,
            "tunnel_id": "tunnel_ab12_" + "b" * 32, "tunnel_api_key": "t" * 40}


@pytest.fixture
def encrypted_store(monkeypatch):
    # Portable authenticated test encryption is not a product DPAPI substitute.
    # Separate Windows tests below exercise the real DPAPI with the same API.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    cipher = AESGCM(AESGCM.generate_key(256))

    def protect(raw, purpose, *, decrypt=False):
        if decrypt:
            return cipher.decrypt(raw[:12], raw[12:], purpose.encode())
        nonce = os.urandom(12)
        return nonce + cipher.encrypt(nonce, raw, purpose.encode())

    monkeypatch.setattr(profile, "_dpapi", protect)


@contextmanager
def locked_store(paths):
    private, runtime = paths
    lock = InstanceLock(runtime)
    assert lock.acquire()
    try:
        yield profile.PrivateProfileStore(private)
    finally:
        lock.release()


def assert_receipt(receipt, values):
    assert receipt == {
        "coordinator_origin": values["coordinator_origin"],
        "api_key_sha256": hashlib.sha256(values["coordinator_api_key"].encode()).hexdigest(),
        "credentials_reported": False, "ownership_granted": False,
        "rawkey_not_reported": True,
    }
    for name in ("coordinator_service_token", "coordinator_api_key", "tunnel_id", "tunnel_api_key"):
        assert values[name] not in json.dumps(receipt)


def test_explicit_five_fields_save_and_digest_only_report(values, isolated_paths, encrypted_store):
    receipt = helper.provision(values)
    assert_receipt(receipt, values)
    private, _ = isolated_paths
    before = {p.name: p.read_bytes() for p in private.iterdir()}
    assert helper.report_key_digest() == receipt
    assert {p.name: p.read_bytes() for p in private.iterdir()} == before
    with locked_store(isolated_paths) as store:
        assert store.load_settings()._mapping() == values
        assert store.load_claim() is None
    assert set(before) == {"profile.dpapi"}
    for secret in (values["coordinator_api_key"], values["coordinator_service_token"]):
        assert secret.encode() not in before["profile.dpapi"]


def test_generated_key_is_saved_only_encrypted(values, isolated_paths, encrypted_store, monkeypatch):
    generated = "synthetic_generated_" + "g" * 32
    seen = []
    monkeypatch.setattr(helper.secrets, "token_urlsafe", lambda size: seen.append(size) or generated)
    supplied = {k: v for k, v in values.items() if k != "coordinator_api_key"}
    receipt = helper.provision(supplied, generate_app_key=True)
    assert supplied == {k: v for k, v in values.items() if k != "coordinator_api_key"}
    assert seen == [32]
    assert_receipt(receipt, {**values, "coordinator_api_key": generated})
    with locked_store(isolated_paths) as store:
        assert store.load_settings().coordinator_api_key == generated
    assert generated not in repr(receipt)
    for path in isolated_paths[0].iterdir():
        assert generated.encode() not in path.read_bytes()


def test_provision_and_report_hold_fixed_mutex_for_all_store_access(
        values, isolated_paths, encrypted_store, monkeypatch):
    for name in ("__init__", "load_claim", "save_settings", "load_settings"):
        original = getattr(profile.PrivateProfileStore, name)

        def checked(self, *args, _original=original, **kwargs):
            competing = InstanceLock(isolated_paths[1])
            assert not competing.acquire()
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(profile.PrivateProfileStore, name, checked)
    helper.provision(values)
    helper.report_key_digest()


def test_busy_never_touches_profile(values, isolated_paths, encrypted_store):
    helper.provision(values)
    private, runtime = isolated_paths
    before = (private / "profile.dpapi").read_bytes()
    busy = InstanceLock(runtime)
    assert busy.acquire()
    try:
        for operation in (lambda: helper.provision({**values, "coordinator_api_key": "n" * 40},
                                                  overwrite=True), helper.report_key_digest):
            with pytest.raises(ValueError):
                operation()
    finally:
        busy.release()
    assert (private / "profile.dpapi").read_bytes() == before
    assert not list(private.glob("profile.preserved-*"))


def test_claim_prevents_endpoint_change_and_preserves_every_record(
        values, isolated_paths, encrypted_store):
    helper.provision(values)
    with locked_store(isolated_paths) as store:
        store.prepare_claim()
    private, _ = isolated_paths
    before = {p.name: p.read_bytes() for p in private.iterdir()}
    with pytest.raises(ValueError):
        helper.provision({**values, "coordinator_origin": "https://different.invalid"}, overwrite=True)
    assert {p.name: p.read_bytes() for p in private.iterdir()} == before
    assert_receipt(helper.report_key_digest(), values)
    assert {p.name: p.read_bytes() for p in private.iterdir()} == before


@pytest.mark.parametrize("phase,generation", [("claiming", None), ("owned", 3), ("releasing", 3)])
def test_authentication_can_be_repaired_without_abandoning_claim(
        values, isolated_paths, encrypted_store, phase, generation):
    from dataclasses import replace
    helper.provision(values)
    with locked_store(isolated_paths) as store:
        claim = replace(store.prepare_claim(), phase=phase, generation=generation)
        store.save_claim(claim)
    private, _ = isolated_paths
    original = {p.name: p.read_bytes() for p in private.iterdir()}
    corrected = {**values, "coordinator_service_token": "r" * 40,
                 "coordinator_api_key": "n" * 40, "tunnel_api_key": "m" * 40}
    with pytest.raises(ValueError):
        helper.provision(corrected)
    assert {p.name: p.read_bytes() for p in private.iterdir()} == original
    assert_receipt(helper.provision(corrected, overwrite=True), corrected)
    assert (private / "device.dpapi").read_bytes() == original["device.dpapi"]
    assert (private / "claim.dpapi").read_bytes() == original["claim.dpapi"]
    backups = list(private.glob("profile.preserved-*.dpapi"))
    assert len(backups) == 1 and backups[0].read_bytes() == original["profile.dpapi"]
    with locked_store(isolated_paths) as store:
        assert store.load_claim() == claim
        assert store.load_settings()._mapping() == corrected


def test_pending_claim_cannot_be_moved_to_a_different_tunnel(values, isolated_paths, encrypted_store):
    helper.provision(values)
    with locked_store(isolated_paths) as store:
        store.prepare_claim()
    private, _ = isolated_paths
    original = {p.name: p.read_bytes() for p in private.iterdir()}
    with pytest.raises(ValueError):
        helper.provision({**values, "tunnel_id": "tunnel_" + "e" * 32}, overwrite=True)
    assert {p.name: p.read_bytes() for p in private.iterdir()} == original


async def test_failed_auth_claim_can_resume_after_explicit_credential_repair(
        values, isolated_paths, encrypted_store):
    import httpx
    from local_crawler.desktop.managed import ManagedExecution
    from local_crawler.desktop.ownership import OwnershipAuthenticationRejected, SharedOwnership

    helper.provision(values)
    with locked_store(isolated_paths) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(401, json={"error": "unauthorized"}))) as client:
            manager = ManagedExecution(store, store.load_settings(), "Synthetic PC",
                ownership_factory=lambda *args: SharedOwnership(*args, client=client))
            with pytest.raises(OwnershipAuthenticationRejected):
                await manager.acquire()
            retained = store.load_claim()
            assert retained.generation is None
            assert not await manager.finish(quiesced=True)
    corrected = {**values, "coordinator_service_token": "r" * 40}
    helper.provision(corrected, overwrite=True)
    with locked_store(isolated_paths) as store:
        assert store.load_claim() == retained
        calls = []

        def accepted(request):
            assert request.headers["OAI-Sites-Authorization"] == "Bearer " + corrected["coordinator_service_token"]
            body = json.loads(request.content)
            assert body["owner_id"] == retained.owner_id and body["proof"] == retained.proof
            action = request.url.path.rsplit("/", 1)[1]
            calls.append(action)
            return httpx.Response(200, json={"status": "released" if action == "release" else "owned",
                                            "generation": 2, "automatic_takeover": False})

        async with httpx.AsyncClient(transport=httpx.MockTransport(accepted)) as client:
            manager = ManagedExecution(store, store.load_settings(), "Synthetic PC",
                ownership_factory=lambda *args: SharedOwnership(*args, client=client))
            await manager.acquire()
            assert store.load_claim().generation == 2
            assert await manager.finish(quiesced=True)
        assert calls == ["claim", "release"] and store.load_claim() is None


def test_overwrite_is_explicit_and_preserves_original_ciphertext(
        values, isolated_paths, encrypted_store):
    helper.provision(values)
    private, _ = isolated_paths
    original = (private / "profile.dpapi").read_bytes()
    replacement = {**values, "coordinator_api_key": "n" * 40}
    with pytest.raises(ValueError):
        helper.provision(replacement)
    assert (private / "profile.dpapi").read_bytes() == original
    assert_receipt(helper.provision(replacement, overwrite=True), replacement)
    backups = list(private.glob("profile.preserved-*.dpapi"))
    assert len(backups) == 1 and backups[0].read_bytes() == original


def test_missing_digest_profile_fails_without_creating_private_root(isolated_paths):
    with pytest.raises(ValueError):
        helper.report_key_digest()
    assert not isolated_paths[0].exists()


@pytest.mark.parametrize("change, options", [
    ({"unexpected": "sensitive-value"}, {}), ({"coordinator_api_key": None}, {}),
    ({}, {"generate_app_key": True}), ({}, {"tunnel_config": Path("not-read.env")}),
    ({}, {"generate_app_key": "yes"}), ({}, {"overwrite": 1}),
    ({}, {"tunnel_config": "not-read.env"}),
])
def test_conflicts_invalid_options_and_extra_fields_fail_before_paths(
        values, change, options, monkeypatch):
    monkeypatch.setattr(connection, "managed_paths", lambda: pytest.fail("Invalid input reached profile"))
    with pytest.raises(ValueError) as error:
        helper.provision({**values, **change}, **options)
    assert "sensitive-value" not in str(error.value)
    assert "not-read.env" not in str(error.value)


def test_default_requires_all_five_fields_without_fallback(values, monkeypatch):
    for key in values:
        monkeypatch.setenv(key, values[key])
        with pytest.raises(ValueError):
            helper.provision({k: v for k, v in values.items() if k != key})


def test_tunnel_json_fields_conflict_even_when_only_one_is_supplied(values, monkeypatch):
    monkeypatch.setattr(helper, "_tunnel_values", lambda path: pytest.fail("Conflict read a file"))
    for retained in ("tunnel_id", "tunnel_api_key"):
        supplied = {k: v for k, v in values.items()
                    if not k.startswith("tunnel_") or k == retained}
        with pytest.raises(ValueError):
            helper.provision(supplied, tunnel_config=Path("never-read.env"))


def tunnel_document(values):
    return ("# explicit synthetic literals only\r\n"
            f"CONTROL_PLANE_TUNNEL_ID='{values['tunnel_id']}'\r\n"
            f'CONTROL_PLANE_API_KEY="{values["tunnel_api_key"]}"\r\n'
            "MCP_SERVER_URL=http://127.0.0.1:9876/mcp/\r\n")


@pytest.mark.parametrize("url, valid", [("http://[::1]:9876/mcp/", True),
                                       ("https://example.invalid/mcp/", False),
                                       ("http://127.0.0.1:9876/private/", False)])
def test_optional_upstream_remains_a_literal_loopback_endpoint(values, tmp_path, url, valid):
    config = tmp_path / "synthetic tunnel.env"
    config.write_text(tunnel_document(values).replace("http://127.0.0.1:9876/mcp/", url), encoding="ascii", newline="")
    if valid:
        assert helper._tunnel_values(config)["tunnel_id"] == values["tunnel_id"]
    else:
        with pytest.raises(ValueError):
            helper._tunnel_values(config)


def test_explicit_literal_tunnel_file_and_key_generation(
        values, tmp_path, isolated_paths, encrypted_store):
    config = tmp_path / "synthetic tunnel.env"
    config.write_text(tunnel_document(values), encoding="ascii", newline="")
    supplied = {k: v for k, v in values.items() if k.startswith("coordinator_")
                and k != "coordinator_api_key"}
    receipt = helper.provision(supplied, generate_app_key=True, tunnel_config=config)
    with locked_store(isolated_paths) as store:
        saved = store.load_settings()._mapping()
    assert saved["tunnel_id"] == values["tunnel_id"]
    assert saved["tunnel_api_key"] == values["tunnel_api_key"]
    assert len(saved["coordinator_api_key"]) == 43
    assert_receipt(receipt, saved)


@pytest.mark.parametrize("extra", [
    "UNKNOWN=sensitive-value", "export CONTROL_PLANE_API_KEY=secret",
    "CONTROL_PLANE_API_KEY=duplicate-sensitive", "MCP_SERVER_URL=$(whoami)",
    "MCP_SERVER_URL=`whoami`", "MCP_SERVER_URL=%SECRET%", "MCP_SERVER_URL=${SECRET}",
    "MCP_SERVER_URL=literal;command", "MCP_SERVER_URL=literal&command",
    "MCP_SERVER_URL=literal|command", "MCP_SERVER_URL='unterminated",
    'MCP_SERVER_URL="literal\\escape"', "MCP_SERVER_URL=http://host/ # comment",
    "MCP_SERVER_URL=file:///secret", "MCP_SERVER_URL=http://host:99999/",
    "MCP_SERVER_URL=http://user:password@host/", "MCP_SERVER_URL=http://host/\x00",
])
def test_tunnel_parser_rejects_unknown_duplicate_shell_and_invalid_literals(
        values, extra, tmp_path, monkeypatch):
    config = tmp_path / "synthetic.env"
    # Leave the optional URL out so each supplied error is tested on its own.
    base = "\n".join(tunnel_document(values).splitlines()[:3])
    config.write_bytes((base + "\n" + extra + "\n").encode())
    monkeypatch.setattr(connection, "managed_paths", lambda: pytest.fail("Invalid file reached profile"))
    with pytest.raises(ValueError) as error:
        helper.provision({k: v for k, v in values.items() if not k.startswith("tunnel_")},
                         tunnel_config=config)
    assert "sensitive" not in str(error.value)
    assert str(config) not in str(error.value)


@pytest.mark.parametrize("raw", [b"", b"#" * 65537, b"CONTROL_PLANE_TUNNEL_ID=alone\n",
                                  b"\xff\n", b"CONTROL_PLANE_API_KEY=\"\"\n"],
                         ids=["empty", "oversized", "missing-key", "non-ascii", "empty-literal"])
def test_tunnel_file_is_bounded_and_requires_both_values(values, raw, tmp_path):
    config = tmp_path / "synthetic.env"
    config.write_bytes(raw)
    with pytest.raises(ValueError):
        helper.provision({k: v for k, v in values.items() if not k.startswith("tunnel_")},
                         tunnel_config=config)


def test_tunnel_config_never_falls_back_to_environment(values, tmp_path, monkeypatch):
    config = tmp_path / "synthetic.env"
    config.write_text(f"CONTROL_PLANE_TUNNEL_ID={values['tunnel_id']}\n", encoding="ascii")
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", values["tunnel_api_key"])
    with pytest.raises(ValueError):
        helper.provision({k: v for k, v in values.items() if not k.startswith("tunnel_")},
                         tunnel_config=config)


@pytest.mark.parametrize("args", [
    ["--secret=sensitive-value"], ["--tunnel-config"], ["sensitive-value"],
    ["--tunnel-config", "sensitive-value", "--report-key-digest"],
    ["--report-key-digest", "--overwrite"], ["--generate-app-key=sensitive-value"],
    ["--report-key-digest", "--generate-app-key"], ["--generate-app"],
])
def test_cli_argument_errors_never_echo_values_or_access_paths(args, capsys, monkeypatch):
    monkeypatch.setattr(connection, "managed_paths", lambda: pytest.fail("Invalid argv reached profile"))
    with pytest.raises(SystemExit) as error:
        helper.main(args)
    assert error.value.code == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == helper._INVALID + "\n"
    assert "sensitive-value" not in out.err


@pytest.mark.parametrize("raw", [
    b'{"secret":"sensitive-value","secret":"duplicate"}', b"[]", b"x" * 65537,
    b'{"unknown":"sensitive-value"}', b"\xff", b"[" * 1100 + b"]" * 1100,
], ids=["duplicate", "array", "oversized", "unknown", "non-utf8", "recursive"])
def test_cli_json_errors_are_bounded_redacted_and_do_not_access_profile(raw, capsys, monkeypatch):
    monkeypatch.setattr(helper, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(helper, "_hidden_stdin", nullcontext)
    monkeypatch.setattr(helper.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
    monkeypatch.setattr(connection, "managed_paths", lambda: pytest.fail("Invalid JSON reached profile"))
    assert helper.main([]) == 1
    captured = capsys.readouterr()
    assert captured.err == helper._INVALID + "\n"
    assert "sensitive-value" not in captured.out + captured.err


def test_cli_report_does_not_read_stdin(values, encrypted_store, capsys, monkeypatch):
    expected = helper.provision(values)
    monkeypatch.setattr(helper, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(helper.sys, "stdin", None)
    monkeypatch.setattr(helper, "_hidden_stdin", lambda: pytest.fail("Report requested stdin"))
    assert helper.main(["--report-key-digest"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == expected
    assert captured.err == ""


@pytest.mark.parametrize("failure", [False, True])
def test_hidden_stdin_disables_echo_and_restores_mode_even_after_failure(monkeypatch, failure):
    calls = []

    class Call:
        def __init__(self, function):
            self.function = function

        def __call__(self, *args):
            return self.function(*args)

    def get_mode(handle, out):
        out._obj.value = 7
        return True

    kernel = SimpleNamespace(GetStdHandle=Call(lambda value: 123), GetConsoleMode=Call(get_mode),
                             SetConsoleMode=Call(lambda handle, mode: calls.append(mode) or True))
    monkeypatch.setattr(helper.ctypes, "WinDLL", lambda *args, **kwargs: kernel, raising=False)
    try:
        with helper._hidden_stdin():
            assert calls == [3]
            if failure:
                raise RuntimeError("synthetic")
    except RuntimeError:
        assert failure
    assert calls == [3, 7]


def test_echo_disable_failure_never_reads_stdin(monkeypatch):
    class Call:
        def __init__(self, function):
            self.function = function

        def __call__(self, *args):
            return self.function(*args)

    def get_mode(handle, out):
        out._obj.value = 7
        return True

    kernel = SimpleNamespace(GetStdHandle=Call(lambda value: 123), GetConsoleMode=Call(get_mode),
                             SetConsoleMode=Call(lambda *args: False))
    monkeypatch.setattr(helper.ctypes, "WinDLL", lambda *args, **kwargs: kernel, raising=False)
    with pytest.raises(ValueError):
        with helper._hidden_stdin():
            pytest.fail("Echo disable failure allowed credential input")


@WINDOWS
def test_real_windows_dpapi_generated_key_roundtrip(values, isolated_paths):
    receipt = helper.provision({k: v for k, v in values.items() if k != "coordinator_api_key"},
                               generate_app_key=True)
    with locked_store(isolated_paths) as store:
        saved = store.load_settings()._mapping()
    assert len(saved["coordinator_api_key"]) == 43
    assert_receipt(receipt, saved)
    assert helper.report_key_digest() == receipt
    for path in isolated_paths[0].iterdir():
        assert saved["coordinator_api_key"].encode() not in path.read_bytes()


@WINDOWS
def test_real_cli_generated_key_never_appears_in_output(
        values, isolated_paths, capsys, monkeypatch):
    supplied = {k: v for k, v in values.items() if k != "coordinator_api_key"}
    monkeypatch.setattr(helper.sys, "stdin", SimpleNamespace(
        buffer=io.BytesIO(json.dumps(supplied).encode())))
    assert helper.main(["--generate-app-key"]) == 0
    captured = capsys.readouterr()
    with locked_store(isolated_paths) as store:
        saved = store.load_settings()._mapping()
    assert saved["coordinator_api_key"] not in captured.out + captured.err
    assert captured.err == ""
    assert_receipt(json.loads(captured.out.splitlines()[-1]), saved)
