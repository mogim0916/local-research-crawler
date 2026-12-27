"""Scripted loopback fixture. Read site.url + "/watch" once per observation.

with MonitorSite(["content", "noise", "404", "content:새 일정", "503", "gone"]) as site:
    ...
An exhausted script keeps the last good content. Only "gone" persists as a 404.
"""

from html import escape
from threading import Event

from action_site.site import LocalServer


class MonitorSite(LocalServer):
    def __init__(self, script, *, slow_seconds=2.0):
        super().__init__()
        self.script = tuple(script)
        states = {"content", "noise", "404", "gone", "503", "slow", "challenge", "login"}
        if any(s not in states and not s.startswith("content:") for s in self.script):
            raise ValueError("Unknown monitor state")
        if "gone" in self.script[:-1] or not 0 <= slow_seconds <= 30:
            raise ValueError("Use a terminal gone and a delay of 0..30 seconds")
        self.delay = slow_seconds
        self.stop = Event()
        self.visits = 0
        self.text = "관측 수업은 금요일 오후에 열립니다."
        self.views = 30

    def __exit__(self, *exc):
        self.stop.set()
        super().__exit__(*exc)

    def reply(self, req):
        if req.path == "/robots.txt":
            return 200, "User-agent: *\nAllow: /\n", {"Content-Type": "text/plain"}
        if req.path == "/login":
            return 200, '<title>Sign in</title><form>로그인<input type="password"></form>', {}
        if req.path != "/watch" or req.method not in {"GET", "HEAD"}:
            return 404, "Missing", {}
        with self.lock:
            step = self.script[self.visits] if self.visits < len(self.script) else "content"
            if step != "gone" and req.method == "GET":
                self.visits += 1
                if step.startswith("content:"):
                    self.text = step.partition(":")[2]
                if step == "noise":
                    self.views += 7
            text, views = self.text, self.views
        if step in {"404", "gone"}:
            return 404, "Missing", {}
        if step == "503":
            return 503, "Temporarily unavailable", {}
        if step == "login":
            return 302, "", {"Location": "/login"}
        if step == "challenge":
            return 200, '<title>Checking your browser</title><div id="challenge-form">잠시 기다려 주세요</div>', {}
        if step == "slow":
            self.stop.wait(self.delay)
        return 200, (f"<title>관측 교실</title><article><h1>수업 공지</h1><p>{escape(text)}</p>"
                     f"<p>준비물과 장소는 수업 안내문에서 확인하세요.</p><footer>조회 {views}</footer></article>"), {}
