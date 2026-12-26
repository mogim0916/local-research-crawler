"""Regression and invariant tests for performance optimizations (WP1-WP6)."""
from __future__ import annotations

import hashlib
import secrets
import shutil
import subprocess
import unicodedata
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from local_crawler import ranking, response_projection, server
from local_crawler.config import Settings
from local_crawler.corpus_review_overlay import attach_reviewed_extraction_findings
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.session import Sessions
from local_crawler.desktop.ui_app import create_ui_app
from local_crawler.devdocs import DevDocs
from local_crawler.doc_cache import SizedCache
from local_crawler.query_intent import (
    PreparedText,
    build_query_plan,
    evaluate_document_alignment,
    matched_query_terms,
    positive_index_text,
    section_alignment,
)
from local_crawler.review_registry import _evidence, annotate_reviewed_page


def _reference_fold(text: str) -> str:
    out = []
    for char in unicodedata.normalize("NFKC", text).casefold():
        code = ord(char)
        if code < 0x250 or 0x1E00 <= code <= 0x1EFF:
            decomposed = unicodedata.normalize("NFD", char)
            char = "".join(c for c in decomposed if not unicodedata.combining(c))
        out.append(char)
    return "".join(out)


def test_ranking_fold_matches_reference_across_scripts_and_nfkc():
    samples = [
        "",
        "Pure ASCII Mixed Case 12345!@#",
        "Café résumé naïve über Straße façade ḉ",
        "한국어 형태소 분석과 신경망 최적화",
        "日本語テストと漢字表記 ｶﾀｶﾅ ① ² ﬁ ﬂ",
        "Mixed ASCII + é + ü + ß + ḉ + 한글 + 東京 + 2026",
        unicodedata.normalize("NFD", "Café résumé 한국어 ḉ"),
    ]
    for sample in samples:
        assert ranking.fold(sample) == _reference_fold(sample)


def test_response_projection_incremental_sizing_matches_exact_json_bytes():
    page = {
        "url": "https://example.test/paper",
        "final_url": "https://example.test/final",
        "title": 'Title with 한글 😀 and escapes \n\t\\"',
        "engine": "pypdf",
        "markdown": ("한글 😀 \\\"body\\\"\n" * 600),
        "warnings": [
            'Short warning with 한글 and "quotes"',
            "😀" * 50,
            *[f"Warning {i} \n\\ item " + ("x" * 60) for i in range(25)],
        ],
        "quality": {
            "body_usable": True,
            "status": "extracted",
            "body_usable_reasons": ["ok", '이유"1"'],
            **{f"metric_{i}_한글": f"val_{i}_😀" for i in range(40)},
        },
        **{f"custom/field~{i}": {"nested": "값" * 20, "emoji": "🚀"} for i in range(80)},
    }
    res = response_projection.project_archive_response(page, offset=0, max_chars=12_000)
    assert response_projection._size(res) <= response_projection.ARCHIVE_RESPONSE_MAX_BYTES

    header = response_projection._body_header(page)
    assert response_projection._size(header) <= response_projection._HEAD_BYTES
    assert header["metadata_fields"]
    # Verify exact boundary: adding the next omitted path would have exceeded _HEAD_BYTES
    if header["metadata_fields_truncated"]:
        omitted_paths = [
            f"/{response_projection._pointer_token(k)}"
            for k in page
            if k not in header and k != "markdown"
        ]
        partial_quality = [
            f"/quality/{response_projection._pointer_token(k)}"
            for k, v in page["quality"].items()
            if k not in header["quality"] or header["quality"][k] != v
        ]
        all_paths = list(dict.fromkeys((*partial_quality, *(["/warnings"] if header["warnings"] != page["warnings"] else []), *omitted_paths)))
        next_path = all_paths[len(header["metadata_fields"])]
        over = dict(header, metadata_fields=[*header["metadata_fields"], next_path])
        assert response_projection._size(over) > response_projection._HEAD_BYTES

    # Verify _put_if_fits_sized matches _size(target | {k: v}) byte-for-byte
    target = {}
    cur = 2
    for key, val in [("a", "hello"), ("한글😀", 'escaped"\n\\'), ("num", 12345), ("a", "replaced_longer")]:
        new_cur = response_projection._put_if_fits_sized(target, key, val, 1024, cur)
        assert new_cur == response_projection._size(target)
        cur = new_cur


def test_review_registry_indexed_lookup_and_monkeypatch_compatibility(monkeypatch):
    evidence = _evidence()
    decision = evidence["decisions"][0]
    hit_url = decision["evidence"]["source_url"]

    miss_page = {"url": "https://unreviewed.example.test/doc", "markdown": "Unreviewed text"}
    assert annotate_reviewed_page(miss_page) == attach_reviewed_extraction_findings(miss_page, evidence)

    hit_fake_md = {"url": hit_url, "markdown": "Different markdown bytes"}
    assert annotate_reviewed_page(hit_fake_md) == attach_reviewed_extraction_findings(hit_fake_md, evidence)

    # Monkeypatching _evidence must still bypass or override the cached packaged index
    custom_url = "https://monkeypatched.example.test/article"
    custom_md = "Monkeypatched body text"
    custom_decision = {
        "capture_id": "cap-monkey",
        "decision": "annotate_extraction",
        "applies_to": "extraction_revision",
        "reason": "Monkeypatched warning",
        "evidence": {"source_url": custom_url},
        "markdown_sha256": hashlib.sha256(custom_md.encode("utf-8")).hexdigest(),
    }
    monkeypatch.setattr("local_crawler.review_registry._evidence", lambda: {"decisions": [custom_decision]})
    annotated = annotate_reviewed_page({"url": custom_url, "markdown": custom_md})
    assert custom_decision["reason"] in annotated["warnings"]
    assert annotated["quality"]["reviewed_extraction_findings"] == [custom_decision]


def test_devdocs_sized_cache_tracks_bytes_and_evicts_correctly():
    cache = SizedCache()
    cache["a"] = "x" * 100
    assert cache.total_bytes > 100
    cache["a"] = "y" * 200
    assert cache.total_bytes > 200
    cache["b"] = {"nested": ["z" * 50, 123]}
    before_del = cache.total_bytes
    del cache["a"]
    assert cache.total_bytes < before_del
    popped = cache.pop("b")
    assert popped == {"nested": ["z" * 50, 123]}
    assert cache.total_bytes == 0

    docs = DevDocs(None, registry=[])
    chunk = "A" * 5000
    for i in range(10):
        docs._pages.put(f"u{i}", (float(i), {"markdown": chunk}), maximum=5, bytes_limit=12_000)
    assert len(docs._pages) <= 5
    assert docs._pages.total_bytes <= 12_000
    docs._pages.clear()
    assert docs._pages.total_bytes == 0 and len(docs._pages) == 0


def test_query_intent_shared_prepared_text_and_exclusion_early_exit():
    text = "# 사회 운동과 게임\n\n사회 운동은 시민 참여입니다. 트레이너는 제외합니다."
    view = PreparedText(text)
    plan_no_excl = build_query_plan("사회 운동", context="시민 참여")
    plan_excl = build_query_plan("사회 운동", context="시민 참여", exclude_terms=["트레이너"])

    for plan in (plan_no_excl, plan_excl):
        assert positive_index_text(text, plan) == positive_index_text(text, plan, view=view)
        assert matched_query_terms(text, plan) == matched_query_terms(text, plan, view=view)
        doc_align = evaluate_document_alignment({"title": "사회 운동", "markdown": text}, plan)
        assert section_alignment(text, ["사회 운동과 게임"], plan, doc_align) == section_alignment(
            text, ["사회 운동과 게임"], plan, doc_align, view=view
        )


def test_ui_app_static_asset_cache_invalidation_and_security_headers(tmp_path):
    assets = tmp_path / "static"
    assets.mkdir()
    (assets / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('v1');", encoding="utf-8")
    (assets / "app.css").write_text("body{color:#000}", encoding="utf-8")

    state = {
        "instance_id": "a" * 32,
        "project_fp": "b" * 64,
        "build_id": "c" * 64,
        "ui_port": 8766,
        "backend_mode": "owned_ephemeral",
    }
    app = create_ui_app(
        port=8766,
        state=state,
        control_key=secrets.token_bytes(32),
        sessions=Sessions(),
        proxy=None,
        get_status=lambda: {"status": "ready"},
        shutdown=lambda: None,
        assets_root=assets,
    )
    with TestClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 50000)) as client:
        r1 = client.get("/app.js")
        assert r1.status_code == 200 and r1.text == "console.log('v1');"
        assert r1.headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in r1.headers["content-security-policy"]
        assert r1.headers["referrer-policy"] == "no-referrer"

        (assets / "app.js").write_text("console.log('v2-updated');", encoding="utf-8")
        r2 = client.get("/app.js")
        assert r2.status_code == 200 and r2.text == "console.log('v2-updated');"
        assert r2.headers["cache-control"] == "no-store"


def test_desktop_app_js_render_seq_ignores_stale_async_responses(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for frontend stale-response test")
    script_path = Path(server.__file__).parent / "desktop/static/app.js"
    harness = tmp_path / "stale-seq.cjs"
    harness.write_text(
        r'''
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

class Element {
  constructor(tag="div") {
    this.tag = tag;
    this.children = [];
    this.value = "";
    this.checked = false;
    this.hidden = false;
    this.handlers = {};
    this.classList = { toggle() {} };
  }
  append(...children) { this.children.push(...children); }
  replaceChildren() { this.children = []; }
  addEventListener(event, fn) { this.handlers[event] = fn; }
  querySelectorAll() { return []; }
  setAttribute() {}
  focus() {}
  scrollIntoView() {}
}

const ids = {};
const el = id => ids[id] ??= new Element();
const resolvers = [];
const document = {
  getElementById: el,
  createElement: tag => new Element(tag),
  createTextNode: text => ({ textContent: text }),
  querySelectorAll: () => [],
};
const context = {
  document,
  URL,
  Blob,
  console,
  setTimeout,
  clearTimeout,
  location: { href: "http://127.0.0.1:8766/" },
  history: { replaceState() {} },
  sessionStorage: { getItem: () => "synthetic-session", setItem() {}, removeItem() {} },
  fetch: (url, opts) => {
    const body = JSON.parse(opts.body);
    if (url.endsWith("/status")) {
      return Promise.resolve({ ok: true, json: async () => ({ status: "ready", version: "0.4.0" }) });
    }
    return new Promise(resolve => {
      resolvers.push({ query: body.query, resolve });
    });
  },
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), context);

const flatten = e => [e, ...(e.children || []).flatMap(flatten)];

(async () => {
  const first = context.run("search_archive", { query: "slow-stale" });
  const second = context.run("search_archive", { query: "fast-fresh" });
  assert.equal(resolvers.length, 2);

  // Resolve the newer request first
  resolvers[1].resolve({
    ok: true,
    json: async () => ({ results: [{ title: "FRESH_RESULT", url: "https://ex.test/fresh" }] }),
  });
  await second;
  let text = flatten(el("results")).map(e => e.textContent || "").join("\n");
  assert.ok(text.includes("FRESH_RESULT"));

  // Resolve the slower stale request afterwards -> must NOT overwrite FRESH_RESULT
  resolvers[0].resolve({
    ok: true,
    json: async () => ({ results: [{ title: "STALE_RESULT", url: "https://ex.test/stale" }] }),
  });
  await first;
  text = flatten(el("results")).map(e => e.textContent || "").join("\n");
  assert.ok(text.includes("FRESH_RESULT"));
  assert.ok(!text.includes("STALE_RESULT"));

  // Now start a request and switch pane before it finishes -> stale response ignored
  const third = context.run("search_archive", { query: "before-tab-switch" });
  context.switchPane("docs");
  resolvers[2].resolve({
    ok: true,
    json: async () => ({ results: [{ title: "AFTER_SWITCH_STALE", url: "https://ex.test/s2" }] }),
  });
  await third;
  text = flatten(el("results")).map(e => e.textContent || "").join("\n");
  assert.ok(!text.includes("AFTER_SWITCH_STALE"));
  console.log("RENDER_SEQ_OK");
})();
''',
        encoding="utf-8",
    )
    res = subprocess.run(
        [node, str(harness), str(script_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "RENDER_SEQ_OK" in res.stdout


async def test_proxy_catches_unicode_escaped_secrets_without_json_dumps():
    secret = "sk-synthetic-secret-token-987654"
    escaped = "".join(f"\\u{ord(c):04x}" for c in secret)
    payload = f'{{"nested":{{"val":"{escaped}"}}}}'.encode("utf-8")

    def handler(_request):
        return httpx.Response(200, content=payload, headers={"Content-Type": "application/json"})

    proxy = OperationProxy(
        8765,
        "synthetic-bearer-token-at-least-32-chars",
        Redactor([secret]),
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(ProxyError, match="보호 대상"):
            await proxy.call("list_sources", {"topic": ""})
    finally:
        await proxy.aclose()


def test_server_to_thread_offloaded_routes_behind_bearer_auth(tmp_path):
    token = "synthetic-offload-bearer-token-32chars"
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", bearer_token=token)
    from local_crawler.service import CrawlerService

    class _NoNet:
        async def fetch(self, *_args, **_kwargs):
            raise AssertionError("offline")

        async def aclose(self):
            pass

    svc = CrawlerService(settings, fetcher=_NoNet())
    svc.archive.save({
        "url": "https://example.test/doc",
        "title": "Offloaded Archive Doc",
        "markdown": "# Offloaded Archive Doc\n\nContent for threaded route verification.",
        "engine": "markdown",
    })
    app = server.create_http_app(settings, svc)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.post("/api/archive/search", json={"query": "Offloaded"}).status_code == 401
        r_search = client.post("/api/archive/search", json={"query": "Offloaded"}, headers=headers)
        assert r_search.status_code == 200 and r_search.json()[0]["title"] == "Offloaded Archive Doc"

        r_read = client.post("/api/archive/read", json={"url": "https://example.test/doc"}, headers=headers)
        assert r_read.status_code == 200 and "Offloaded Archive Doc" in r_read.json()["markdown"]

        r_sources = client.post("/api/sources", json={"topic": "university", "limit": 5}, headers=headers)
        assert r_sources.status_code == 200 and r_sources.json()["sources"]

        r_outlets = client.post("/api/news/outlets", json={}, headers=headers)
        assert r_outlets.status_code == 200 and r_outlets.json()["outlets"]
