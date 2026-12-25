"""The common reader of OLE compound files, checked on small written files, damaged ones and against olefile."""

import struct
import time

import pytest

from local_crawler.document_base import DocumentParseError
from local_crawler.ole_file import MAGIC, OleFile
from office97_writer import ole

SMALL, LARGE = bytes(range(200)), bytes(range(256)) * 40
STREAMS = {"WordDocument": LARGE, "1Table": SMALL, "Empty": b"", "ObjectPool/Inner": b"inside", "ObjectPool/Big": LARGE[::-1]}


def refused(content: bytes) -> DocumentParseError:
    with pytest.raises(DocumentParseError) as caught:
        OleFile(content, "doc")
    return caught.value


def test_streams_are_found_by_name_whatever_the_case():
    box = OleFile(ole(STREAMS))
    assert set(box.names) == {"worddocument", "1table", "empty", "objectpool"}
    for path, data in STREAMS.items():
        assert box.exists(path) and box.exists(path.upper())
        assert box.size(path) == len(data) and box.read(path.lower()) == data
    for path in ("Missing", "ObjectPool/Missing", "WordDocument/Inner", "Inner", ""):
        assert not box.exists(path) and box.size(path) == 0 and box.read(path) is None
    assert box.exists("ObjectPool") and box.read("ObjectPool") is None      # a folder holds no bytes


@pytest.mark.parametrize("names, kind", [
    (["WordDocument"], "doc"), (["PowerPoint Document"], "ppt"), (["PP97_DUALSTORAGE/Current User", "PP40"], "ppt"),
    (["PP40"], "ppt95"), (["Workbook"], "xls"), (["Book"], "xls"), (["FileHeader", "BodyText/Section0"], "hwp"),
    (["__properties_version1.0"], "msg"), (["EncryptedPackage", "EncryptionInfo"], "encrypted"), (["Something"], "ole"),
    # A document that holds another one as an object is not that other one.
    (["WordDocument", "ObjectPool/Workbook"], "doc"),
])
def test_the_program_that_a_file_belongs_to(names, kind):
    assert OleFile(ole({name: b"x" * 10 for name in names})).kind == kind


def test_what_is_no_container_is_refused_in_the_words_of_its_reader():
    whole = ole(STREAMS)
    for content in (b"", b"PK\x03\x04", MAGIC, whole[:1000], b"x" + whole):
        error = refused(content)
        assert error.code == "unsupported_format" and str(error).startswith("doc_invalid_container: ")
    for offset, form, value in ((30, "<H", 3), (30, "<H", 20), (32, "<H", 0), (44, "<I", 0xFFFFFF), (64, "<I", 0xFFFFFF),
                                (72, "<I", 0xFFFFFF)):
        content = bytearray(whole)
        struct.pack_into(form, content, offset, value)
        assert refused(bytes(content)).code == "unsupported_format"


def test_a_stream_shorter_than_it_says():
    whole = ole({"Other": LARGE * 3, "WordDocument": LARGE})
    entry = whole.index("WordDocument".encode("utf-16-le"))

    def declared(size: int) -> OleFile:
        content = bytearray(whole)
        struct.pack_into("<I", content, entry + 120, size)
        return OleFile(bytes(content))

    box = declared(len(LARGE) + 6000)
    assert box.size("WordDocument") == len(LARGE) + 6000 and box.read("WordDocument") == LARGE
    with pytest.raises(DocumentParseError, match="longer than the file"):
        declared(0x7FFFFFFF).read("WordDocument")


@pytest.mark.parametrize("missing", [1, 600, 5000, 12_000, 20_000])
def test_a_file_that_was_not_downloaded_to_the_end_gives_only_true_bytes(missing):
    try:
        box = OleFile(ole(STREAMS)[:-missing])
    except DocumentParseError:
        return
    for path, data in STREAMS.items():
        found = box.read(path)
        assert found is None or data.startswith(found)


def test_a_chain_that_comes_back_to_itself_ends():
    whole = ole({"WordDocument": LARGE})
    box = OleFile(whole)
    first = struct.unpack_from("<I", box._entries[1], 116)[0]
    table = (struct.unpack_from("<I", whole, 76)[0] + 1) * 512
    content = bytearray(whole)
    struct.pack_into("<I", content, table + 4 * (first + 1), first)
    with pytest.raises(DocumentParseError, match="comes back to itself"):
        OleFile(bytes(content)).read("WordDocument")


def test_a_directory_that_points_back_ends():
    whole = ole({"A": SMALL, "B": SMALL, "C": SMALL})
    entry = whole.index("C\0".encode("latin-1"), 512)
    content = bytearray(whole)
    struct.pack_into("<2I", content, entry + 68, 1, 0)
    box = OleFile(bytes(content))
    assert set(box.names) == {"a", "b", "c"}


def test_no_damaged_file_costs_time_or_raises_anything_else():
    whole = ole(STREAMS)
    started = time.process_time()
    for at in range(0, len(whole), 7):
        content = bytearray(whole)
        content[at:at + 4] = b"\xff\xff\xff\x7f" if at % 2 else b"\x01\0\0\0"
        try:
            box = OleFile(bytes(content))
            for path in STREAMS:
                box.read(path)
        except DocumentParseError:
            pass
    assert time.process_time() - started < 20


def test_the_same_bytes_as_olefile():
    olefile = pytest.importorskip("olefile")
    from io import BytesIO
    content = ole({**STREAMS, "한글 이름": SMALL * 9, "Data": LARGE * 60})
    box = OleFile(content)
    with olefile.OleFileIO(BytesIO(content)) as known:
        paths = ["/".join(path) for path in known.listdir()]
        assert len(paths) == 7
        for path in paths:
            assert box.read(path) == known.openstream(path).read()
