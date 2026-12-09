"""Small payloads verify preallocation and *actual* bounded inflation."""
from io import BytesIO
from hashlib import sha256
import struct
import zipfile
import zlib

import pytest

from local_crawler import hwpx
from local_crawler.documents import DocumentParseError
from test_hwpx import make_hwpx


def recompress(content, *, force_zip64=False):
    target = BytesIO()
    with zipfile.ZipFile(BytesIO(content)) as source, zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as out:
        for name in source.namelist():
            with out.open(name, "w", force_zip64=force_zip64) as member:
                member.write(source.read(name))
    return target.getvalue()


def forge_member(content, name, *, size=None, crc=None, compressed=None):
    data = bytearray(content)
    with zipfile.ZipFile(BytesIO(content)) as archive:
        local = archive.getinfo(name).header_offset
    central = data.index(b"PK\x01\x02")
    while True:
        length, extra, comment = struct.unpack_from("<3H", data, central + 28)
        if bytes(data[central + 46:central + 46 + length]).decode() == name:
            break
        central += 46 + length + extra + comment
    for value, local_offset, central_offset in [(size, 22, 24), (crc, 14, 16), (compressed, 18, 20)]:
        if value is not None:
            struct.pack_into("<I", data, local + local_offset, value)
            struct.pack_into("<I", data, central + central_offset, value)
    return bytes(data)


def spy_inflation(monkeypatch):
    factory = zipfile._get_decompressor
    calls = []

    class Spy:
        def __init__(self, decoder):
            self.decoder = decoder

        def __getattr__(self, name):
            return getattr(self.decoder, name)

        def decompress(self, data, max_length=0):
            assert 0 < max_length <= hwpx.MAX_ENTRY_BYTES + 1
            result = self.decoder.decompress(data, max_length)
            calls.append({"max_length": max_length, "produced": len(result)})
            return result

        def flush(self, *args):
            pytest.fail("HWPX must not call an unbounded decoder flush.")

    monkeypatch.setattr(zipfile, "_get_decompressor", lambda method: Spy(factory(method))
                        if method == zipfile.ZIP_DEFLATED else factory(method))
    return calls


@pytest.mark.parametrize("actual_size", [512, 65536])
def test_forged_file_size_and_prefix_crc_cannot_hide_inflation(monkeypatch, actual_size):
    payload = b"x" * actual_size
    content = recompress(make_hwpx(replace={"Contents/section0.xml": payload}))
    content = forge_member(content, "Contents/section0.xml", size=100, crc=zlib.crc32(payload[:100]))
    calls = spy_inflation(monkeypatch)
    with pytest.raises(DocumentParseError, match="exceeds declared size"):
        hwpx.parse_hwpx(content)
    assert calls and max(row["produced"] for row in calls) <= 4096
    # The hostile member itself receives at most 101 bytes of output, even
    # though CPython's unwrapped decoder would request at least 4096 bytes.
    assert {"max_length": 101, "produced": 101} in calls


def test_forged_mimetype_limits_detection_to_marker_plus_one(monkeypatch):
    marker = b"application/hwp+zip"
    content = recompress(make_hwpx(replace={"mimetype": marker + b"x" * 65536}))
    content = forge_member(content, "mimetype", size=len(marker), crc=zlib.crc32(marker))
    calls = spy_inflation(monkeypatch)
    assert hwpx.is_hwpx(content) is False
    with pytest.raises(DocumentParseError, match="exceeds declared size"):
        hwpx.parse_hwpx(content)
    assert calls and all(row["max_length"] == len(marker) + 1 for row in calls)


def test_all_product_member_reads_have_explicit_positive_bounds(monkeypatch):
    content = recompress(make_hwpx())
    original_read = zipfile.ZipExtFile.read
    sizes = []

    def bounded(self, n=-1):
        assert 0 < n <= hwpx.MAX_ENTRY_BYTES + 1
        sizes.append(n)
        return original_read(self, n)

    def forbid_read(*args, **kwargs):
        pytest.fail("ZipFile.read bypasses HWPX read budgets.")

    monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded)
    monkeypatch.setattr(zipfile.ZipFile, "read", forbid_read)
    calls = spy_inflation(monkeypatch)
    assert hwpx.is_hwpx(content)
    assert hwpx.parse_hwpx(content)["engine"] == "hwpx"
    assert sizes and calls


def test_repeated_prefix_reads_charge_the_actual_or_conservative_work(monkeypatch):
    content = make_hwpx(extra={"asset": b"a" * 3000})
    monkeypatch.setattr(hwpx, "MAX_EXPANDED_BYTES", 4500)
    with zipfile.ZipFile(BytesIO(content)) as archive:
        reader = hwpx._Reader(archive)
        assert reader.read("asset", prefix=1) == b"a"
        assert reader.charged_bytes == 3000 and reader.returned_bytes == 1
        with pytest.raises(DocumentParseError, match="cumulative"):
            reader.read("asset", prefix=1)


def test_compressed_repeated_reads_charge_actual_inflation(monkeypatch):
    content = recompress(make_hwpx(extra={"asset": bytes(range(200)) * 15}))
    monkeypatch.setattr(hwpx, "MAX_EXPANDED_BYTES", 4500)
    with zipfile.ZipFile(BytesIO(content)) as archive:
        reader = hwpx._Reader(archive)
        assert reader.read("asset") == bytes(range(200)) * 15
        assert reader.charged_bytes == 3000
        with pytest.raises(DocumentParseError, match="cumulative"):
            reader.read("asset")


@pytest.mark.parametrize("change", ["crc", "stored_size", "truncated_deflate", "invalid_deflate"])
def test_corrupt_member_crc_size_and_decoder_errors_are_rejected(change):
    content = make_hwpx() if change == "stored_size" else recompress(make_hwpx())
    with zipfile.ZipFile(BytesIO(content)) as archive:
        info = archive.getinfo("Contents/section0.xml")
    if change == "crc":
        content = forge_member(content, info.filename, crc=info.CRC ^ 1)
    elif change == "stored_size":
        content = forge_member(content, info.filename, size=100)
    elif change == "truncated_deflate":
        content = forge_member(content, info.filename, compressed=info.compress_size - 2)
    else:
        data = bytearray(content)
        filename, extra = struct.unpack_from("<2H", data, info.header_offset + 26)
        at = info.header_offset + 30 + filename + extra
        data[at:at + 3] = b"\xff\xff\xff"
        content = bytes(data)
    with pytest.raises(DocumentParseError):
        hwpx.parse_hwpx(content)


@pytest.mark.parametrize("field,value", [("count", 2001), ("size", 2 * 1024 * 1024 + 1),
                                        ("offset", 0xFFFFFFFE), ("disk", 1)])
def test_eocd_caps_and_bounds_run_before_zipfile_allocation(monkeypatch, field, value):
    content = bytearray(make_hwpx())
    end = content.rfind(b"PK\x05\x06")
    if field == "count":
        struct.pack_into("<2H", content, end + 8, value, value)
    elif field == "size":
        struct.pack_into("<I", content, end + 12, value)
    elif field == "offset":
        struct.pack_into("<I", content, end + 16, value)
    else:
        struct.pack_into("<H", content, end + 4, value)
    content = bytes(content)
    monkeypatch.setattr(hwpx, "ZipFile", lambda *args, **kwargs: pytest.fail("unsafe metadata reached ZipFile"))
    assert not hwpx.is_hwpx(content)
    assert not hwpx.is_hwpx(content, "application/hwp+zip")
    with pytest.raises(DocumentParseError):
        hwpx.parse_hwpx(content)


def test_actual_directory_count_is_bounded_even_when_eocd_count_is_forged(monkeypatch):
    content = bytearray(make_hwpx(extra={f"asset-{n}": b"" for n in range(2000)}))
    end = content.rfind(b"PK\x05\x06")
    struct.pack_into("<2H", content, end + 8, 1, 1)
    monkeypatch.setattr(hwpx, "ZipFile", lambda *args, **kwargs: pytest.fail("too many records reached ZipFile"))
    with pytest.raises(DocumentParseError, match="actual central directory"):
        hwpx.parse_hwpx(bytes(content))


def zip64_end(content, extensible=b""):
    end = content.rfind(b"PK\x05\x06")
    _, _, _, _, count, size, offset, _ = struct.unpack_from("<4s4H2IH", content, end)
    record = struct.pack("<4sQ2H2I4Q", b"PK\x06\x06", 44 + len(extensible), 45, 45, 0, 0, count, count, size, offset)
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, end, 1)
    eocd = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 65535, 65535, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return content[:end] + record + extensible + locator + eocd


@pytest.mark.parametrize("end64,member64,prefix", [(False, True, b""), (True, False, b""),
                                                   (True, True, b""), (True, True, b"prefix")])
def test_small_single_disk_zip64_still_parses_within_fixed_caps(end64, member64, prefix):
    content = recompress(make_hwpx(), force_zip64=member64)
    if end64:
        content = zip64_end(content)
    content = prefix + content
    assert hwpx.is_hwpx(content)
    assert hwpx.parse_hwpx(content)["engine"] == "hwpx"


def test_bounded_zip64_extensible_data_remains_supported():
    content = zip64_end(recompress(make_hwpx()), extensible=b"x" * 128)
    assert hwpx.parse_hwpx(content)["engine"] == "hwpx"


def test_zip64_private_view_only_changes_end_record_and_preserves_original():
    classic_source = recompress(make_hwpx())
    content = zip64_end(classic_source, extensible=b"x" * 128)
    original_sha = sha256(content).hexdigest()
    record_at = content.index(b"PK\x06\x06")
    locator_at = content.index(b"PK\x06\x07")
    view = hwpx._zip_metadata(content)
    assert len(content) == len(view) + 128
    assert content[:record_at] == view[:record_at]
    assert struct.unpack_from("<Q", view, record_at + 4)[0] == 44
    assert content[record_at + 12:record_at + 56] == view[record_at + 12:record_at + 56]
    assert content[locator_at:] == view[record_at + 56:]
    assert hwpx._zip_metadata(view) is view
    # Compare the same member/central bytes in a classic container: the raw
    # extensible container itself is what older ZipFile cannot open.
    with zipfile.ZipFile(BytesIO(classic_source)) as source, zipfile.ZipFile(BytesIO(view)) as normalized:
        assert source.namelist() == normalized.namelist()
        for name in source.namelist():
            left, right = source.getinfo(name), normalized.getinfo(name)
            assert (left.header_offset, left.file_size, left.compress_size, left.CRC) == (
                right.header_offset, right.file_size, right.compress_size, right.CRC)
    assert hwpx.parse_hwpx(content)["engine"] == "hwpx"
    assert sha256(content).hexdigest() == original_sha


@pytest.mark.parametrize("variant", ["classic", "force_member", "fixed_zip64_end"])
def test_zip_without_extensible_data_reuses_original_bytes(variant):
    content = make_hwpx()
    if variant == "force_member":
        content = recompress(content, force_zip64=True)
    elif variant == "fixed_zip64_end":
        content = zip64_end(recompress(content))
    assert hwpx._zip_metadata(content) is content


def test_parser_and_sniffer_pass_only_the_validated_view_to_zipfile(monkeypatch):
    content = zip64_end(recompress(make_hwpx()), extensible=b"x" * 128)
    record_at = content.index(b"PK\x06\x06")
    seen = []
    real_zip = hwpx.ZipFile

    def old_style_constructor(stream):
        view = stream.getvalue()
        assert len(view) == len(content) - 128
        assert struct.unpack_from("<Q", view, record_at + 4)[0] == 44
        assert view[:record_at] == content[:record_at]
        seen.append(view)
        return real_zip(stream)

    monkeypatch.setattr(hwpx, "ZipFile", old_style_constructor)
    assert hwpx.is_hwpx(content)
    assert hwpx.parse_hwpx(content)["engine"] == "hwpx"
    assert len(seen) == 2


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_non_hwpx_compression_is_rejected_before_decoder_allocation(monkeypatch, compression):
    content = BytesIO(make_hwpx())
    with zipfile.ZipFile(content, "a") as archive:
        archive.writestr("unusual-codec", b"small", compress_type=compression)
    factory = zipfile._get_decompressor

    def guarded(method):
        assert method != compression, "unsupported decoder was allocated"
        return factory(method)

    monkeypatch.setattr(zipfile, "_get_decompressor", guarded)
    with pytest.raises(DocumentParseError, match="compression_unsupported"):
        hwpx.parse_hwpx(content.getvalue())


@pytest.mark.parametrize("mutation", ["large_count", "record_size", "multiple_disks", "missing_record"])
def test_zip64_advertised_caps_and_record_bounds_precede_zipfile(monkeypatch, mutation):
    content = bytearray(zip64_end(make_hwpx()))
    at = content.index(b"PK\x06\x06")
    if mutation == "large_count":
        struct.pack_into("<2Q", content, at + 24, 2001, 2001)
    elif mutation == "record_size":
        struct.pack_into("<Q", content, at + 4, 0xFFFFFFFFFFFFFFFF)
    elif mutation == "multiple_disks":
        struct.pack_into("<I", content, at + 16, 1)
    else:
        content[at:at + 4] = b"bad!"
    monkeypatch.setattr(hwpx, "ZipFile", lambda *args, **kwargs: pytest.fail("invalid ZIP64 reached ZipFile"))
    with pytest.raises(DocumentParseError):
        hwpx.parse_hwpx(bytes(content))
