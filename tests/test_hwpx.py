"""Entirely synthetic HWPX fixtures; no office program or external resources."""
from html import escape
from io import BytesIO
import struct
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from local_crawler import ocr, xml_package
from local_crawler.documents import DocumentParseError
from local_crawler.hwpx import parse_hwpx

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


def test_spine_order_and_source_values_are_preserved():
    page = parse_hwpx(make_hwpx([paragraph("첫 구역 아니다 −3.25 ≠ 3.25; 1,000명"), paragraph("두번째 2027. 1. 5.")], order=[1, 0]))
    assert page["engine"] == "hwpx" and page["title"] == "합성 모집요강"
    assert page["authors"] == [] and page["links"] == []
    assert page["markdown"] == "두번째 2027. 1. 5.\n\n첫 구역 아니다 −3.25 ≠ 3.25; 1,000명"
    assert page["section_count"] == 2
    assert page["quality"]["text_fidelity_verified"] is False
    assert page["quality"]["source_completeness_verified"] is False


def test_inline_table_nested_table_span_and_tail_keep_source_order():
    nested = table([paragraph("중첩 −2"), paragraph("7")])
    outer = table([paragraph("12명 지원불가") + nested, paragraph("3.25")],
                  span='<hp:cellSpan rowSpan="2" colSpan="3"/>')
    page = parse_hwpx(make_hwpx([f"<hp:p><hp:run><hp:t>표 앞</hp:t>{outer}<hp:t>표 뒤</hp:t></hp:run></hp:p>"]))
    assert page["markdown"] == ("표 앞\n\n<table>\n<tr>" '<td rowspan="2" colspan="3">12명 지원불가<br/>중첩 −2 | 7</td>'
                                '<td rowspan="2" colspan="3">3.25</td></tr>\n</table>\n\n표 뒤')


def test_text_controls_and_markup_in_the_text():
    body = '<hp:p><hp:run><hp:t>1<hp:tab/>2<hp:lineBreak/>3<hp:nbSpace/>4</hp:t></hp:run></hp:p>'
    text = parse_hwpx(make_hwpx([body + paragraph("<script>alert(1)</script> & A < B")
                                 + table([paragraph("<b>x</b> | y"), paragraph("z")])]))["markdown"]
    assert "1\t2\n3\u00a04" in text
    assert "\\<script>alert(1)\\</script> & A < B" in text
    assert "| \\<b>x\\</b> \\| y | z |" in text


def test_container_declares_custom_package_root_and_relative_manifest():
    content = make_hwpx()
    with ZipFile(BytesIO(content)) as archive:
        package = archive.read("Contents/content.hpf").replace(b'Contents/section0.xml', b'section0.xml')
    container = '<container><rootfiles><rootfile full-path="Contents/book.hpf" media-type="application/hwpml-package+xml"/></rootfiles></container>'
    result = parse_hwpx(make_hwpx(extra={"META-INF/container.xml": container, "Contents/book.hpf": package},
                                 omit={"Contents/content.hpf"}))
    assert "지원할 수 없다" in result["markdown"]


def control(inner):
    return f"<hp:p><hp:run>{inner}</hp:run></hp:p>"


@pytest.mark.parametrize("tag,kind", [("pic", "image"), ("chart", "chart"), ("ole", "ole_object"), ("equation", "equation"),
                                      ("line", "drawing"), ("comboBox", "form_object"), ("header", "header"), ("footer", "footer"),
                                      ("hiddenComment", "hidden_comment"), ("switch><hp:case><hp:chart/></hp:case></hp:switch", "chart")])
def test_what_is_left_out_is_counted(tag, kind):
    inside = "" if "switch" in tag else f"<hp:subList>{paragraph('생략 내용')}</hp:subList></hp:{tag}>"
    page = parse_hwpx(make_hwpx([paragraph("지원불가") + control(f"<hp:{tag}>{inside}")]))
    assert page["markdown"] == "지원불가" and page["quality"]["unsupported_elements"] == {kind: 1}
    assert any(kind in warning for warning in page["warnings"])


def test_an_unknown_element_with_text_is_shown_and_counted():
    page = parse_hwpx(make_hwpx([control(f"<hp:novelty><hp:subList>{paragraph('새 내용')}</hp:subList></hp:novelty>")]))
    assert page["markdown"] == "새 내용" and page["quality"]["unsupported_elements"] == {"unknown_control": 1}


def test_notes_boxes_equations_links_ruby_and_captions():
    note = f"<hp:ctrl><hp:footNote><hp:subList>{paragraph('각주 글')}</hp:subList></hp:footNote></hp:ctrl>"
    link = ('<hp:ctrl><hp:fieldBegin type="HYPERLINK"><hp:parameters><hp:stringParam name="Command">https\\://example.org/a;1;0;0;'
            "</hp:stringParam></hp:parameters></hp:fieldBegin></hp:ctrl><hp:t>누리집</hp:t><hp:ctrl><hp:fieldEnd/></hp:ctrl>")
    number = '<hp:ctrl><hp:autoNum num="3" numType="TABLE"><hp:autoNumFormat type="CIRCLED_DIGIT" suffixChar=")"/></hp:autoNum></hp:ctrl>'
    box = f"<hp:container><hp:rect><hp:drawText><hp:subList>{paragraph('상자 글')}</hp:subList></hp:drawText></hp:rect></hp:container>"
    captioned = table([paragraph("12명"), paragraph("3명")]).replace(
        "<hp:tbl>", '<hp:tbl><hp:caption side="TOP"><hp:subList>' + paragraph("표 제목") + "</hp:subList></hp:caption>")
    page = parse_hwpx(make_hwpx([
        control(f"<hp:t>본문</hp:t>{note}<hp:t> 뒤 </hp:t>{link}<hp:t> 표 </hp:t>{number}")
        + control("<hp:equation><hp:script>x over y</hp:script></hp:equation>"
                  "<hp:dutmal><hp:mainText>漢</hp:mainText><hp:subText>한</hp:subText></hp:dutmal>")
        + control(box) + control(captioned)]))
    assert page["markdown"] == (
        "본문[^1] 뒤 [누리집](https://example.org/a) 표 ③)\n\n[수식: x over y]漢(한)\n\n상자 글\n\n표 제목\n\n"
        "|  |  |\n| --- | --- |\n| 12명 | 3명 |\n\n[^1]: 각주 글")
    assert page["links"] == [{"url": "https://example.org/a", "text": "누리집"}] and page["equation_count"] == 1


def test_tracked_deletions_are_not_shown():
    page = parse_hwpx(make_hwpx([control("<hp:t>남은 <hp:deleteBegin/>지운 글</hp:t>") + control(
        "<hp:t>계속 지움<hp:deleteEnd/>글 <hp:insertBegin/>새 글<hp:insertEnd/></hp:t>")]))
    assert page["markdown"] == "남은\n\n글 새 글" and page["quality"]["unsupported_elements"] == {"deleted_text": 1}


def test_outline_numbers_bullets_and_headings_come_from_the_header_part():
    def shaped(text, shape, style=0):
        return paragraph(text).replace("<hp:p>", f'<hp:p paraPrIDRef="{shape}" styleIDRef="{style}">')
    head = ('<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" secCnt="1"><hh:numbering id="1">'
            '<hh:paraHead start="1" level="1" numFormat="ROMAN_CAPITAL">^1.</hh:paraHead>'
            '<hh:paraHead start="1" level="2" numFormat="HANGUL_SYLLABLE">^2)</hh:paraHead></hh:numbering>'
            '<hh:bullet id="1" char="❍"/>'
            + "".join(f'<hh:paraPr id="{n}"><hh:heading type="{kind}" idRef="{ref}" level="{level}"/></hh:paraPr>' for n, kind, ref, level in (
                (0, "NONE", 0, 0), (1, "OUTLINE", 0, 0), (2, "OUTLINE", 0, 1), (3, "BULLET", 1, 0), (4, "NUMBER", 1, 1)))
            + '<hh:style id="0" name="바탕글"/><hh:style id="1" name="개요 2"/></hh:head>')
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(
            b"<opf:manifest>", b'<opf:manifest><opf:item id="header" href="Contents/header.xml"/>')
    settings = control('<hp:secPr outlineShapeIDRef="1"/><hp:t>표지</hp:t>')
    page = parse_hwpx(make_hwpx([settings + shaped("총칙", 1) + shaped("목적", 2) + shaped("정의", 2) + shaped("업무", 1)
                                 + shaped("항목", 3) + shaped("이름만 제목", 0, 1)],
                                extra={"Contents/header.xml": head}, replace={"Contents/content.hpf": package}))
    assert page["markdown"].split("\n\n") == [
        "표지", "# I. 총칙", "## 가) 목적", "## 나) 정의", "# II. 업무", "❍ 항목", "## 이름만 제목"]


def test_scripts_in_the_package_and_in_the_spine_are_never_read():
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(
            b"<opf:manifest>", b'<opf:manifest><opf:item id="s" href="Scripts/headerScripts.js"/>').replace(
            b"</opf:spine>", b'<opf:itemref idref="s"/></opf:spine>')
    page = parse_hwpx(make_hwpx(extra={"Scripts/headerScripts.js": "<not xml"}, replace={"Contents/content.hpf": package}))
    assert "not xml" not in page["markdown"] and "지원할 수 없다" in page["markdown"]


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
    assert parse_hwpx(with_header(1))["section_count"] == 1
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
        parse_hwpx(make_hwpx([control("<hp:pic/>")], extra={"Preview/PrvText.txt": "preview alone is not body extraction"}))


def test_depth_node_and_output_limits(monkeypatch):
    with pytest.raises(DocumentParseError, match="too_deep"):
        parse_hwpx(make_hwpx(["<hp:p>" * 300 + "<hp:t>x</hp:t>" + "</hp:p>" * 300]))
    with pytest.raises(DocumentParseError, match="2,000,000 characters"):
        parse_hwpx(make_hwpx([paragraph("x" * 1000) * 2001]))
    monkeypatch.setattr(xml_package, "MAX_XML_NODES", 60)
    with pytest.raises(DocumentParseError, match="xml_limit"):
        parse_hwpx(make_hwpx([paragraph("x") * 20]))


def test_invalid_table_span_cannot_create_unbounded_render():
    with pytest.raises(DocumentParseError, match="invalid_table"):
        parse_hwpx(make_hwpx([table([paragraph("x"), paragraph("y")], span='<hp:cellSpan rowSpan="999999999"/>')]))


def test_another_mimetype_is_refused():
    with pytest.raises(DocumentParseError, match="invalid_package"):
        parse_hwpx(make_hwpx(replace={"mimetype": b"application/epub+zip"}))


@pytest.mark.parametrize("namespace", ["http://www.idpf.org/2007/opf/", "http://www.idpf.org/2007/opf"])
def test_hancom_canonical_opf_namespace_and_explicit_slashless_variant(namespace):
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(OPF.encode(), namespace.encode())
    page = parse_hwpx(make_hwpx([paragraph("2027학년도 지원할 수 없다. −3.25")],
                                replace={"Contents/content.hpf": package}))
    assert page["engine"] == "hwpx" and page["title"] == "합성 모집요강"
    assert page["markdown"] == "2027학년도 지원할 수 없다. −3.25"
    assert page["section_count"] == 1


def test_mixed_opf_namespaces_are_not_silently_merged():
    with ZipFile(BytesIO(make_hwpx())) as archive:
        package = archive.read("Contents/content.hpf").replace(
            b"<opf:manifest>", b'<other:manifest xmlns:other="http://www.idpf.org/2007/opf">').replace(
            b"</opf:manifest>", b"</other:manifest>")
    with pytest.raises(DocumentParseError, match="invalid_package"):
        parse_hwpx(make_hwpx(replace={"Contents/content.hpf": package}))


def test_quotes_negatives_and_angle_brackets_remain_source_text():
    text = "'지원불가' 및 \"해당 없음\": −3.25 < 0 & 1 > 0"
    page = parse_hwpx(make_hwpx([paragraph(text) + table([paragraph(text), paragraph("x")])]))
    assert page["markdown"].count(text) == 2 and "&" not in page["markdown"].replace(" & ", "")


def scans(count):
    """A file as a scanner program makes it: pictures of pages and not one letter."""
    body = "".join(f'<hp:p><hp:run><hp:pic><hc:img xmlns:hc="c" binaryItemIDRef="image{n}"/></hp:pic></hp:run></hp:p>'
                   for n in range(count, 0, -1))
    items = "".join(f'<opf:item id="image{n}" href="BinData/image{n}.bmp" media-type="image/bmp"/>' for n in range(1, count + 1))
    return make_hwpx([body], extra={f"BinData/image{n}.bmp": f"picture {n}" for n in range(1, count + 1)}, replace={
        "Contents/content.hpf": f'<opf:package xmlns:opf="{OPF}"><opf:manifest><opf:item id="section0" href="Contents/section0.xml"/>'
                                f'{items}</opf:manifest><opf:spine><opf:itemref idref="section0"/></opf:spine></opf:package>'})


def test_a_file_that_holds_only_pictures_is_read_by_ocr_in_the_order_of_its_pages(monkeypatch):
    class Worker:
        def read(self, picture, *, timeout):
            if picture == b"picture 2":
                raise DocumentParseError("ocr_damaged: x", code="unsupported_format")
            text = picture.decode()
            return [ocr.Reading(9, 9, 0.0, (ocr.Line(text, ((0, 0),) * 4, 1.0),), text, 1.0, (), ())]
    monkeypatch.setattr(ocr, "ocr_status", lambda models: {"ready": True, "reason": ""})
    monkeypatch.setattr(ocr, "shared_worker", Worker)
    page = parse_hwpx(scans(3))
    assert page["markdown"].split() == ["picture", "3", "picture", "1"] and page["engine"] == "ocr"
    assert page["full_text"] is False and any("2번째 장: 읽지 못했습니다" in note for note in page["warnings"])
    monkeypatch.setattr(ocr, "PICTURES_TIMEOUT", 0.0)
    with pytest.raises(DocumentParseError, match="ocr_no_text"):
        parse_hwpx(scans(3))


def test_a_file_that_holds_only_pictures_says_what_is_missing_without_ocr(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_status", lambda models: {"ready": False, "reason": "OCR이 없습니다."})
    with pytest.raises(DocumentParseError, match="그림 3장만 있는 문서입니다. OCR이 없습니다.") as caught:
        parse_hwpx(scans(3))
    assert caught.value.code == "empty"
