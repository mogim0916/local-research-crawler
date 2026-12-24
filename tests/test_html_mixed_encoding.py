"""Quotation gates for visible byte ambiguities and HTML character references."""

from datetime import datetime, timezone
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_encoding import decode_html as _decode_html
from local_crawler.html_encoding import HTML_ENCODING_HOLD
from test_html_encoding import KR, MIME, ROOT, TARGET, URL, UTF, service, source


@pytest.mark.parametrize("codec", ["utf-8", "cp949", "euc-kr"])
@pytest.mark.parametrize("where", ["http", "http-equiv"])
def test_terminal_semicolon_preserves_a_single_charset(codec, where):
    mime = f'Application/XHTML+XML; other="a;b"; charset="{codec}"; \t'
    head = f"<meta http-equiv='Content-Type' content='{mime}'>" if where == "http-equiv" else ""
    raw = source(TARGET, head).encode(codec)
    text, encoding, warnings = _decode_html(raw, URL, "" if head else mime)
    assert TARGET in text and encoding["name"] == codec
    assert encoding["source"] == ("meta" if head else "http")
    assert not warnings and not encoding["uncertain"]


@pytest.mark.parametrize("suffix", [";;", "; charset=CP949;", ";; foo=bar", "; garbage;", ";\r\n"])
def test_terminal_semicolon_does_not_hide_invalid_parameters(suffix):
    _, info, _ = _decode_html(source().encode("cp949"), URL, MIME + suffix)
    assert info["uncertain"] and "invalid_declaration" in info["issues"]


@pytest.mark.parametrize("codec,base,token", [
    ("cp949", "등록비는 1,500원", "면제"),
    ("cp949", "신청 자격은", "취소"),
    ("euc-kr", "등록비 결제", "조건"),
    ("windows-1252", "Fee 2.5%", "부과하지 않는다"),
    ("windows-1252", "Fee", "−2.5%"),
])
async def test_mixed_legacy_changes_citation_only_and_preserves_raw(tmp_path, codec, base, token):
    trailer = "<!-- \xa0 -->" if codec == "windows-1252" else ""
    raw = source(f"{base} ITEM", extra=trailer).encode(codec).replace(b"ITEM", token.encode())
    mime = f"text/html; charset={codec}"
    observed = token.encode().decode(codec)
    assert observed != token
    reader = service(tmp_path, raw, mime)
    try:
        direct = await reader.research_web("Survey report", urls=[URL])
        cached = await reader.research_web("Survey report", urls=[URL])
        docs = await reader.query_docs("Survey report", root_url=ROOT, urls=[URL])
        stored = reader.archive.get_stored(URL, 10**12)
        assert reader.originals.read(stored["original"]) == raw
        for report in (direct, cached, docs):
            assert not report["sections"] and not report.get("unverified_excerpts")
            assert report["pages"][0]["section_omission_reason"] == HTML_ENCODING_HOLD
            assert report["pages"][0]["raw_sha256"] == sha256(raw).hexdigest()
        page = reader.read_archive(URL)
        assert page["encoding"]["uncertain"] and page["quote_eligible"] is False
        assert "possible_mixed_encoding" in page["encoding"]["issues"]
        assert normalize("NFC", observed) in normalize("NFC", page["markdown"])
        assert token not in page["markdown"]
        assert "_TOKEN" not in str(page)
        assert reader.fetcher.calls == [URL]
    finally:
        await reader.aclose()


@pytest.mark.parametrize("token", ["&#65533;", "&#xFFFD;", "&#X0000fffd", "&#0;", "&#xD800;",
                                    "&#x110000;", pytest.param("&#" + "9" * 5000 + ";", id="oversize")])
def test_visible_invalid_character_references_are_held_without_rewriting(token):
    raw = source(f"before{token} after").encode()
    page = extract_html_page(raw, URL)
    assert page["encoding"]["uncertain"] and page["quote_omission_reason"] == HTML_ENCODING_HOLD
    assert "before" in page["markdown"] and "after" in page["markdown"]
    assert "replacement_decode" not in page["encoding"]["issues"]
    if token.lower().endswith(("65533;", "fffd;", "fffd")):
        assert "before\ufffd after" in page["markdown"]
        assert "rendered_replacement_character" in page["encoding"]["issues"]
    else:
        assert "invalid_character_reference" in page["encoding"]["issues"]
    assert any("자동 인용" in text for text in page["warnings"])


@pytest.mark.parametrize("codec,body,noise", [
    ("cp949", "학교는 수수료를 받지 않습니다. 짧짧짧", "면제"),
    ("euc-kr", "똠 “아님” １.２５%", "조건"),
    ("windows-1252", "“Café…” – pièces coûtant €2.50, 10% de réduction", "부과하지 않는다"),
    ("utf-8", "주석과 본문 구분", "면제"),
])
@pytest.mark.parametrize("wrapper", ["<!-- {} -->", "<script>let note = '{}';</script>",
                                     "<p hidden>{}</p>", '<p class="hush">{}</p>',
                                     '<p class="paywall">{}</p>'])
def test_hidden_sequences_and_references_do_not_block_public_text(codec, body, noise, wrapper):
    raw = source(body, extra=wrapper.format("ITEM &#65533; &#0; &#x110000;")).encode(codec)
    page = extract_html_page(raw.replace(b"ITEM", noise.encode()), URL,
                             content_type=f"text/html; charset={codec}")
    assert body in page["markdown"] and "_TOKEN" not in str(page)
    assert not page["encoding"]["uncertain"] and page.get("quote_eligible") is not False
    assert "\ufffd" not in page["markdown"] and not page["quality"].get("encoding_uncertain")


def test_escaped_examples_and_valid_html_references_remain_usable():
    raw = source("Example <code>&amp;#xFFFD;</code> applies &#8722;2.5% &#54620; &#x1F33B;").encode()
    page = extract_html_page(raw, URL)
    assert "&#xFFFD;" in page["markdown"] and "−2.5% 한 🌻" in page["markdown"]
    assert not page["encoding"]["uncertain"]


def test_visible_replacement_added_by_a_downstream_reader_cannot_escape_the_gate():
    raw = source("Example &amp;#xFFFD;").encode()
    page = extract_html_page(raw, URL)
    # The fallback text reader may expand another layer of escaping.
    assert page["encoding"]["uncertain"] == ("\ufffd" in page["markdown"])


async def test_v5_quoted_mix_is_revalidated_even_with_verified_mime(tmp_path):
    raw = source("학비 ITEM").encode("cp949").replace(b"ITEM", "면제".encode())
    reader = service(tmp_path, raw, MIME)
    try:
        stamp = datetime.now(timezone.utc)
        ref = reader.originals.save(raw, ".bin", url=URL, mime=MIME, fetched_at=stamp.timestamp())
        old = extract_html_page(source("OLD_OBSERVATION").encode(), URL)
        old.update(url=URL, final_url=URL, fetched_at=stamp.isoformat(), original=ref)
        old["quality"]["html_visibility_revision"] = "static-html-v5"
        reader.archive.save_capture(old, fetched_at=stamp.timestamp())
        before = reader.read_archive(URL)
        report = await reader.research_web("Survey report", urls=[URL])
        assert not report["sections"] and not report["unverified_excerpts"]
        assert report["pages"][0]["section_omission_reason"] == HTML_ENCODING_HOLD
        replay = await reader.scrape_url(URL)
        assert replay["quality"]["cache_source_revalidation"]["http_mime_verified"]
        assert "possible_mixed_encoding" in replay["encoding"]["issues"]
        assert reader.read_archive(URL) == before and reader.originals.read(ref) == raw
        assert not reader.fetcher.calls
    finally:
        await reader.aclose()


@pytest.mark.parametrize("label,codec,text,match,held", [
    (UTF, "utf-8", "ª", False, True),
    ("xml", "utf-8", "ª", False, True),
    (UTF, "utf-8", "ª", True, False),
    (UTF, "utf-8-sig", "ª", False, False),
    (UTF, "utf-8", "ASCII", False, False),
    (UTF, "utf-8", TARGET, False, False),
    (KR, "cp949", TARGET, False, False),
])
async def test_v5_replay_distinguishes_missing_mime_from_verified_no_charset(
    tmp_path, label, codec, text, match, held
):
    if label == "xml":
        html = '<?xml version="1.0" encoding="UTF-8"?>' + source(text)
    else:
        html = source(text, label)
    raw = html.encode(codec)
    reader = service(tmp_path, raw, MIME)
    try:
        stamp = datetime.now(timezone.utc)
        ref = reader.originals.save(raw, ".bin", url=URL if match else ROOT,
                                    mime="text/html", fetched_at=stamp.timestamp())
        old = extract_html_page(source("OLD_OBSERVATION").encode(), URL)
        old.update(url=URL, final_url=URL, fetched_at=stamp.isoformat(), original=ref)
        old["quality"]["html_visibility_revision"] = "static-html-v5"
        reader.archive.save_capture(old, fetched_at=stamp.timestamp())
        before = reader.read_archive(URL)
        replay = await reader.scrape_url(URL)
        assert replay["quality"]["cache_source_revalidation"]["http_mime_verified"] is match
        assert replay["encoding"]["uncertain"] is held and text in replay["markdown"]
        if held:
            assert replay["quote_omission_reason"] == HTML_ENCODING_HOLD
            assert "unverified_http_charset" in replay["encoding"]["issues"]
        report = await reader.research_web("Survey report", urls=[URL])
        assert bool(report["sections"]) is not held and not report["unverified_excerpts"]
        assert reader.read_archive(URL) == before and reader.originals.read(ref) == raw
        assert not reader.fetcher.calls
    finally:
        await reader.aclose()
