"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {createHash} = require("node:crypto");
const vm = require("node:vm");

const url = "https://example.test/source";
const raw = "a".repeat(64);
const text = "제출하지 않아도 됩니다.🌷";
const start = 11;
const end = start + [...text].length;
const tail = "다음 절";
const digest = createHash("sha256").update("앞".repeat(start) + text + tail).digest("hex");
const hint = {url, offset:start, max_chars:100, expected_content_sha256:digest};
const section = {
  url, text, char_range:[start,end], content_sha256:digest, raw_sha256:raw, archive_saved:true,
  read_archive_hint:hint, continue:{url,offset:end},
};
const page = {url, total_chars:end + [...tail].length, content_sha256:digest, archive_saved:true};

function desktop() {
  function element(tag) {
    return {
      tag, value:"", children:[], handlers:{}, textContent:"",
      append(...children) { this.children.push(...children); },
      replaceChildren() { this.children = []; },
      addEventListener(name, fn) { this.handlers[name] = fn; },
      focus() {}, scrollIntoView() {}, setAttribute() {}, querySelectorAll() { return []; },
      set innerHTML(_) { assert.fail("untrusted HTML"); },
    };
  }
  const ids = new Map();
  function el(id) {
    if (!ids.has(id)) ids.set(id, element("div"));
    return ids.get(id);
  }
  const calls = [], replies = [];
  const context = vm.createContext({
    document:{createElement:element, createTextNode:element, getElementById:el, querySelectorAll:() => []},
    sessionStorage:{getItem:() => "synthetic-session"}, URL, location:{href:"http://localhost/"},
    async fetch(path, init) {
      if (path === "/ui/api/status") return {ok:true, json:async () => ({status:"ready"})};
      calls.push({path, args:JSON.parse(init.body)});
      const reply = replies.shift();
      return {ok:!reply.error, json:async () => reply};
    },
  });
  vm.runInContext(readFileSync(__dirname + "/../src/local_crawler/desktop/static/app.js","utf8"), context);
  function flatten(item) { return [item, ...item.children.flatMap(flatten)]; }
  const rows = () => flatten(el("results"));
  const button = label => rows().find(e => e.tag === "button" && e.textContent === label);
  async function click(label, response) {
    replies.push(response);
    const found = button(label);
    assert.ok(found, label);
    await found.handlers.click();
    assert.equal(calls.at(-1).path, "/ui/api/read_archive");
    return calls.at(-1).args;
  }
  const research = (s = section, p = page, args = {}) =>
    context.render({sections:[s], pages:[p]}, "research_web", args);
  return {render:context.render, research, button, click, rows, error:el("error")};
}

function response(offset, markdown, next_offset = null) {
  return {url, markdown, content_sha256:digest, offset, next_offset, content_chars:page.total_chars};
}

test("a short saved section reopens exactly, preserving Unicode offsets and pinning the next read", async () => {
  const ui = desktop();
  ui.research({...section, read_archive_hint:{...hint, field:"", pages:"1"}});
  assert.ok(ui.button("보관 본문 이어 읽기"));
  const args = await ui.click("보관 구간 다시 읽기", response(start,text+tail));
  assert.deepEqual(args, hint);
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === text));
  assert.ok(!ui.rows().some(e => e.textContent.includes(tail)));
  assert.deepEqual(await ui.click("보관 본문 이어 읽기", response(end,tail)), {
    url, offset:end, expected_content_sha256:digest,
  });
  assert.ok(!ui.button("다음 본문 구간") && !ui.button("보관 본문 이어 읽기"));
});

test("a clipped reopening uses the actual next_offset before continuing beyond the selection", async () => {
  const ui = desktop();
  const quote = "🌷".repeat(220);
  const limit = start + 220;
  ui.research({...section, text:quote, char_range:[start,limit], continue:null,
    read_archive_hint:{...hint,max_chars:220}}, {...page,total_chars:limit});
  assert.ok(!ui.button("보관 본문 이어 읽기"));
  const part = {...response(start,"🌷".repeat(125),start+125),content_chars:limit};
  assert.deepEqual(await ui.click("보관 구간 다시 읽기", part), {...hint,max_chars:220});
  assert.ok(!ui.button("보관 본문 이어 읽기"));
  const last = {...response(start+125,"🌷".repeat(95)),content_chars:limit};
  assert.deepEqual(await ui.click("나머지 구간 다시 읽기", last), {...hint,offset:start+125});
  assert.ok(!ui.button("보관 본문 이어 읽기") && !ui.button("나머지 구간 다시 읽기"));
});

test("unverified fragments remain marked on reopening and EOF has no continuation", async () => {
  const ui = desktop();
  const weak = {...section, reason:"short_compound_only", support_level:"weak_unverified"};
  ui.render({sections:[], unverified_excerpts:[weak], pages:[{...page,total_chars:end}]}, "research_web");
  assert.ok(!ui.button("보관 본문 이어 읽기") && !ui.button("보관 구간 다시 읽기"));
  assert.deepEqual(await ui.click("미확인 조각 다시 읽기", {...response(start,text), content_chars:end}), hint);
  assert.ok(ui.rows().some(e => e.textContent.includes("관련성을 확인하지 않은")));
  assert.ok(!ui.button("인용 내보내기") && !ui.button("보관 본문 이어 읽기"));
});

test("withheld, changed, unsaved and inconsistent sources cannot issue a new archive read", () => {
  const ui = desktop();
  for (const [row, source, args] of [
    [{archive_saved:false}], [{quote_eligible:false}], [{same_body_as_archive:false}],
    [{}, {archive_saved:false}], [{}, {quality:{cache_source_revalidation:{same_body_as_archive:false}}}],
    [{}, {content_sha256:raw}], [{}, {evidence_kind:"pdf_extracted_unverified"}],
    [{}, {section_omission_reason:"html_encoding_unverified"}], [{}, {total_chars:end-1}],
    [{}, {}, {save_to_archive:false}], [{char_range:[-1,end]}], [{url:"javascript:void(0)"}],
    [{read_archive_hint:{...hint, expected_content_sha256:raw}}], [{read_archive_hint:{...hint, offset:end}}],
    [{read_archive_hint:{...hint, max_chars:40001}}], [{read_archive_hint:{...hint, url:"https://else.test/"}}],
  ]) {
    ui.research({...section,...row},{...page,...source},args);
    assert.ok(!ui.button("보관 구간 다시 읽기") && !ui.button("보관 본문 이어 읽기"));
  }
  for (const other of [{reader:"source_url"}, {url:"https://else.test/"}, {offset:start}]) {
    ui.research({...section,continue:{...section.continue,...other}});
    assert.ok(ui.button("보관 구간 다시 읽기") && !ui.button("보관 본문 이어 읽기"));
  }
});

test("a mismatched or held reply never replaces the earlier visible selection", async () => {
  const ui = desktop();
  for (const change of [{content_sha256:undefined}, {content_sha256:raw}, {offset:start+1},
    {quote_eligible:false}, {markdown:"CHANGED"}, {error:"판본을 다시 확인해 주세요."}]) {
    ui.research();
    await ui.click("보관 구간 다시 읽기", {...response(start,text+tail), ...change});
    assert.equal(ui.error.hidden,false);
    assert.ok(ui.button("보관 구간 다시 읽기"));
    assert.ok(!ui.rows().some(e => e.textContent.includes("CHANGED")));
  }
});

test("continuing full Markdown, page, chapter and empty field views keeps the same coordinates", async () => {
  for (const view of [{}, {pages:"2-3"}, {chapters:"4"}, {field:""}]) {
    const ui = desktop();
    const field = "field" in view;
    ui.render({url, content_sha256:digest, offset:7, next_offset:10, content_chars:20,
      page_window:"1-3", ...(field ? {view:"field",value_json:"123"} : {markdown:"abc"})},
    "read_archive", {url,offset:7,...view});
    const args = await ui.click(field ? "다음 필드 구간" : "다음 본문 구간", {error:"stop"});
    assert.deepEqual(args, {url,offset:10,...view,expected_content_sha256:digest});
  }
});
