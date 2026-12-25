"""Failures are told apart by type and code. No message may be searched to find out what happened."""

import ast
import importlib
from pathlib import Path
import pkgutil

import httpx
import pytest

import local_crawler
from local_crawler import devdocs, page_reader, service
from local_crawler.archive import NewerCapturePreserved
from local_crawler.browser import BrowserDisconnected, BrowserRenderError, BrowserUnavailable
from local_crawler.crawl_contract import ReadProblem
from local_crawler.document_base import DocumentParseError, EmptyPDFTextError
from local_crawler.errors import (ERROR_CODES, PROVIDER_ERROR_CODES, CrawlerError, CrawlerNetworkError,
                                  PartialResponseError, error_code)
from local_crawler.fulltext_sources import OfficialSourceError
from local_crawler.html_dom import ExtractionError
from local_crawler.rendered_page import is_final_error

PACKAGE = Path(local_crawler.__file__).parent
# Their first argument is a provider's own code, not a message.
PROVIDER_CLASSES = {"OfficialSourceError", "_OfficialFetchError"}
READS_ERRORS = """service devdocs documents document_base epub hwpx xml_package markdown_source jats heritage_api docc
pmc_fulltext fulltext_sources universal_research batch_scrape browser archive visual_source html_visibility html_dom
crawl_contract page_reader document_types render_contract render_decision render_egress render_flatten acquire page_scrape
rendered_page ole_file office97 doc97 ppt97 hwp5 _hwp5_records docx_reader odf_text rtf slides sheets pdf_layout _pdf_objects
ocr ocr_models pdf_pages""".split()
# The only places that may read a message: a library (or, for the pacing wait, network.py) says it nowhere else.
READS_WORDING = {("browser", "_is_download_start"), ("browser", "_page_is_gone"), ("page_reader", "_pacing_wait"),
                 ("archive", "_korean_infix_rows")}


def _error_classes() -> dict[str, type]:
    for info in pkgutil.iter_modules([str(PACKAGE)]):
        if not info.name.startswith("__"):
            try:
                importlib.import_module(f"local_crawler.{info.name}")
            except ModuleNotFoundError as exc:      # only a part of the package may do without the optional ones
                assert exc.name in {"cv2", "numpy", "onnxruntime", "PIL"}, exc
    found, pending = {}, [CrawlerError]
    while pending:
        cls = pending.pop()
        if cls.__module__.startswith("local_crawler"):
            found[cls.__name__] = cls
        pending += cls.__subclasses__()
    return found


def test_every_read_failure_is_raised_with_a_code():
    classes = _error_classes()
    # A class that means one thing names its code itself.
    fixed = {name for name, cls in classes.items() if name != "CrawlerError" and "code" in vars(cls)}
    missing = []
    for path in (PACKAGE / f"{name}.py" for name in READS_ERRORS):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in classes):
                continue
            name = node.func.id
            if name in fixed or name in PROVIDER_CLASSES:
                continue
            given = [keyword.value for keyword in node.keywords if keyword.arg == "code"]
            if not given or any(isinstance(value, ast.Constant) and value.value not in ERROR_CODES
                                for value in given):
                missing.append(f"{path.name}:{node.lineno} {name}")
    assert not missing


def _message_reads(tree):
    """(function, line) wherever the text of an exception is compared, searched or taken apart."""
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        errors = {node.name for node in ast.walk(function) if isinstance(node, ast.ExceptHandler) and node.name}
        errors |= {arg.arg for arg in function.args.args if arg.arg in {"exc", "error", "cause"}}
        texts: set[str] = set()

        def is_text(node):
            if isinstance(node, ast.Name):
                return node.id in texts
            if isinstance(node, ast.Call):
                if (isinstance(node.func, ast.Name) and node.func.id in {"str", "repr"} and node.args
                        and isinstance(node.args[0], ast.Name) and node.args[0].id in errors):
                    return True
                return isinstance(node.func, ast.Attribute) and is_text(node.func.value)
            return isinstance(node, ast.Subscript) and is_text(node.value)

        for node in ast.walk(function):
            if isinstance(node, ast.Assign) and is_text(node.value):
                texts |= {target.id for target in node.targets if isinstance(target, ast.Name)}
        for node in ast.walk(function):
            if isinstance(node, ast.Compare):
                read = any(map(is_text, [node.left, *node.comparators]))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                module = node.func.value
                read = (is_text(module) and node.func.attr in {"startswith", "endswith", "find", "partition",
                                                              "split", "count", "index", "lower", "casefold"}
                        or isinstance(module, ast.Name) and module.id == "re" and any(map(is_text, node.args)))
            else:
                continue
            if read:
                yield function.name, node.lineno


def test_no_module_decides_by_message_text():
    found = [f"{name}.py:{line} {function}" for name in READS_ERRORS
             for function, line in _message_reads(ast.parse((PACKAGE / f"{name}.py").read_text(encoding="utf-8")))
             if (name, function) not in READS_WORDING]
    assert not found


def test_the_message_check_sees_the_old_habits():
    source = '''
def a(exc):
    return "limit" in str(exc)
def b():
    try:
        pass
    except ValueError as problem:
        text = str(problem).lower()
        return re.search("x", text)
'''
    assert {function for function, _ in _message_reads(ast.parse(source))} == {"a", "b"}


@pytest.mark.parametrize(("exc", "code"), [
    (TimeoutError(), "timeout"),
    (httpx.ReadTimeout("robots"), "timeout"),
    (httpx.DecodingError("size limit"), "decode_error"),
    (httpx.ConnectError("HTTP 403"), "network_error"),
    (UnicodeDecodeError("utf8", b"x", 0, 1, "download limit"), "decode_error"),
    (ValueError("robots.txt disallows: encrypted, size limit, 한도"), "unsupported"),
    (UnicodeError("timeout"), "unsupported"),
    (OSError("encrypted"), "network_error"),
    (CrawlerNetworkError("size limit, robots"), "network_error"),
    (CrawlerNetworkError("timed out", status_code=503), "http_error"),
    (CrawlerNetworkError("x", code="not_a_public_code"), "network_error"),
    (CrawlerNetworkError("HTTP error", code="dns_error"), "dns_error"),
    (PartialResponseError("x"), "partial_response"),
    (NewerCapturePreserved(), "newer_capture_preserved"),
    (devdocs.CachedHTMLScopeUnavailable("x"), "cached_html_source_scope_unavailable"),
    (EmptyPDFTextError(3), "pdf_no_extracted_text"),
    (ReadProblem("x", code="not_public"), "non_public_destination"),
    (ReadProblem("x", code="internal"), "unsupported"),
    (OfficialSourceError("rate_limited", 429), "access_denied"),
    (service._OfficialFetchError("cooling_down"), "unsupported"),
])
def test_error_code_is_the_typed_code_or_follows_from_the_type(exc, code):
    assert error_code(exc) == code and code in ERROR_CODES


def test_provider_codes_translate_into_the_shared_vocabulary():
    assert set(PROVIDER_ERROR_CODES.values()) <= ERROR_CODES


@pytest.mark.parametrize("message", ["", "encrypted limit 한도 robots 봇 확인 login challenge"])
@pytest.mark.parametrize(("make", "code", "reason", "retryable"), [
    (ExtractionError, "challenge", "challenge", False),
    (ExtractionError, "login_required", "login", False),
    (ExtractionError, "rejection_page", "empty", False),
    (ExtractionError, "parser_limit", "unsupported", False),
    (DocumentParseError, "too_large", "too_large", False),
    (DocumentParseError, "encrypted_document", "unsupported", False),
    (CrawlerError, "empty", "empty", False),
    (CrawlerError, "redirect_out_of_scope", "out_of_scope", False),
    (BrowserRenderError, "timeout", "timeout", True),
    (BrowserRenderError, "too_large", "too_large", False),
    (BrowserRenderError, "robots_disallowed", "robots_denied", False),
    (BrowserRenderError, "non_public_destination", "not_public", False),
    (BrowserRenderError, "navigation_refused", "network", False),
    (BrowserRenderError, "browser_error", "network", True),
])
def test_page_reason_follows_the_code_whatever_the_message_says(make, code, reason, retryable, message):
    problem = page_reader._classify(make(message, code=code), [])
    assert (problem.code, problem.retryable) == (reason, retryable)
    assert not message or message not in str(problem)


def test_page_reason_of_statuses_browsers_and_causes():
    for status, reason in ((401, "login"), (503, "http_error")):
        problem = page_reader._classify(BrowserRenderError("x", code="http_error", status_code=status), [])
        assert (problem.code, problem.status_code) == (reason, status)
    assert page_reader._classify(BrowserDisconnected("x"), []).code == "internal"
    assert page_reader._classify(BrowserUnavailable("x"), []).code == "unsupported"
    refused = BrowserRenderError("x", code="navigation_refused")
    assert page_reader._classify(refused, ["https://elsewhere.test/"]).code == "out_of_scope"
    wrapper = RuntimeError("x")
    wrapper.__cause__ = CrawlerError("x", code="challenge")
    assert page_reader._classify(wrapper, []).code == "challenge"
    assert page_reader._classify(RuntimeError("challenge"), []).code == "internal"


@pytest.mark.parametrize(("code", "final", "official"), [
    ("challenge", True, "blocked"), ("login_required", True, "unavailable"),
    ("rejection_page", True, "unavailable"), ("decode_error", True, "unavailable"),
    ("unsupported", False, "unavailable"), ("parser_limit", False, "unavailable"),
    ("empty", False, "no_body_in_source"), ("timeout", False, "timeout"),
    ("robots_pacing_limit", True, "robots_unavailable"),
])
def test_retry_and_official_source_decisions_follow_the_code(code, final, official):
    exc = CrawlerError("HTTP 403 robots time limit", code=code)
    assert is_final_error(exc) is final
    assert service._failure_reason(exc) == official


def test_parser_tokens_are_public_and_transport_text_is_not():
    exc = DocumentParseError("ZIP read budget exhausted.", code="parser_limit", diagnostic="hwpx_zip_limit")
    assert str(exc) == "hwpx_zip_limit: ZIP read budget exhausted."
    assert devdocs._parser_error_details(exc) == {"error_code": "hwpx_zip_limit"}
    assert devdocs._parser_error_details(CrawlerNetworkError("hwpx_zip_limit: x")) == {}
    assert devdocs._parser_error_details(ValueError("hwpx_zip_limit: x")) == {}


def test_unknown_codes_are_refused():
    with pytest.raises(AssertionError):
        CrawlerError("x", code="whatever")
