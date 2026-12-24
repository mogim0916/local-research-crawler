"""An in-process cache that is bounded by entries and by approximate bytes."""

from __future__ import annotations

from collections import OrderedDict

from .doc_sections import Section


def _approx_bytes(value) -> int:
    total = 0
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            total += len(item) + 2
        elif isinstance(item, bytes):
            total += len(item) + 3
        elif isinstance(item, dict):
            total += 4
            for k, v in item.items():
                total += (len(k) + 4) if isinstance(k, str) else 16
                if isinstance(v, (str, bytes, dict, list, tuple, Section)):
                    stack.append(v)
                else:
                    total += 16
        elif isinstance(item, (list, tuple)):
            total += 4
            for v in item:
                if isinstance(v, (str, bytes, dict, list, tuple, Section)):
                    stack.append(v)
                else:
                    total += 16
        elif isinstance(item, Section):
            total += 64 + len(item.index_text)
            for h in item.heading_path:
                total += len(h) + 4
        else:
            total += 16
    return total


class SizedCache(OrderedDict):
    def __init__(self):
        super().__init__()
        self._sizes: dict = {}
        self.total_bytes = 0

    def __setitem__(self, key, value):
        if key in self._sizes:
            self.total_bytes -= self._sizes[key]
        size = _approx_bytes(value)
        self._sizes[key] = size
        self.total_bytes += size
        super().__setitem__(key, value)

    def __delitem__(self, key):
        super().__delitem__(key)
        self.total_bytes -= self._sizes.pop(key, 0)

    def pop(self, key, *args):
        had = key in self
        value = super().pop(key, *args)
        if had:
            self.total_bytes -= self._sizes.pop(key, 0)
        return value

    def popitem(self, last=True):
        key, value = super().popitem(last=last)
        self.total_bytes -= self._sizes.pop(key, 0)
        return key, value

    def setdefault(self, key, default=None):
        if key in self:
            return self[key]
        self[key] = default
        return default

    def update(self, *args, **kwargs):
        for k, v in dict(*args, **kwargs).items():
            self[k] = v

    def clear(self):
        super().clear()
        self._sizes.clear()
        self.total_bytes = 0

    def put(self, key, value, maximum, *, bytes_limit=16 * 1024 * 1024):
        self[key] = value
        self.move_to_end(key)
        while len(self) > maximum or self.total_bytes > bytes_limit:
            self.popitem(last=False)
