"""A server that omits its intermediate certificate is read; trust itself is never widened."""

import asyncio
import datetime
import ssl

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

from local_crawler import network, tls_chain, urls
from local_crawler.network import CrawlerNetworkError, SafeFetcher

HOST = "museum.example"
AIA = "http://ca.example/issuer.der"


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def _issue(subject, issuer=None, *, ca=False, host=None, aia=None, days=30):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    parent, parent_key = issuer or (None, key)
    builder = (x509.CertificateBuilder().subject_name(_name(subject))
               .issuer_name(parent.subject if parent else _name(subject)).public_key(key.public_key())
               .serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(days=60)).not_valid_after(now + datetime.timedelta(days=days))
               .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if host:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
    if aia:
        builder = builder.add_extension(x509.AuthorityInformationAccess([x509.AccessDescription(
            AuthorityInformationAccessOID.CA_ISSUERS, x509.UniformResourceIdentifier(aia))]), critical=False)
    return builder.sign(parent_key, hashes.SHA256()), key


@pytest.fixture
def pki():
    root = _issue("Test Root", ca=True)
    middle = _issue("Test Intermediate", root, ca=True)
    return root, middle


async def _read(monkeypatch, tmp_path, leaf, *, trusted, offered):
    """Fetch one page from a local TLS server that sends only its own certificate."""
    pem = tmp_path / "leaf.pem"
    pem.write_bytes(leaf[0].public_bytes(Encoding.PEM)
                    + leaf[1].private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(pem)
    requests = []

    async def answer(reader, writer):
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            body = b"User-agent: *\nAllow: /\n" if b"robots.txt" in requests[-1] else b"<p>open</p>"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    original = tls_chain.verified_context

    def context():
        made = original()
        made.load_verify_locations(cadata=trusted.public_bytes(Encoding.PEM).decode())
        return made

    downloads = []

    async def download(url, public_ip, user_agent):
        downloads.append(url)
        return offered.public_bytes(Encoding.DER)

    async def resolve(host, port):
        return ["127.0.0.1"]

    monkeypatch.setattr(tls_chain, "verified_context", context)
    monkeypatch.setattr(network, "verified_context", context)
    monkeypatch.setattr(tls_chain, "_download", download)
    monkeypatch.setattr(urls, "_is_public", lambda address: True)
    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=server_context)
    port = server.sockets[0].getsockname()[1]
    fetcher = SafeFetcher(interval=0, resolver=resolve, timeout=10)
    try:
        for _ in range(2):
            result = await fetcher.fetch(f"https://{HOST}:{port}/page")
        return result.content, downloads
    finally:
        assert not requests or downloads
        await fetcher.aclose()
        server.close()


async def test_a_missing_intermediate_is_completed_once(monkeypatch, tmp_path, pki):
    root, middle = pki
    leaf = _issue(HOST, middle, host=HOST, aia=AIA)
    content, downloads = await _read(monkeypatch, tmp_path, leaf, trusted=root[0], offered=middle[0])
    assert content == b"<p>open</p>" and downloads == [AIA]


async def test_an_unknown_root_offered_by_the_server_is_not_trusted(monkeypatch, tmp_path, pki):
    root, _ = pki
    other_root = _issue("Other Root", ca=True)
    leaf = _issue(HOST, other_root, host=HOST, aia=AIA)
    with pytest.raises(CrawlerNetworkError) as caught:
        await _read(monkeypatch, tmp_path, leaf, trusted=root[0], offered=other_root[0])
    assert caught.value.code == "tls_error"


async def test_an_intermediate_of_an_unknown_root_is_no_trust_anchor(monkeypatch, tmp_path, pki):
    root, _ = pki
    foreign = _issue("Foreign Intermediate", _issue("Foreign Root", ca=True), ca=True)
    leaf = _issue(HOST, foreign, host=HOST, aia=AIA)
    with pytest.raises(CrawlerNetworkError) as caught:
        await _read(monkeypatch, tmp_path, leaf, trusted=root[0], offered=foreign[0])
    assert caught.value.code == "tls_error"


@pytest.mark.parametrize("options", [{"host": "other.example"}, {"host": HOST, "days": -1}])
async def test_wrong_name_or_expired_certificate_stays_refused(monkeypatch, tmp_path, pki, options):
    root, middle = pki
    leaf = _issue(HOST, middle, aia=AIA, **options)
    with pytest.raises(CrawlerNetworkError) as caught:
        await _read(monkeypatch, tmp_path, leaf, trusted=root[0], offered=middle[0])
    assert caught.value.code == "tls_error"


def test_an_unrelated_or_non_ca_certificate_is_no_link(pki):
    root, middle = pki
    leaf = _issue(HOST, middle, host=HOST)[0]
    assert tls_chain._is_link(middle[0], leaf)
    assert not tls_chain._is_link(root[0], middle[0])
    assert not tls_chain._is_link(_issue("Test Intermediate", root, ca=True)[0], leaf)
    assert not tls_chain._is_link(_issue("Test Intermediate", root)[0], leaf)


def test_the_context_keeps_verification_and_modern_ciphers_first():
    context = tls_chain.verified_context()
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname
    assert not context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    names = [cipher["name"] for cipher in context.get_ciphers()]
    assert names.index("ECDHE-RSA-AES256-GCM-SHA384") < names.index("AES256-GCM-SHA384")
    assert not any(word in name for name in names for word in ("NULL", "RC4", "3DES", "ADH", "EXP"))
