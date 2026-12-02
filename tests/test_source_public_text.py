"""Offline synthetic guards for the draft adapters."""

import pytest

from local_crawler.source_public_text import extract_official_plain_text


FR = "https://www.federalregister.gov/documents/full_text/text/2025/01/07/2025-00097.txt"
WB = "https://documents1.worldbank.org/curated/en/123/txt/report.txt"


def wrapped(body=b"  Preserve  layout <bullet> and <SUP>2</SUP>.\r\n",
            issue_date=b"Tuesday, January 7, 2025", tail=b"</body>\n</html>"):
    return (b"<html>\n<head>\n<title>Federal Register, Volume 90 Issue 4 (" + issue_date
            + b")</title>\n</head>\n<body><pre>\r\n[Federal Register Volume 90, Number 4 ("
            + issue_date + b")]\r\n[Notices]\r\n[Pages 1106-1115]\r\n"
            b'From the Federal Register Online via the Government Publishing Office [<a href="http://www.gpo.gov">'
            b'www.gpo.gov</a>]\r\n[FR Doc No: 2025-00097]\r\n\r\n'
            b"Document Title Line One\r\nPart Two\r\n\r\nAGENCY: The department.\r\n\r\n"
            + body + b"</pre>" + tail)


def test_fr_pre_keeps_control_geometry_formula_tokens_and_visible_labels():
    body = (
        b"\x00\x00  Keep\r\n  2<SUP>3</SUP> <not-eq> x<INF>1</INF> and <bullet> items."
        b'\r\n<a href="https://example.org/?a=1&amp;b=2">Link &amp; text</a>'
        b'<a href="/cdn-cgi/l/email-protection#123"><span class="__cf_email__" data-cfemail="123">'
        b"[email&#160;protected]</span></a>\r\n"
    )
    script = (b'<script data-cfasync="false" src="/cdn-cgi/scripts/5c5dd728/cloudflare-static/'
              b'email-decode.min.js" defer></script>')
    raw = wrapped(body, tail=script + b"</body>\n</html>")
    page = extract_official_plain_text(raw, FR)
    assert page["title"] == "Document Title Line One Part Two"
    assert page["published_at"] == "2025-01-07"
    assert page["date_provenance"]["source"] == "gpo_visible_issue_header"
    assert page["engine"] == "text:federal-register-pre"
    assert page["markdown"].endswith(
        "\u2400\u2400  Keep\r\n  2<SUP>3</SUP> <not-eq> x<INF>1</INF> and <bullet> items."
        "\r\nLink & text[email\xa0protected]\r\n")
    assert page["markdown"].count("\r\n") == raw.count(b"\r\n")
    assert page["links"] == ["http://www.gpo.gov", "https://example.org/?a=1&b=2"]
    assert page["source_provenance"]["known_email_script_removed"] is True
    assert page["quality"]["source_nul_controls"]["spans"] == [
        {"byte_offset": raw.index(b"\x00"), "decoded_char_offset": raw.index(b"\x00") - raw.index(b"<pre>") - 5,
         "byte_count": 2}]
    assert page["quality"]["status"] == "needs_review"
    assert "replacement character" not in page["warnings"][0]


@pytest.mark.parametrize("url", [
    FR.replace("www.federalregister.gov", "www.federalregister.gov.example.org"),
    FR.replace("https://", "http://"),
    FR.replace("https://", "https://user@"),
    FR.replace("www.federalregister.gov/", "www.federalregister.gov:444/"),
    FR.replace("2025-00097", "2025-00098"),
    FR + "?unverified=template",
    FR.replace("/text/", "/html/"),
])
def test_fr_scope_and_identity_are_required(url):
    assert extract_official_plain_text(wrapped(), url) is None


@pytest.mark.parametrize("raw", [
    b'<html><pre class="code">hello</pre></html>',
    wrapped(tail=b'<script src="/other.js"></script></body>\n</html>'),
    wrapped(tail=b"<article>Keep this separate text</article></body>\n</html>"),
    wrapped(body=b"<pre>ambiguous blocks</pre>"),
    wrapped().replace(b"[FR Doc No: 2025-00097]", b"[FR Doc No: 2025-00098]"),
    wrapped().replace(b"Volume 90 Issue 4", b"Volume 89 Issue 4"),
])
def test_fr_unverified_wrapper_keeps_normal_plain_text_path(raw):
    assert extract_official_plain_text(raw, FR) is None


def test_unsupported_issue_date_is_unknown_despite_route_date():
    wrong_date = extract_official_plain_text(wrapped(issue_date=b"Monday, January 7, 2025"), FR)
    assert wrong_date["published_at"] is None and wrong_date["date_provenance"] is None
    conflicting_route = extract_official_plain_text(wrapped(), FR.replace("/01/07/", "/01/08/"))
    assert conflicting_route["published_at"] is None
    assert conflicting_route["source_provenance"]["observed_issue_date"] == "Tuesday, January 7, 2025"


def test_world_bank_bom_uses_exact_invalid_byte_positions():
    good = "  valid — • “ François \ufffd\r\n".encode()
    raw = b"\xef\xbb\xbf" + good + b"\xe2\x80?\x0c" + " κ".encode()
    page = extract_official_plain_text(raw, WB)
    assert page["markdown"] == "  valid — • “ François \ufffd\r\n\ufffd\ufffd?\x0c κ"
    decoding = page["quality"]["text_decoding"]
    assert decoding["invalid_utf8"] == {
        "byte_count": 2, "spans": [{"byte_offset": 3 + len(good),
                                   "decoded_char_offset": len(good.decode()), "byte_count": 2}],
        "spans_truncated": False, "decoded_offsets_scope": "source_text_after_bom"}
    assert decoding["original_replacement_characters"] == 1
    assert decoding["prefix_bom_bytes"] == 3
    assert page["published_at"] is None and page["quality"]["status"] == "needs_review"


def test_world_bank_valid_bom_and_bounded_diagnostics():
    valid = extract_official_plain_text(b"\xef\xbb\xbf" + "title\r\n—\x0c".encode(), WB)
    assert valid["markdown"] == "title\r\n—\x0c" and not valid["warnings"]
    many = extract_official_plain_text(b"\xef\xbb\xbf" + b"\xff!" * 80, WB)
    diagnostics = many["quality"]["text_decoding"]["invalid_utf8"]
    assert diagnostics["byte_count"] == 80 and len(diagnostics["spans"]) == 64
    assert diagnostics["spans_truncated"] is True and many["markdown"].count("\ufffd") == 80


def test_plain_text_without_same_source_and_bom_keeps_legacy_decoder():
    bom = b"\xef\xbb\xbf" + "plain —".encode()
    assert extract_official_plain_text(b"Fran\xe7ois", WB) is None
    assert extract_official_plain_text("Plain valid UTF-8 —".encode(), WB) is None
    assert extract_official_plain_text(bom, WB.replace("documents1.worldbank.org", "arxiv.org")) is None
    assert extract_official_plain_text(bom, WB.replace(".txt", ".html")) is None
