"""The one reader of zipped XML packages against forged directories, bombs and declarations. All input is synthetic."""
import struct
import time
import zipfile
import zlib
from io import BytesIO

import pytest

from local_crawler import xml_package
from local_crawler.document_base import DocumentParseError
from local_crawler.epub import parse_epub
from local_crawler.hwpx import parse_hwpx
from local_crawler.xml_package import MAX_ENTRIES, Package
from scripts.generate_synthetic_epub import make_epub
from test_hwpx import make_hwpx


def pack(parts, *, compression=zipfile.ZIP_DEFLATED, force_zip64=False):
    target = BytesIO()
    with zipfile.ZipFile(target, "w", compression) as archive:
        for name, data in parts.items():
            with archive.open(zipfile.ZipInfo(name) if compression == zipfile.ZIP_STORED else name, "w", force_zip64=force_zip64) as part:
                part.write(data if isinstance(data, bytes) else data.encode())
    return target.getvalue()


def forge(content, name, **values):
    """Change fields of one member in both of its headers."""
    data = bytearray(content)
    with zipfile.ZipFile(BytesIO(content)) as archive:
        local = archive.getinfo(name).header_offset
    central = data.index(b"PK\x01\x02")
    while True:
        length, extra, comment = struct.unpack_from("<3H", data, central + 28)
        if bytes(data[central + 46:central + 46 + length]).decode() == name:
            break
        central += 46 + length + extra + comment
    places = {"size": ("<I", 22, 24), "crc": ("<I", 14, 16), "packed": ("<I", 18, 20), "flags": ("<H", 6, 8), "method": ("<H", 8, 10)}
    for field, value in values.items():
        shape, in_local, in_central = places[field]
        struct.pack_into(shape, data, local + in_local, value)
        struct.pack_into(shape, data, central + in_central, value)
    return bytes(data)


def refusal(act, code, match):
    started = time.process_time()
    with pytest.raises(DocumentParseError, match=match) as caught:
        act()
    assert caught.value.code == code and time.process_time() - started < 10


def reading(content, name="a.xml", **options):
    return lambda: Package(content, "test", **options).read(name)


# -- the directory ----------------------------------------------------------------


@pytest.mark.parametrize("names,options", [
    (["../escape"], {}), (["/absolute"], {}), (["C:/drive"], {}), (["x/../bad"], {}), (["x/./a.xml", "x/a.xml"], {}),
    (["A.xml", "a.XML"], {}), (["inside.zip"], {"sealed": True}), (["b.DOCX"], {"sealed": True})])
def test_paths_that_escape_or_repeat_and_packages_inside(names, options):
    content = pack(dict.fromkeys(names, b"hostile"))
    refusal(lambda: Package(content, "test", **options), "unsupported", "test_unsafe_package")
    if options:
        assert Package(content, "test").names == tuple(names)         # an Office file may hold others


@pytest.mark.parametrize("old,new", [(b"x/b.xml", b"x\\b.xml"), (b"x/b.xml", b"x\x00b.xml")])
def test_backslash_and_nul_in_a_name(old, new):
    refusal(lambda: Package(pack({"x/b.xml": b"x"}).replace(old, new), "test"), "unsupported", "invalid package path")


def test_entries_are_counted_before_zipfile_makes_objects(monkeypatch):
    many = pack({f"{number}": b"" for number in range(MAX_ENTRIES + 1)}, compression=zipfile.ZIP_STORED)
    content = bytearray(many)
    struct.pack_into("<2H", content, content.rfind(b"PK\x05\x06") + 8, 1, 1)           # the end record lies about them
    monkeypatch.setattr(xml_package, "ZipFile", lambda *_: pytest.fail("too many records reached ZipFile"))
    for hostile in (many, bytes(content)):
        refusal(lambda hostile=hostile: Package(hostile, "test"), "parser_limit", "too many ZIP entries")


@pytest.mark.parametrize("place,shape,value", [(12, "<I", 2 ** 31), (16, "<I", 0xFFFFFFFE), (12, "<I", 0xFFFFFFFF)])
def test_an_end_record_that_points_elsewhere(place, shape, value):
    content = bytearray(pack({"a.xml": b"<a/>"}))
    struct.pack_into(shape, content, content.rfind(b"PK\x05\x06") + place, value)
    refusal(reading(bytes(content)), "unsupported_format", "test_invalid_package")


def test_passwords_and_other_compression_are_refused_for_every_member():
    content = pack({"a.xml": b"<a/>", "other": b"x"})
    refusal(lambda: Package(forge(content, "other", flags=1), "test"), "encrypted_document", "Encrypted")
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, 99):
        refusal(lambda method=method: Package(forge(content, "other", method=method), "test"), "unsupported_format", "compression")


@pytest.mark.parametrize("member64,end64,prefix", [(True, False, b""), (False, True, b""), (True, True, b"prefix")])
def test_small_zip64_files_and_data_in_front_still_open(member64, end64, prefix):
    content = pack({"a.xml": b"<a/>"}, force_zip64=member64)
    if end64:
        end = content.rfind(b"PK\x05\x06")
        _, _, _, _, count, size, offset, _ = struct.unpack_from("<4s4H2IH", content, end)
        content = (content[:end] + struct.pack("<4sQ2H2I4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, size, offset)
                   + struct.pack("<4sIQI", b"PK\x06\x07", 0, end, 1)
                   + struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 65535, 65535, 0xFFFFFFFF, 0xFFFFFFFF, 0))
    assert reading(prefix + content)() == b"<a/>"


# -- unpacking ----------------------------------------------------------------------


@pytest.mark.parametrize("actual", [512, 65_536, 5_000_000])
def test_a_forged_size_with_a_matching_checksum_cannot_hide_more(monkeypatch, actual):
    payload = b"x" * actual
    content = forge(pack({"a.xml": payload}), "a.xml", size=100, crc=zlib.crc32(payload[:100]))
    make, asked = zlib.decompressobj, []

    class Spy:
        def __init__(self, *arguments):
            self.inner = make(*arguments)

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def decompress(self, data, most):
            asked.append(most)
            return self.inner.decompress(data, most)

    monkeypatch.setattr(xml_package.zlib, "decompressobj", Spy)
    refusal(reading(content), "unsupported_format", "exceeds declared size")
    refusal(lambda: list(Package(content, "test").walk("a.xml", ("a",))), "unsupported_format", "exceeds declared size")
    assert asked and max(asked) <= 101


def test_checksum_size_and_broken_streams():
    content = pack({"a.xml": bytes(range(256)) * 9})
    packed = zipfile.ZipFile(BytesIO(content)).getinfo("a.xml")
    broken = bytearray(content)
    at = packed.header_offset + 30 + 5
    broken[at:at + 3] = b"\xff\xff\xff"
    for hostile in (forge(content, "a.xml", crc=packed.CRC ^ 1), forge(content, "a.xml", size=packed.file_size + 5),
                    forge(content, "a.xml", packed=packed.compress_size - 2), bytes(broken),
                    forge(pack({"a.xml": b"abcdef"}, compression=zipfile.ZIP_STORED), "a.xml", size=3),
                    forge(pack({"a.xml": b"abcdef"}, compression=zipfile.ZIP_STORED), "a.xml", size=90)):
        refusal(reading(hostile), "unsupported_format", "test_invalid_package")


def test_declared_sizes_are_refused_before_anything_is_unpacked(monkeypatch):
    content = pack({"a.xml": b"<a/>", "b.xml": b"<b/>"})
    refusal(reading(forge(content, "a.xml", size=xml_package.MAX_PART_BYTES + 1)), "parser_limit", "expanded ZIP content")
    monkeypatch.setattr(xml_package, "MAX_XML_BYTES", 7)
    package = Package(content, "test")
    assert package.xml("a.xml").tag == "a"
    refusal(lambda: package.xml("b.xml"), "parser_limit", "expanded ZIP content")
    refusal(lambda: Package(content, "test").read("a.xml") + package.read("a.xml"), "parser_limit", "expanded ZIP content")


def test_a_bomb_beside_the_text_is_refused_in_sealed_formats_and_never_unpacked_in_others():
    content = pack({"a.xml": b"<a/>", "bomb": bytes(3_000_000), "blank.bmp": bytes(3_000_000)})
    refusal(lambda: Package(content, "test", sealed=True), "parser_limit", "compression ratio")
    package = Package(content, "test")
    assert package.xml("a.xml").tag == "a" and package._bytes == 4
    assert Package(pack({"a.xml": b"<a/>", "blank.bmp": bytes(3_000_000)}), "test", sealed=True).xml("a.xml").tag == "a"


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_a_package_under_another_name_is_recognised(compression):
    content = pack({"image.dat": pack({"x": b"y"})}, compression=compression)
    refusal(lambda: Package(content, "test", sealed=True), "unsupported", "nested_package")


# -- XML ------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    '<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>', '<!DOCTYPE a [<!ENTITY x SYSTEM "file:///secret">]><a>&x;</a>',
    '<!DOCTYPE a [<!entity % p "q">]><a/>', '<!DOCTYPE a [<!ATTLIST a b CDATA "c">]><a/>'])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-7"])
def test_declarations_are_refused_in_every_encoding(text, encoding):
    if encoding == "utf-7" and "&x;" not in text:
        return                  # only what can put text into the document is looked for after parsing
    raw = f'<?xml version="1.0" encoding="{encoding}"?>'.encode("ascii" if encoding == "utf-7" else encoding)
    body = text.replace("<", "+ADw-").replace("!", "+ACE-").encode() if encoding == "utf-7" else text.encode(encoding)
    content = pack({"a.xml": raw + (body[2:] if encoding == "utf-16" else body)})
    for act in (lambda: Package(content, "test").xml("a.xml"), lambda: list(Package(content, "test").walk("a.xml", ("a",)))):
        with pytest.raises(DocumentParseError, match="test_invalid_xml"):
            act()


def test_a_declaration_on_the_border_of_two_pieces_is_seen():
    for shift in range(12):
        text = b"<!DOCTYPE a [" + b" " * (65_536 - 13 - shift) + b'<!ENTITY x "y">]><a/>'
        refusal(lambda text=text: list(Package(pack({"a.xml": text}), "test").walk("a.xml", ("a",))), "unsupported", "DTD/entity")


def test_a_bare_document_type_is_no_declaration():
    text = '<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd"><ncx>한글</ncx>'
    assert Package(pack({"a.xml": text}), "test").xml("a.xml").text == "한글"


def test_depth_nodes_attributes_and_long_texts_are_bounded():
    for text, match in (("<a>" * 300 + "</a>" * 300, "too_deep"), ("<a>" + "<b/>" * 2_000_001 + "</a>", "too many XML nodes"),
                        ("<a " + " ".join(f'b{n}=""' for n in range(3_000_001)) + "/>", "too many XML nodes")):
        refusal(lambda text=text: Package(pack({"a.xml": text}), "test").xml("a.xml"), "parser_limit", match)


def test_walking_frees_what_was_handled_and_stops_at_its_own_limits(monkeypatch):
    content = pack({"a.xml": "<a xmlns='n'>" + "<b><c>1</c></b><d/>" * 50_000 + "</a>"})
    count = 0
    for _, node in Package(content, "test").walk("a.xml", ("b",)):
        count += 1
        assert node[0].text == "1" and len(list(node.itersiblings(preceding=True))) <= 2
    assert count == 50_000
    monkeypatch.setattr(xml_package, "MAX_STREAM_NODES", 1000)
    refusal(lambda: list(Package(content, "test").walk("a.xml", ("b",))), "parser_limit", "too many XML nodes")
    monkeypatch.setattr(xml_package, "MAX_STREAM_BYTES", 1000)
    refusal(lambda: list(Package(content, "test").walk("a.xml", ("b",))), "parser_limit", "expanded ZIP content")


def test_relations_stay_inside_and_tell_outside_addresses_apart():
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
    rows = [("a", "styles", "../../../x.xml", ""), ("b", "slide", "/ppt/s.xml", ""), ("c", "hyperlink", "file:///x", ' TargetMode="External"')]
    content = pack({"ppt/_rels/p.xml.rels": "<Relationships>" + "".join(
        f'<Relationship Id="{name}" Type="{kind}{word}" Target="{target}"{mode}/>' for name, word, target, mode in rows) + "</Relationships>"})
    relations = Package(content, "test").relations("ppt/p.xml")
    assert [relations[name].target for name in "abcd"] == ["x.xml", "ppt/s.xml", "file:///x", ""]
    assert relations.of("hyperlink", "none") == "none" and relations["c"].external
    assert Package(content, "test").relations("other.xml") == {}


@pytest.mark.parametrize("parse,content", [(parse_hwpx, make_hwpx()), (parse_epub, make_epub(chapters=1))], ids=["hwpx", "epub"])
def test_one_changed_byte_gives_text_or_a_typed_error(parse, content):
    for at in range(0, len(content), 11):
        broken = bytearray(content)
        broken[at] ^= 0x55
        try:
            parse(bytes(broken))
        except DocumentParseError:
            pass
