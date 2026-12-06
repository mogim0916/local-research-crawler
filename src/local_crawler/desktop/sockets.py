"""Reserve sockets before uvicorn starts; Windows binds are exclusive."""
from __future__ import annotations

import socket
import sys


def reserve_socket(port: int, host: str = "127.0.0.1") -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # POSIX requires reuse on both the old and new listener to restart
            # immediately after server-closed keep-alive connections enter TIME_WAIT.
            # This does not allow another active listener on the same address.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # No SO_REUSEPORT or Windows SO_REUSEADDR: never share a listening port.
        sock.bind((host, port))
        sock.listen(128)
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise
