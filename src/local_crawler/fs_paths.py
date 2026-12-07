"""Filesystem spelling for already validated or internally derived paths."""
from __future__ import annotations

import os
from pathlib import Path


def path_for_io(path: Path) -> Path:
    """Enable long Windows local-drive I/O without changing public paths.

    This does not validate or resolve paths. UNC, relative and already extended
    paths retain their existing spelling and behavior.
    """
    path = Path(path)
    if (os.name == "nt" and len(path.drive) == 2 and path.drive[0].isascii()
            and path.drive[0].isalpha() and path.drive[1] == ":" and path.root):
        return Path("\\\\?\\" + str(path))
    return path
