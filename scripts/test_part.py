"""Run one part of the test suite, so that several computers or processes can share it.

    python scripts/test_part.py 2/3 [pytest options]

The files are dealt out by size: every part gets about the same amount, and all parts together are the whole suite.
"""

from pathlib import Path
import re
import sys

import pytest

TESTS = Path(__file__).resolve().parents[1] / "tests"


def files_of(part: int, parts: int) -> list[Path]:
    shares: list[list[Path]] = [[] for _ in range(parts)]
    sizes = [0] * parts
    for path in sorted(TESTS.glob("test_*.py"), key=lambda path: (-path.stat().st_size, path.name)):
        smallest = sizes.index(min(sizes))
        shares[smallest].append(path)
        sizes[smallest] += path.stat().st_size
    return sorted(shares[part - 1])


if __name__ == "__main__":
    wanted = re.fullmatch(r"([1-9][0-9]?)/([1-9][0-9]?)", sys.argv[1] if len(sys.argv) > 1 else "")
    if wanted is None or int(wanted[1]) > int(wanted[2]):
        raise SystemExit(__doc__)
    raise SystemExit(pytest.main([*sys.argv[2:], *map(str, files_of(int(wanted[1]), int(wanted[2])))]))
