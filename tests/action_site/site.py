"""Synthetic action pages. Use `with Site() as site`, then open site.url + a scenario path."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from urllib.parse import urlsplit

MAIN = "exhibit.test"
OTHER = "checkout.test"


@dataclass(frozen=True)
class Request:
    method: str
    host: str
    path: str
    body: bytes


def page(body, script="", *, title="전시 안내", lang="ko"):
    return f"""<!doctype html><html lang="{lang}"><meta charset="utf-8">
<title>{title}</title><link rel="icon" href="data:,">
<style>
body {{font:20px sans-serif; margin:32px}} button,input,select {{font:inherit; padding:6px}}
#veil {{position:fixed; inset:0; z-index:5; background:white; padding:120px}}
#result {{display:block; margin:16px 0}}
</style><body><main><h1>{title}</h1>{body}<output id="result"></output></main>
<script>
const $ = id => document.getElementById(id);
function show(text) {{ $('result').textContent = text; }}
{script}
</script></body></html>"""


def english(body, script=""):
    return page(body, script, title="Exhibition guide", lang="en")


def button(label, code, name="go"):
    return f'<button id="{name}" onclick="{escape(code, quote=True)}">{label}</button>'


def stage(label, change, item=None, extra=""):
    return page(button(label, change, "start") +
                (item or button("상세 보기", "show('상세 도착')")) + extra)


def frame(body):
    return page(body, "function send(text) { top.document.getElementById('result').textContent = text; }")


def shadow(body):
    return frame('<div id="host"></div>' +
                 f"<script>document.getElementById('host').attachShadow({{mode:'open'}}).innerHTML=`{body}`</script>")


def pages(port):
    more = button("더 보기", "show('끝까지 읽음')")
    cover = '<div id="veil" hidden>공지' + button("확인", "$('veil').remove()", "dismiss") + "</div>"
    post = '<input name="topic" id="q"><button id="send">전송</button></form>'
    next_page = '<article id="story">첫 번째 쪽</article>' + button(
        "다음", "$('story').textContent='두 번째 쪽'; this.disabled=true")
    ticket = '<section id="ticket" style="width:320px;height:140px;background:#72c4d5">관람권 37</section>'
    return {
        "/more": page("<p>첫 번째 작품</p>" + more),
        "/feed": english('<div style="height:190vh">Scroll to continue</div>',
                         "addEventListener('scroll',()=>{if(scrollY>100) show('More stories')})"),
        "/tabs": page('<div role="tablist"><button id="news" role="tab">소식</button></div>'
                      '<section id="panel" role="tabpanel">소개 화면</section>',
                      "$('news').onclick=()=>$('panel').textContent='여름 소식'"),
        "/fold": page("""<details ontoggle="if(this.open)show('저녁 여덟 시까지')"><summary>관람 시간</summary></details>"""),
        "/paging": page(next_page),
        "/later": stage("준비", "setTimeout(()=>$('go').hidden=false,750)", more.replace("<button", "<button hidden")),
        "/append": english(button("Next", "$('result').append(' Volume ' + ++volume)"), "let volume = 1"),
        "/list": page('<div id="list" style="overflow:auto;height:180px"><div style="height:1000px">'
                      '목록 시작</div></div>', "$('list').onscroll=()=>{if($('list').scrollTop>0)show('작품 더 불러옴')}"),
        "/async": english(button("Load", "fetch('/slice').then(r=>r.text()).then(show)")),
        "/deep": page('<div style="height:220vh">아래에 더 있습니다</div>' + more),
        "/return": english('<div style="height:240vh">Go down and back up</div>',
                           """let last=0; onscroll=()=>{if(scrollY<last) show('Back up'); last=scrollY}"""),
        "/chain": stage("작품", "$('go').disabled=false", more.replace("<button", "<button disabled")),
        "/search": page('<form action="/results"><input id="q" name="q"><button>검색</button></form>'),
        "/post": page('<form action="/receipt" method="post">' + post),
        "/receipt": page("전송 완료"),
        "/choose": page('<select id="region" onchange="show(this.value)"><option>지역</option>'
                        '<option value="coast">바닷가</option></select>'),
        "/check": english('<input id="box" type="checkbox" onchange="show(this.checked ? \'Subscribed\' : \'Off\')">'),
        "/keys": english('<input id="q" onkeydown="if(event.key===\'Escape\')show(\'Search cleared\')">'),
        "/editor": page('<div contenteditable="true" id="draft"> </div>' +
                        button("미리 보기", "show('초안 '+$('draft').textContent.trim())")),
        "/invalid": page('<form action="/results"><input type="email" required id="q" '
                         'oninvalid="show(\'메일 형식을 확인하세요\')"><button>확인</button></form>'),
        "/overlay": page(more + cover.replace(" hidden", "")),
        "/dialog": page(button("열기", "$('modal').showModal()") +
                        '<dialog id="modal">' + button("읽기", "$('modal').close();show('동의문 열람')", "read") +
                        "</dialog>"),
        "/alert": english(button("Read", "alert('Doors open');show('Alert closed')")),
        "/confirm": page(button("삭제", "show(confirm('지울까요?')?'삭제 선택':'취소 선택')")),
        "/prompt": english(button("Name", "show(prompt('Pick a name')===null?'No answer':'Answered')")),
        "/frame": page('<iframe src="/inside"></iframe>'),
        "/inside": frame(button("좌석", "send('안쪽 좌석')")),
        "/nested": page('<iframe src="/frame"></iframe>'),
        "/shadow": shadow(button("유리", "send('유리 공예')")),
        "/framed-shadow": page('<iframe src="/shadow"></iframe>'),
        "/shadow-input": shadow('<input id="q" oninput="send(this.value)">'),
        "/blank": english('<a id="go" target="_blank" href="/arrival">Details</a>'),
        "/window": english(button("Window", "window.open('/arrival','_blank')")),
        "/arrival": english("You arrived"),
        "/route": page(button("열기", "history.pushState({},'', '/exhibit/3');show('세 번째 전시')")),
        "/replace": english(button("Sort", "history.replaceState({},'', '?sort=date');show('Newest first')")),
        "/back": page(button("열기", "history.pushState({},'', '/inside-app');show('열린 화면')") +
                      button("뒤로", "history.back()", "back"), "onpopstate=()=>show('돌아온 화면')"),
        "/redraw": stage("다시 그리기", "$('go').replaceWith($('copy').content.cloneNode(true))",
                         button("예전 보기", "show('이전 내용')"), '<template id="copy">' + more + '</template>'),
        "/move": stage("이동", "$('go').style.cssText='display:block;margin-top:170vh'"),
        "/disable": stage("잠금", "$('go').disabled=true", extra=button("해제", "$('go').disabled=false", "unlock")),
        "/cover": stage("공지", "$('veil').hidden=false", extra=cover),
        "/remove": stage("접기", "holder=$('go');holder.remove()", extra=button("펴기", "this.after(holder)", "restore")),
        "/motion": stage("슬라이드", "$('go').animate([{transform:'translateX(0)'},{transform:'translateX(260px)'}],"
                         "{duration:950,fill:'forwards'})"),
        "/password": page('<input id="q" type="password" oninput="show(\'입력됨\')">'),
        "/otp": english('<input id="q" autocomplete="one-time-code" oninput="show(\'Entered\')">'),
        "/private": english(f'<a id="go" href="http://127.0.0.1:{port}/internal">Private page</a>'),
        "/internal": english("Local only"),
        "/robots": page('<a id="go" href="/excluded">목록</a>'),
        "/excluded": page("비공개 목록"),
        "/cross": page(f'<form action="http://{OTHER}:{port}/other" method="post">' + post),
        "/other": english("Other site received"),
        "/download": english('<a id="go" href="/export" download>Get file</a>'),
        "/chooser": page('<input type="file" id="go" onchange="show(\'선택됨\')">'),
        "/checkpoint": english('<a id="go" href="/guard">Continue</a>'),
        "/guard": page('<div id="challenge-form">사람인지 확인 중</div>', title="Just a moment"),
        "/math": english('<article data-count="7">Seven tickets</article>'),
        "/poster": page(ticket + '<div style="height:1600px;background:#f4ecdd">전시 포스터</div>'),
        "/print": page(ticket + more),
    }


class LocalServer:
    """HTTP/1.0 keeps each connection and body bounded to one request."""

    def __init__(self):
        self.lock = Lock()
        self.requests: list[Request] = []

    def __enter__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.site = self
        self.port = self.httpd.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def recorded(self):
        with self.lock:
            return tuple(self.requests)


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def respond(self):
        site = self.server.site
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send_error(400)
        if not 0 <= size <= 65536 or "Transfer-Encoding" in self.headers:
            return self.send_error(413)
        req = Request(self.command, self.headers.get("Host", ""), self.path, self.rfile.read(size))
        with site.lock:
            site.requests.append(req)
        status, content, headers = site.reply(req)
        data = content.encode()
        self.send_response(status)
        for key, value in {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                           "Content-Length": str(len(data)), **headers}.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except ConnectionError:
                pass  # A timed-out reader or a cancelled download closed first.

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = respond


class Site(LocalServer):
    def reply(self, req):
        path = urlsplit(req.path).path
        plain = {"Content-Type": "text/plain; charset=utf-8"}
        if path == "/robots.txt":
            return 200, "User-agent: *\nDisallow: /excluded\n", plain
        if path == "/slice":
            return 200, "New arrivals", plain
        if path == "/export":
            return 200, "Exhibition", {**plain, "Content-Disposition": "attachment; filename=guide.txt"}
        if path == "/results":
            return 200, page("검색 결과 " + escape(urlsplit(req.path).query)), {}
        html = pages(self.port).get(path)
        return (200, html, {}) if html else (404, "Missing", plain)
