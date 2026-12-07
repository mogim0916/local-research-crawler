"""Collect public sibling CA policy files required by the build interpreter."""
from __future__ import annotations

import ast
import base64
import hashlib
from pathlib import Path
import platform
import re
import ssl
import stat

_MAX_POLICY_BYTES = 1024 * 1024
_PEM = re.compile(rb"-----BEGIN ((?:TRUSTED )?CERTIFICATE)-----\s*"
                  rb"([A-Za-z0-9+/=\r\n]+)-----END \1-----")


def collect_runtime_ssl_policy(ssl_file: Path) -> dict:
    """Resolve only literal basename cafile references beside ssl.py; never eval."""
    ssl_file = Path(ssl_file)
    source = ssl_file.read_bytes()
    names = set()
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "load_verify_locations"):
            continue
        for keyword in node.keywords:
            value = keyword.value
            if (keyword.arg != "cafile" or not isinstance(value, ast.Call)
                    or ast.unparse(value.func) != "os.path.join" or len(value.args) != 2
                    or ast.unparse(value.args[0]) != "os.path.dirname(__file__)"):
                continue
            name = value.args[1]
            if (not isinstance(name, ast.Constant) or not isinstance(name.value, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.pem", name.value)):
                raise ValueError("Unsupported sibling TLS certificate policy reference")
            names.add(name.value)
    policies = []
    for name in sorted(names):
        path = ssl_file.parent / name
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or path.is_symlink()
                    or getattr(info, "st_file_attributes", 0) & 0x400
                    or not 0 < info.st_size <= _MAX_POLICY_BYTES):
                raise ValueError("Invalid public TLS certificate policy resource")
            payload = path.read_bytes()
        except OSError:
            raise ValueError("Required public TLS certificate policy resource is missing") from None
        blocks = list(_PEM.finditer(payload))
        if not blocks or _PEM.sub(b"", payload).strip():
            raise ValueError("TLS policy resource must contain public certificates only")
        for block in blocks:
            base64.b64decode(re.sub(rb"\s", b"", block[2]), validate=True)
        # OpenSSL also validates certificate syntax, including trusted-CA AUX data.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(path))
        policies.append({"filename": name, "source_path": str(path), "bytes": len(payload),
                         "sha256": hashlib.sha256(payload).hexdigest()})
    return {"python_version": platform.python_version(),
            "ssl_source_sha256": hashlib.sha256(source).hexdigest(), "policies": policies}
