"""Public runtime policy data must survive freezing without copying key material."""
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import runpy

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import pytest

collect = runpy.run_path(str(Path(__file__).parents[1] / "packaging/windows/runtime_ssl.py"))[
    "collect_runtime_ssl_policy"]
REFERENCE = "ctx.load_verify_locations(cafile=os.path.join(os.path.dirname(__file__), 'policy.pem'))"


@pytest.fixture
def public_ca():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic packaging test CA")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1)).add_extension(
                x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


@pytest.mark.parametrize("trusted", [False, True])
def test_public_policy_is_collected_byte_for_byte(tmp_path, public_ca, trusted):
    source = tmp_path / "ssl.py"
    source.write_text(REFERENCE, encoding="utf-8")
    payload = public_ca.replace(b"CERTIFICATE", b"TRUSTED CERTIFICATE") if trusted else public_ca
    (tmp_path / "policy.pem").write_bytes(payload)
    result = collect(source)
    assert result["policies"] == [{"filename": "policy.pem", "source_path": str(tmp_path / "policy.pem"),
                                   "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}]
    assert (tmp_path / "policy.pem").read_bytes() == payload


def test_missing_required_policy_rejects_build(tmp_path):
    source = tmp_path / "ssl.py"
    source.write_text(REFERENCE, encoding="utf-8")
    with pytest.raises(ValueError, match="missing"):
        collect(source)


@pytest.mark.parametrize("payload", [b"-----BEGIN PRIVATE KEY-----\nAA==\n-----END PRIVATE KEY-----",
                                    b"not a public certificate"])
def test_private_or_unrecognized_policy_is_never_collected(tmp_path, payload):
    source = tmp_path / "ssl.py"
    source.write_text(REFERENCE, encoding="utf-8")
    (tmp_path / "policy.pem").write_bytes(payload)
    with pytest.raises(ValueError, match="public certificates only"):
        collect(source)


def test_standard_interpreter_collects_no_sibling_files(tmp_path):
    source = tmp_path / "ssl.py"
    source.write_text("ctx.load_verify_locations(cafile=cafile)\n# policy.pem", encoding="utf-8")
    (tmp_path / "policy.pem").write_bytes(b"Never inspect unreferenced files")
    assert collect(source)["policies"] == []


def test_sibling_reference_cannot_escape_interpreter_directory(tmp_path):
    source = tmp_path / "ssl.py"
    source.write_text(REFERENCE.replace("policy.pem", "../private.pem"), encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported"):
        collect(source)
