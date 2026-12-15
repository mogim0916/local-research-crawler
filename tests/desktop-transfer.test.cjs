// Pure JavaScript event-handler tests. This does not launch/control a browser.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

function setupContext() {
  const elements = new Map(), calls = [];
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      value: "", files: [], disabled: false, listeners: {}, textContent: "",
      addEventListener(name, handler) { this.listeners[name] = handler; },
    });
    return elements.get(id);
  }
  const context = vm.createContext({
    URL, TextDecoder,
    document: { getElementById: element },
    window: { location: { href: "http://127.0.0.1:12345/?b=synthetic-start-code" }, addEventListener() {} },
    history: { replaceState() {} },
    fetch: async (url, options) => {
      const body = JSON.parse(options.body);
      calls.push({ url, body, headers: options.headers });
      return { ok: true, json: async () => url.endsWith("/session") ? { session: "synthetic-session" } : { configured: true } };
    },
  });
  vm.runInContext(readFileSync("src/local_crawler/desktop/setup_static/app.js", "utf8"), context);
  return { element, calls };
}

test("the exported JSON filename can be submitted in the first-run screen", async () => {
  const { element, calls } = setupContext();
  await new Promise(resolve => setImmediate(resolve));
  const bytes = Buffer.from('{"synthetic":"encrypted-envelope-placeholder"}');
  element("activation-file").files = [{
    name: "crawler-connection.lrc-activation.json", size: bytes.length,
    arrayBuffer: async () => bytes,
  }];
  element("activation-password").value = "synthetic-transfer-password";
  await element("setup-form").listeners.submit({ preventDefault() {} });
  const imports = calls.filter(call => call.url === "/ui/api/connection_import");
  assert.equal(imports.length, 1);
  assert.equal(imports[0].headers["X-LRC-Session"], "synthetic-session");
  assert.equal(imports[0].body.activation, bytes.toString("utf8"));
  assert.equal(element("activation-password").value, "");
  assert.equal(element("activation-file").value, "");
  assert.match(element("message").textContent, /저장했습니다/);
});

test("oversized files never reach the import endpoint", async () => {
  const { element, calls } = setupContext();
  await new Promise(resolve => setImmediate(resolve));
  element("activation-file").files = [{ name: "large.json", size: 48 * 1024 + 1,
    arrayBuffer: async () => assert.fail("Oversized input should not be read") }];
  element("activation-password").value = "synthetic-transfer-password";
  await element("setup-form").listeners.submit({ preventDefault() {} });
  assert.equal(calls.filter(call => call.url === "/ui/api/connection_import").length, 0);
  assert.equal(element("activation-password").value, "");
  assert.match(element("message").textContent, /가져오지 못했습니다/);
});


function setupResearchContext() {
  const elements = new Map(), requests = [];
  function createElement(tag) {
    return {
      tag, children: [], textContent: "", value: "", hidden: false, listeners: {},
      append(...children) { this.children.push(...children); },
      replaceChildren() { this.children.length = 0; },
      addEventListener(event, handler) { this.listeners[event] = handler; },
      querySelectorAll() { return []; },
      setAttribute() {},
    };
  }
  function getElementById(id) {
    if (!elements.has(id)) elements.set(id, createElement("element"));
    return elements.get(id);
  }
  const context = vm.createContext({
    URL,
    location: { href: "http://127.0.0.1:12345/" },
    sessionStorage: { getItem: () => "synthetic-session" },
    document: { createElement, getElementById, createTextNode: text => ({textContent: text}), querySelectorAll: () => [] },
    fetch: async (url, options) => {
      requests.push({url, options});
      const response = url.endsWith("/status") ? {status: "ready", version: "test"} : {
        title: "Direct PDF", markdown: "Unchecked PDF text",
        extraction_status: "pdf_text_layer_unverified", quote_eligible: false,
      };
      return {ok: true, json: async () => response};
    },
  });
  vm.runInContext(readFileSync("src/local_crawler/desktop/static/app.js", "utf8"), context);
  function* descendants(parent) {
    for (const child of parent.children || []) {
      yield child;
      yield* descendants(child);
    }
  }
  return {render: context.render, results: () => [...descendants(getElementById("results"))], requests};
}

const pdfHold = "pdf_visual_fidelity_unverified";
const requestedPdf = "https://public.example.test/link";
const finalPdf = "https://public.example.test/download";

test("a zero-section PDF result reads the original requested window and links to the final source", async () => {
  const ui = setupResearchContext();
  ui.render({
    sections: [], status: "no_relevant_sections", warnings: [pdfHold],
    pages: [{url: requestedPdf, final_url: finalPdf, section_omission_reason: pdfHold,
      title: "<img src=x onerror=alert(1)>", read_document_hint: {url_or_path: requestedPdf, pages: "2-3"}}],
  }, "research_web");
  const shown = ui.results();
  assert.ok(shown.some(node => node.textContent === "PDF 원문 확인 안내"));
  assert.ok(shown.some(node => node.textContent === "<img src=x onerror=alert(1)>"));
  assert.ok(!shown.some(node => node.tag === "img" || node.className === "empty"));
  const link = shown.find(node => node.tag === "a");
  assert.equal(link.href, finalPdf);
  assert.equal(link.rel, "noopener noreferrer");
  await shown.find(node => node.textContent === "PDF 추출 텍스트 읽기").listeners.click();
  const request = ui.requests.at(-1);
  assert.equal(request.url, "/ui/api/parse_document");
  assert.equal(request.options.headers["X-LRC-Session"], "synthetic-session");
  assert.equal(request.options.credentials, "omit");
  assert.deepEqual(JSON.parse(request.options.body), {url_or_path: requestedPdf, pages: "2-3"});
  assert.ok(ui.results().some(node => node.textContent.includes("원본과 대조하지 않은 PDF 추출 텍스트")));
});

test("PDF hold keeps timeout visible and offers a direct action only for a confirmed fetched candidate", () => {
  const ui = setupResearchContext();
  ui.render({
    sections: [], status: "partial", warnings: [pdfHold],
    failed_urls: [{url: requestedPdf, status: "total_timeout", stage: "alignment"}],
    candidates: [
      {url: requestedPdf, fetched: true, snippet_omission_reason: pdfHold},
      {url: finalPdf, fetched: false, snippet_omission_reason: pdfHold},
    ],
  }, "research_web");
  const shown = ui.results();
  assert.ok(shown.some(node => node.textContent === "total_timeout"));
  assert.ok(!shown.some(node => node.className === "empty"));
  assert.equal(shown.filter(node => node.textContent === "PDF 추출 텍스트 읽기").length, 1);
});

test("site PDF hold rejects unsafe read hints while an unrelated empty result keeps its guidance", () => {
  const ui = setupResearchContext();
  ui.render({
    sections: [],
    pages: [
      {section_omission_reason: pdfHold, read_document_hint: {url_or_path: "javascript:alert(1)"}},
      {section_omission_reason: pdfHold, read_document_hint: {url_or_path: "file:///inbox/private.pdf"}},
      {section_omission_reason: pdfHold, read_document_hint: {url_or_path: "https://user:pass@host.test/item"}},
    ],
  }, "query_docs");
  assert.ok(ui.results().some(node => node.textContent === "문서 읽기 열기"));
  assert.ok(!ui.results().some(node => node.tag === "a" || node.textContent === "PDF 추출 텍스트 읽기"));
  ui.render({ sections: [], pages: [{url: finalPdf}] }, "query_docs");
  assert.ok(ui.results().some(node => node.className === "empty"));
  assert.ok(!ui.results().some(node => node.textContent === "PDF 원문 확인 안내"));
});
