"""Stdlib-only threaded HTTP server for the difficult-page fixtures.

Two origins are served from 127.0.0.1 on free ports, sharing one route table. Pages refer to each
other through placeholders, so the same source works on any port:

    {{A}}   http://site-a.test:<port a>     the main origin
    {{B}}   http://site-b.test:<port b>     another host (and port)
    {{A2}}  http://site-a.test:<port b>     same host as A, different port

The *.test names exist only in the clients that map them to 127.0.0.1 (see scripts/smoke_browser.py).
Every delay waits on the stop event and is capped, so stop() never hangs on a slow route.
"""

from __future__ import annotations

import base64
import hashlib
import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HOST_A, HOST_B = "site-a.test", "site-b.test"
ROBOTS_TXT = "User-agent: *\nDisallow: /private/\n"
MAX_DELAY_SECONDS = 30.0
MAX_POST_BYTES = 64 * 1024
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


@dataclass(frozen=True)
class Route:
    body: str | bytes = ""
    status: int = 200
    content_type: str = "text/html; charset=utf-8"
    encoding: str = "utf-8"          # how a str body is written; may disagree with content_type on purpose
    headers: Mapping[str, str] = field(default_factory=dict)
    delay: float = 0.0               # before the response starts
    stall: float = 0.0               # after half of the body, before the rest
    kind: str = "page"               # page | sse | websocket


class Site:
    """Context manager: `with Site(routes) as site: site.url("/x")`."""

    def __init__(self, routes: Mapping[str, Route]):
        self.routes = dict(routes)
        self.requests: deque[tuple[str, str, str]] = deque(maxlen=5000)  # (origin, method, path)
        self._stopped = threading.Event()
        self._servers: dict[str, ThreadingHTTPServer] = {}
        self._threads: list[threading.Thread] = []

    def __enter__(self) -> Site:
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.stop()

    def start(self) -> None:
        if self._servers:
            raise RuntimeError("The site is already running.")
        self._stopped.clear()
        try:
            for name in ("a", "b"):
                server = _Server(("127.0.0.1", 0), _Handler)
                server.site, server.origin_name = self, name
                self._servers[name] = server
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                          daemon=True, name=f"render-site-{name}")
                thread.start()
                self._threads.append(thread)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        self._stopped.set()  # releases delayed, stalled and streaming handlers
        servers, self._servers = self._servers, {}
        threads, self._threads = self._threads, []
        for server, thread in zip(servers.values(), threads):
            server.shutdown()
            thread.join(5)
        for server in servers.values():
            server.server_close()

    @property
    def ports(self) -> dict[str, int]:
        return {name: server.server_address[1] for name, server in self._servers.items()}

    @property
    def origins(self) -> dict[str, str]:
        ports = self.ports
        return {"A": f"http://{HOST_A}:{ports['a']}", "B": f"http://{HOST_B}:{ports['b']}",
                "A2": f"http://{HOST_A}:{ports['b']}"}

    def url(self, path: str, origin: str = "a") -> str:
        """The fixture-hostname URL the product should be asked to read."""
        return self.origins[origin.upper()] + path

    def local_url(self, path: str, origin: str = "a") -> str:
        """The same resource by address, for clients that cannot map host names."""
        return f"http://127.0.0.1:{self.ports[origin]}{path}"

    def wait(self, seconds: float) -> bool:
        """Interruptible bounded sleep; True when the site is stopping."""
        return self._stopped.wait(min(max(seconds, 0.0), MAX_DELAY_SECONDS))

    def render(self, route: Route) -> bytes:
        if isinstance(route.body, bytes):
            return route.body
        text = route.body
        if "{{" in text:
            for name, origin in self.origins.items():
                text = text.replace("{{" + name + "}}", origin)
        return text.encode(route.encoding)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 64
    site: Site
    origin_name: str

    def handle_error(self, request, client_address):
        pass  # clients that give up on slow routes are expected


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 10  # an idle or half-sent request cannot hold a thread for ever

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self._serve(send_body=True)

    def do_HEAD(self):
        self._serve(send_body=False)

    def do_POST(self):
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_POST_BYTES:
            self.send_error(413)
            return
        self.rfile.read(length)
        self._serve(send_body=True)

    def _serve(self, *, send_body: bool) -> None:
        site = self.server.site
        path = urlsplit(self.path).path
        site.requests.append((self.server.origin_name, self.command, self.path))
        route = site.routes.get(self.path) or site.routes.get(path)
        if route is None:
            if path == "/robots.txt":
                route = Route(ROBOTS_TXT, content_type="text/plain; charset=utf-8")
            else:
                route = Route("<!doctype html><title>404</title><p>Not found</p>", status=404)
        if route.delay and site.wait(route.delay):
            return
        try:
            if route.kind == "websocket":
                self._websocket(site)
            elif route.kind == "sse":
                self._events(site, route)
            else:
                self._page(site, route, send_body)
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass

    def _page(self, site: Site, route: Route, send_body: bool) -> None:
        body = site.render(route)
        self.send_response(route.status)
        headers = {"Content-Type": route.content_type, "Cache-Control": "no-store", **route.headers}
        for name, value in headers.items():
            if value:
                for origin_name, origin in site.origins.items():
                    value = value.replace("{{" + origin_name + "}}", origin)
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not send_body:
            return
        if route.stall:
            self.wfile.write(body[:len(body) // 2])
            self.wfile.flush()
            if site.wait(route.stall):
                return
            body = body[len(body) // 2:]
        self.wfile.write(body)

    def _events(self, site: Site, route: Route) -> None:
        """One event per line of the body, then keep the stream open (bounded)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        for line in site.render(route).split(b"\n"):
            self.wfile.write(b"data: " + line + b"\n\n")
            self.wfile.flush()
            if site.wait(0.1):
                return
        site.wait(MAX_DELAY_SECONDS)

    def _websocket(self, site: Site) -> None:
        key = self.headers.get("sec-websocket-key")
        if not key:
            self.send_error(400)
            return
        accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        self.protocol_version = "HTTP/1.1"
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        message = "socket connected".encode("utf-8")
        self.wfile.write(bytes([0x81, len(message)]) + message)
        self.wfile.flush()
        site.wait(MAX_DELAY_SECONDS)
        self.close_connection = True
