"""Verified TLS for servers that forget their intermediate certificate or offer only older ciphers.

Trust does not change: every chain must still end at a root from the bundled list, with a matching
name and valid dates. A missing intermediate is read from the address named in the certificate
itself, which is what browsers do, and is only ever used as a link, never as a trust anchor.
"""

import asyncio
import ssl
from collections.abc import Awaitable, Callable

import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
from cryptography.x509.oid import AuthorityInformationAccessOID

_MAX_CERTIFICATE_BYTES = 64 * 1024
_MAX_LINKS = 3
_STEP_SECONDS = 6.0
_MISSING_ISSUER = {20, 21}  # OpenSSL: no local issuer; unable to verify the first certificate
# Suites browsers still accept, after the modern ones. Many public offices run servers without ECDHE.
_CIPHERS = (
    "@SECLEVEL=2:ECDH+AESGCM:ECDH+CHACHA20:ECDH+AES:DHE+AES:AES128-GCM-SHA256:AES256-GCM-SHA384:"
    "AES128-SHA256:AES256-SHA256:ECDHE-RSA-AES128-SHA:ECDHE-RSA-AES256-SHA:AES128-SHA:AES256-SHA:"
    "!aNULL:!eNULL:!aDSS:!AESCCM"
)


def verified_context() -> ssl.SSLContext:
    context = httpx.create_ssl_context(trust_env=False)
    context.set_ciphers(_CIPHERS)
    # Newer Python versions let any loaded certificate end a chain. Only roots may.
    context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    return context


def missing_issuer(exc: BaseException | None) -> bool:
    """Whether verification failed only because a link of the chain was not sent."""
    for _ in range(8):
        if exc is None:
            return False
        if isinstance(exc, ssl.SSLCertVerificationError):
            return exc.verify_code in _MISSING_ISSUER
        exc = exc.__cause__ or exc.__context__
    return False


async def _presented_certificate(host: str, address: str, port: int) -> x509.Certificate:
    """Read the public certificate only. Nothing is sent over this unverified connection."""
    context = verified_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    _, writer = await asyncio.open_connection(address, port, ssl=context, server_hostname=host)
    try:
        return x509.load_der_x509_certificate(writer.get_extra_info("ssl_object").getpeercert(True))
    finally:
        writer.transport.abort()


def _issuer_addresses(certificate: x509.Certificate) -> list[str]:
    try:
        access = certificate.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
    except (x509.ExtensionNotFound, ValueError):
        return []
    return [item.access_location.value for item in access
            if item.access_method == AuthorityInformationAccessOID.CA_ISSUERS
            and isinstance(item.access_location, x509.UniformResourceIdentifier)
            and item.access_location.value.lower().startswith("http://")][:2]


def _parse(content: bytes) -> list[x509.Certificate]:
    for loader in (lambda raw: [x509.load_der_x509_certificate(raw)], pkcs7.load_der_pkcs7_certificates,
                   lambda raw: [x509.load_pem_x509_certificate(raw)]):
        try:
            return loader(content)[:8]
        except (ValueError, TypeError):
            continue
    return []


def _is_link(candidate: x509.Certificate, child: x509.Certificate) -> bool:
    if candidate.subject == candidate.issuer:
        return False  # A root the bundled list does not contain stays untrusted.
    try:
        if not candidate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            return False
        child.verify_directly_issued_by(candidate)
    except (x509.ExtensionNotFound, InvalidSignature, ValueError, TypeError):
        return False
    return True


async def _download(url: str, public_ip: Callable[[str], Awaitable[str]], user_agent: str) -> bytes:
    target = httpx.URL(url)
    address = await public_ip(url)
    request = httpx.Request("GET", target.copy_with(host=address), headers={
        "Host": target.netloc.decode("ascii"), "User-Agent": user_agent, "Accept-Encoding": "identity",
    }, extensions={"timeout": {name: _STEP_SECONDS for name in ("connect", "read", "write", "pool")}})
    async with httpx.AsyncHTTPTransport(trust_env=False, retries=0) as transport:
        response = await transport.handle_async_request(request)
        try:
            if response.status_code != 200:
                return b""
            content = bytearray()
            async for chunk in response.aiter_raw():
                content.extend(chunk)
                if len(content) > _MAX_CERTIFICATE_BYTES:
                    return b""
            return bytes(content)
        finally:
            await response.aclose()


async def complete_chain(host: str, address: str, port: int, public_ip: Callable[[str], Awaitable[str]],
                         user_agent: str) -> ssl.SSLContext | None:
    """A context that also knows the links this server left out, or None if they cannot be found."""
    try:
        async with asyncio.timeout(_STEP_SECONDS):
            child = await _presented_certificate(host, address, port)
        context, found = verified_context(), False
        for _ in range(_MAX_LINKS):
            link = None
            for url in _issuer_addresses(child):
                async with asyncio.timeout(_STEP_SECONDS):
                    content = await _download(url, public_ip, user_agent)
                link = next((item for item in _parse(content) if _is_link(item, child)), None)
                if link is not None:
                    break
            if link is None:
                break
            context.load_verify_locations(cadata=link.public_bytes(Encoding.PEM).decode("ascii"))
            child, found = link, True
        return context if found else None
    except (OSError, ValueError, TimeoutError, httpx.HTTPError, x509.UnsupportedGeneralNameType):
        return None
