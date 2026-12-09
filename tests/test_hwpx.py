"""Entirely synthetic HWPX fixtures; no office program or external resources."""
from html import escape
from io import BytesIO
import struct
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from local_crawler import hwpx
from local_crawler.documents import DocumentParseError
from local_crawler.hwpx import is_hwpx, parse_hwpx

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HS = "http://www.hancom.co.kr/hwpml/2011/section"
OPF = "http://www.idpf.org/2007/opf/"


def paragraph(text):
    return f"<hp:p><hp:run><hp:t>{escape(text)}</hp:t></hp:run></hp:p>"


def section(body):
    return f'<hs:sec xmlns:hs="{HS}" xmlns:hp="{HP}">{body}</hs:sec>'


def make_hwpx(bodies=None, *, order=None, extra=None, replace=None, omit=()):
    bodies = bodies or [paragraph("지원 자격: 3.25 이상이며 해당하지 않는 자는 지원할 수 없다.")]
    order = list(range(len(bodies))) if order is None else order
    manifest = "".join(f'<opf:item id="section{i}" href="Contents/section{i}.xml" media-type="application/xml"/>'
                       for i in range(len(bodies)))
    spine = "".join(f'<opf:itemref idref="section{i}"/>' for i in order)
    parts = {"mimetype": b"application/hwp+zip",
             "Contents/content.hpf": f'<opf:package xmlns:opf="{OPF}"><opf:metadata><opf:title>합성 모집요강</opf:title></opf:metadata><opf:manifest>{manifest}</opf:manifest><opf:spine>{spine}</opf:spine></opf:package>',
             **{f"Contents/section{i}.xml": section(body) for i, body in enumerate(bodies)}}
    parts.update(extra or {})
    parts.update(replace or {})
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, text in parts.items():
            if name not in omit:
                archive.writestr(name, text)
    return stream.getvalue()


def table(cells, *, span=""):
    return ("<hp:tbl><hp:tr>" + "".join(f"<hp:tc>{span}<hp:subList>{cell}</hp:subList></hp:tc>"
                                        for cell in cells) + "</hp:tr></hp:tbl>")


def test_spine_order_and_source_values_are_preserved_with_limited_quality():
    page = parse_hwpx(make_hwpx([paragraph("첫 구역 아니다 −3.25 ≠ 3.25; 1,000명"), paragraph("두번째 2027. 1. 5.")], order=[1, 0]))
    assert page["engine"] == "hwpx" and page["title"] == "합성 모집요강"
    assert page["authors"] == [] and page["links"] == []
    assert page["markdown"] == "두번째 2027. 1. 5.\n\n첫 구역 아니다 −3.25 ≠ 3.25; 1,000명"
    assert page["extraction_quality"]["section_paths"] == ["Contents/section1.xml", "Contents/section0.xml"]
    assert page["quality"]["status"] == "limited" and page["full_text"] is False
    assert page["quality"]["text_fidelity_verified"] is False
    assert page["quality"]["source_completeness_verified"] is False


def test_inline_table_nested_table_span_and_tail_keep_source_order():
    nested = table([paragraph("중첩 −2")])
    outer = table([paragraph("12명 지원불가") + nested, paragraph("3.25")],
                  span='<hp:cellSpan rowSpan="2" colSpan="3"/>')
    body = f"<hp:p><hp:run><hp:t>표 앞</hp:t>{outer}<hp:t>표 뒤</hp:t></hp:run></hp:p>"
    page = parse_hwpx(make_hwpx([body]))
    text = page["markdown"]
    assert text.index("표 앞") < text.index("12명 지원불가") < text.index("중첩 −2") < text.index("3.25") < text.index("표 뒤")
    assert text.count("<table>") == text.count("</table>") == 2
    assert '<td rowspan="2" colspan="3">' in text
    assert page["quality"]["table_count"] == 2


def test_text_controls_and_html_escaping():
    body = '<hp:p><hp:run><hp:t>1<hp:tab/>2<hp:lineBreak/>3<hp:nbSpace/>4</hp:t></hp:run></hp:p>'
    text = parse_hwpx(make_hwpx([body + table([paragraph('<script>alert(1)</script> & A < B')])]))["markdown"]
    assert "1\t2\n3\u00a04" in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; A &lt; B" in text
    assert "<script>" not in text


def test_container_declares_custom_package_root_and_relative_manifest():
    content = make_hwpx()
    with ZipFile(BytesIO(content)) as archive:
        package = archive.read("Contents/content.hpf").replace(b'Contents/section0.xml', b'section0.xml')
    container = '<container><rootfiles><rootfile full-path="Contents/book.hpf" media-type="application/hwpml-package+xml"/></rootfiles></container>'
    result = parse_hwpx(make_hwpx(extra={"META-INF/container.xml": container, "Contents/book.hpf": package},
                                 omit={"Contents/content.hpf"}))
    assert "지원할 수 없다" in result["markdown"]


@pytest.mark.parametrize("tag", ["equation", "footNote", "endNote", "pic", "chart", "header", "footer", "rect", "switch"])
def test_unsupported_material_has_explicit_diagnostics(tag):
    body = paragraph("지원불가") + f"<hp:p><hp:run><hp:{tag}>{paragraph('생략 내용')}</hp:{tag}></hp:run></hp:p>"
    page = parse_hwpx(make_hwpx([body]))
    assert page["quality"]["unsupported_elements"][tag] == 1
    assert f"[HWPX omitted: {tag}]" in page["markdown"] and "생략 내용" not in page["markdown"]
    assert any(tag in warning for warning in page["warnings"])


def test_macro_members_are_never_executed_and_reported():
    page = parse_hwpx(make_hwpx(extra={"Scripts/DefaultJScript": b"throw new Error('must not run')"}))
    assert page["quality"]["ignored_script_members"] == 1
    assert any("never executed" in warning for warning in page["warnings"])


@pytest.mark.parametrize("path", ["../escape", "/absolute", "C:/drive", "Contents/../bad", "nested.zip", "CONTENTS/SECTION0.XML"])
def test_unsafe_zip_members_rejected(path):
    with pytest.raises(DocumentParseError, match="unsafe_package"):
        parse_hwpx(make_hwpx(extra={path: b"hostile"}))


def test_disguised_nested_zip_rejected():
    with pytest.raises(DocumentParseError, match="nested_package"):
        parse_hwpx(make_hwpx(extra={"BinData/image.dat": b"PK\x03\x04not-an-image"}))


def test_compression_bomb_rejected():
    stream = BytesIO(make_hwpx())
    with ZipFile(stream, "a") as archive:
        archive.writestr("bomb", b"x" * 500_000, compress_type=ZIP_DEFLATED)
    with pytest.raises(DocumentParseError, match="compression ratio"):
        parse_hwpx(stream.getvalue())


@pytest.mark.parametrize("target", ["https://evil.example/section0.xml", "file:///secret", "//evil.example/x", "../../x", "%2e%2e/x", "C:/secret", "section0.xml#part", "section0.xml?x=1"])
def test_remote_or_escaping_manifest_paths_rejected(target):
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(b'Contents/section0.xml', target.encode())
    with pytest.raises(DocumentParseError, match="invalid_path"):
        parse_hwpx(make_hwpx(replace={"Contents/content.hpf": package}))


@pytest.mark.parametrize("part", ["Contents/content.hpf", "Contents/section0.xml", "META-INF/manifest.xml", "META-INF/container.xml"])
def test_dtd_and_entities_rejected_in_every_parsed_xml(part):
    malicious = '<!DOCTYPE root [<!ENTITY x SYSTEM "file:///secret">]><root>&x;</root>'
    with pytest.raises(DocumentParseError, match="invalid_xml"):
        parse_hwpx(make_hwpx(replace={part: malicious}))


def test_missing_section_and_declared_section_outside_spine_rejected():
    with pytest.raises(DocumentParseError, match="missing resource"):
        parse_hwpx(make_hwpx(omit={"Contents/section0.xml"}))
    with pytest.raises(DocumentParseError, match="missing_section"):
        parse_hwpx(make_hwpx([paragraph("one"), paragraph("two")], order=[0]))


def test_header_in_spine_and_declared_section_count_checked():
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(
            b"<opf:manifest>", b'<opf:manifest><opf:item id="header" href="Contents/header.xml"/>').replace(
            b"<opf:spine>", b'<opf:spine><opf:itemref idref="header"/>')
    def with_header(count):
        return make_hwpx(extra={"Contents/header.xml": f'<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" secCnt="{count}"/>'},
                         replace={"Contents/content.hpf": package})
    assert parse_hwpx(with_header(1))["quality"]["section_count"] == 1
    with pytest.raises(DocumentParseError, match="header section count"):
        parse_hwpx(with_header(2))


def test_repeated_spine_resource_and_fake_package_namespace_rejected():
    with pytest.raises(DocumentParseError, match="repeated"):
        parse_hwpx(make_hwpx(order=[0, 0]))
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(b"<opf:package", b"<evil:package xmlns:evil=\"urn:evil\"").replace(
            b"</opf:package>", b"</evil:package>")
    with pytest.raises(DocumentParseError, match="invalid_package"):
        parse_hwpx(make_hwpx(replace={"Contents/content.hpf": package}))


def test_encryption_metadata_and_zip_flags_rejected():
    for name, value in [("META-INF/encryption.xml", "x"), ("META-INF/manifest.xml", '<manifest><encryption-data/></manifest>')]:
        with pytest.raises(DocumentParseError, match="encrypted_unsupported"):
            parse_hwpx(make_hwpx(extra={name: value}))
    raw = bytearray(make_hwpx())
    for signature, offset in [(b"PK\x03\x04", 6), (b"PK\x01\x02", 8)]:
        at = raw.index(signature) + offset
        struct.pack_into("<H", raw, at, struct.unpack_from("<H", raw, at)[0] | 1)
    with pytest.raises(DocumentParseError, match="Encrypted"):
        parse_hwpx(bytes(raw))


@pytest.mark.parametrize("raw,match", [(b"not zip", "invalid_package"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "legacy_hwp_unsupported"), (b"", "invalid_input")])
def test_invalid_and_legacy_hwp_rejected(raw, match):
    with pytest.raises(DocumentParseError, match=match):
        parse_hwpx(raw)


def test_no_preview_fallback_for_image_only_document():
    with pytest.raises(DocumentParseError, match="no_text"):
        parse_hwpx(make_hwpx(['<hp:p><hp:run><hp:pic/></hp:run></hp:p>'],
                             extra={"Preview/PrvText.txt": "preview alone is not body extraction"}))


def test_depth_node_character_output_and_input_limits(monkeypatch):
    for constant, limit, content, message in [
        ("MAX_XML_DEPTH", 6, make_hwpx(["<hp:p>" * 10 + "<hp:t>x</hp:t>" + "</hp:p>" * 10]), "xml_limit"),
        ("MAX_XML_NODES", 12, make_hwpx([paragraph("x") * 20]), "xml_limit"),
        ("MAX_XML_CHARS", 20, make_hwpx([paragraph("x" * 30)]), "xml_limit"),
        ("MAX_OUTPUT_CHARS", 15, make_hwpx([paragraph("x" * 30)]), "output_limit"),
        ("MAX_INPUT_BYTES", 20, make_hwpx(), "input_limit"),
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(hwpx, constant, limit)
            with pytest.raises(DocumentParseError, match=message):
                parse_hwpx(content)


def test_invalid_table_span_cannot_create_unbounded_render():
    with pytest.raises(DocumentParseError, match="invalid_table"):
        parse_hwpx(make_hwpx([table([paragraph("x")], span='<hp:cellSpan rowSpan="999999999"/>')]))


def test_table_caption_omission_is_diagnosed():
    source = table([paragraph("12명")]).replace("<hp:tbl>", "<hp:tbl><hp:caption>" + paragraph("표 제목") + "</hp:caption>")
    page = parse_hwpx(make_hwpx([source]))
    assert page["quality"]["unsupported_elements"]["table_caption"] == 1
    assert "12명" in page["markdown"]


@pytest.mark.parametrize("constant,limit,match", [("MAX_ENTRIES", 2, "too many"),
                                                ("MAX_ENTRY_BYTES", 30, "expanded ZIP"),
                                                ("MAX_EXPANDED_BYTES", 40, "expanded ZIP")])
def test_package_budget_caps_are_applied(monkeypatch, constant, limit, match):
    monkeypatch.setattr(hwpx, constant, limit)
    with pytest.raises(DocumentParseError, match=match):
        parse_hwpx(make_hwpx())


def test_sniffer_checks_marker_and_mime_never_bypasses_parse():
    assert is_hwpx(make_hwpx())
    assert not is_hwpx(b"bad")
    assert is_hwpx(b"bad", "application/hwp+zip; charset=binary")
    assert not is_hwpx(make_hwpx(replace={"mimetype": b"application/epub+zip"}))
    with pytest.raises(DocumentParseError):
        parse_hwpx(b"bad")


@pytest.mark.parametrize("namespace", ["http://www.idpf.org/2007/opf/", "http://www.idpf.org/2007/opf"])
def test_hancom_canonical_opf_namespace_and_explicit_slashless_variant(namespace):
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(OPF.encode(), namespace.encode())
    page = parse_hwpx(make_hwpx([paragraph("2027학년도 지원할 수 없다. −3.25")],
                                replace={"Contents/content.hpf": package}))
    assert page["engine"] == "hwpx" and page["title"] == "합성 모집요강"
    assert page["markdown"] == "2027학년도 지원할 수 없다. −3.25"
    assert page["quality"]["section_count"] == 1 and page["full_text"] is False


def test_mixed_opf_namespaces_are_not_silently_merged():
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(
            b"<opf:manifest>", b'<other:manifest xmlns:other="http://www.idpf.org/2007/opf">').replace(
            b"</opf:manifest>", b"</other:manifest>")
    with pytest.raises(DocumentParseError, match="invalid_package"):
        parse_hwpx(make_hwpx(replace={"Contents/content.hpf": package}))


def test_quotes_negatives_and_angle_brackets_remain_source_text():
    text = "'지원불가' 및 \"해당 없음\": −3.25 < 0 & 1 > 0"
    page = parse_hwpx(make_hwpx([paragraph(text) + table([paragraph(text)])]))
    assert page["markdown"].count("'지원불가' 및 \"해당 없음\": −3.25 &lt; 0 &amp; 1 &gt; 0") == 2
    assert "&#x27;" not in page["markdown"] and "&quot;" not in page["markdown"]
