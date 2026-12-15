"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const vm = require("node:vm");

function desktop() {
  const read = file => readFileSync(__dirname + "/../src/local_crawler/desktop/static/" + file, "utf8");
  const html = read("index.html");
  const ids = new Map();
  function element() {
    return {
      value: "", handlers: {}, children: [],
      append(...nodes) { this.children.push(...nodes); },
      replaceChildren() { this.children = []; },
      setAttribute() {}, focus() {}, scrollIntoView() {},
      addEventListener(event, fn) { this.handlers[event] = fn; },
      querySelectorAll() { return []; },
    };
  }
  for (const [tag, id] of html.matchAll(/<[^>]+ id="([^"]+)"[^>]*>/g)) {
    ids.set(id, {...element(), value: tag.match(/value="([^"]*)"/)?.[1] ?? ""});
  }
  const el = id => ids.get(id);
  const attempts = el("web-max-read-attempts");
  assert.ok(attempts);
  el("web-research-options").querySelectorAll = () => [attempts];
  el("web-kind").value = "research_web";
  el("web-query").value = "museum history";
  const context = vm.createContext({
    document: {createElement: element, createTextNode: element, getElementById: el, querySelectorAll: () => []},
    sessionStorage: {getItem: () => null}, URL, location: {href: "http://localhost/"},
  });
  vm.runInContext(read("app.js"), context);
  const calls = [];
  context.run = (op, args) => calls.push({op, args});
  function submit(value) {
    attempts.value = value;
    calls.length = 0;
    el("web-form").handlers.submit({preventDefault() {}});
    return calls[0];
  }
  return {el, submit, attempts, render: context.render};
}

test("optional attempts track page changes, mode and direct URL scope", () => {
  const {el, submit, attempts} = desktop();
  for (const raw of ["", "  "]) assert.equal("max_read_attempts" in submit(raw).args, false);
  for (const raw of ["3", " 6 "]) assert.equal(submit(raw).args.max_read_attempts, Number(raw));
  for (const raw of ["2", "7", "3.5", "3e0", "abc", "-1", "0"]) assert.equal(submit(raw), undefined);
  const pages = el("web-max-pages");
  pages.value = "5";
  pages.handlers.input();
  assert.match(el("web-attempt-range").textContent, /5~10/);
  assert.equal(submit("10").args.max_read_attempts, 10);
  pages.value = "1";
  pages.handlers.input();
  assert.equal(submit("10"), undefined);
  const kind = el("web-kind");
  kind.value = "search_web";
  kind.handlers.change();
  assert.ok(attempts.disabled);
  assert.equal("max_read_attempts" in submit("10").args, false);
  kind.value = "research_web";
  kind.handlers.change();
  assert.ok(!attempts.disabled);
  el("web-urls").value = "https://museum.test/a\nhttps://museum.test/b";
  el("web-urls").handlers.input();
  const {args} = submit("2");
  assert.deepEqual([...args.urls], ["https://museum.test/a", "https://museum.test/b"]);
  assert.equal(args.max_read_attempts, 2);
  assert.equal(args.sources, undefined);
});

test("show observed attempts, captures, recovery and stop reason without inferring missing counts", () => {
  const {el, render} = desktop();
  function notices(data) {
    render({sections: [], ...data}, "research_web");
    return el("results").children.map(node => node.textContent).join("\n");
  }
  const text = notices({
    limits: {candidate_reads: 3, read_attempt_limit: 6, pages_read: 1, capture_page_limit: 2,
      recovered_page_count: 1, logical_fetch_calls: 0},
    read_recovery: {stop_reason: "download_byte_limit"},
  });
  for (const part of ["읽기 시도 3/6회", "문서 확보 1/2건", "추가 후보에서 확보 1건", "논리 요청 0회", "다운로드 용량"])
    assert.ok(text.includes(part), part);
  assert.doesNotMatch(notices({limits: {candidate_reads: 0, pages_read: 0}}), /추가 후보에서 확보|undefined/);
});
