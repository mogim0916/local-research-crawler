from zipfile import ZipInfo

import pytest

from local_crawler.zip_safety import UnsafeZipError, validate_zip


class Package:
    def __init__(self, infos):
        self.infos = infos

    def infolist(self):
        return self.infos


def entry(name="file.xhtml", *, size=10, compressed=10, flags=0):
    info = ZipInfo(name)
    info.file_size, info.compress_size, info.flag_bits = size, compressed, flags
    return info


@pytest.mark.parametrize("infos,options", [
    ([entry(), entry("other")], {"max_entries": 1}),
    ([entry(size=33 * 1024 * 1024, compressed=1024 * 1024)], {}),
    ([entry("a", size=20), entry("b", size=20)], {"max_expanded_bytes": 30}),
    ([entry(size=201, compressed=1)], {}),
    ([entry(flags=1)], {}),
    ([entry("a\x00suffix")], {}),
    ([entry("x/./file.xhtml"), entry("x/file.xhtml")], {}),
])
def test_zip_limits_reject_before_any_member_is_read(infos, options):
    with pytest.raises(UnsafeZipError):
        validate_zip(Package(infos), **options)


def test_zip_boundary_values_are_allowed():
    assert validate_zip(Package([entry(size=200, compressed=1)])) == {"file.xhtml"}
