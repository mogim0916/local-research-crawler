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
    setTimeout:() => 0, clearTimeout() {},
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
  async function click(label, response, operation = "read_archive") {
    replies.push(response);
    const found = button(label);
    assert.ok(found, label);
    await found.handlers.click();
    assert.equal(calls.at(-1).path, "/ui/api/" + operation);
    return calls.at(-1).args;
  }
  const research = (s = section, p = page, args = {}) =>
    context.render({sections:[s], pages:[p]}, "research_web", args);
  const visible = () => rows().filter(e => e.tag !== "pre").map(e => e.textContent).join("\n");
  return {render:context.render, research, button, click, rows, calls, visible, error:el("error"), el};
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

const pin = {url,offset:0,expected_content_sha256:digest};
const batchPage = {
  index:0, url, status:"read", read_attempted:true, archive_saved:true,content_sha256:digest,
  markdown:"앞".repeat(start)+text, title:"<img src=x onerror=alert(1)>",
  char_range:[0,end], total_chars:page.total_chars, next_offset:end,truncated:true,quote_eligible:false,
  quote_omission_reason:"context_truncated",read_archive_hint:pin,
};
const pdfHold = "pdf_visual_fidelity_unverified";

test("batch statuses stay separate and a continuation targets the original, never the redirect", async () => {
  const ui = desktop();
  const pages = [
    {...batchPage, url:undefined,url_in_read_archive_hint:true,final_url:"https://dest.test/"+"x".repeat(3900)},
    {index:1,url,status:"duplicate",duplicate_of:0,read_attempted:false},
    {index:2,url:url+"3",status:"failed",reason:"access_denied",http_status_code:403},
    {index:3,url:url+"4",status:"unread",reason:"source_host_stopped",read_attempted:false},
    {index:4,url:url+"5",status:"held",quote_omission_reason:pdfHold,markdown:"WITHHELD"},
  ];
  const urls = [url+"?utm_source=x#here",url,url+"3",url+"4",url+"5"];
  ui.render({pages,limits:{http_requests:4,limits_reached:["response_byte_limit"]}},
    "batch_scrape",{urls,save_to_archive:true});
  assert.equal(ui.calls.length,0);
  for (const label of ["HTTP 요청 4회","48 KiB","1번 주소와 중복","자동 인용 보류","읽기 실패","HTTP 403",
    "미열람","일부 표시",batchPage.title,"PDF 자동 인용 보류"]) assert.ok(ui.visible().includes(label),label);
  assert.ok(!ui.rows().some(e => e.tag === "img" || e.textContent === "WITHHELD"));
  assert.ok(!ui.button("인용 내보내기"));
  assert.deepEqual(await ui.click("보관 본문 이어 읽기",response(end,tail)),{...pin,offset:end});
  assert.ok(!ui.button("인용 내보내기"));
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === tail));
  ui.button("읽기 결과로 돌아가기").handlers.click();
  assert.equal(ui.calls.length,1);
  assert.ok(ui.button("보관 본문 이어 읽기"));
});

test("mismatched batch receipts, missing saves and invalid Unicode offsets cannot change the archive target", async () => {
  const ui = desktop();
  for (const [patch,args={},overrides={}] of [
    [{archive_saved:false}],[{archive_issue:"archive_link_unavailable"}],[{content_sha256:raw}],
    [{read_archive_hint:{...pin,offset:1}}],[{read_archive_hint:{...pin,url:"https://other.test/"}}],
    [{read_archive_hint:{...pin,expected_content_sha256:raw}}],[{index:1}],
    [{url:"https://other.test/",read_archive_hint:{...pin,url:"https://other.test/"}}],
    [{},{save_to_archive:false}],[{},{},{save_to_archive:false}],
  ]) {
    ui.render({pages:[{...batchPage,...patch}],...overrides},"batch_scrape",{urls:[url],...args});
    assert.ok(!ui.button("보관 추출문 확인") && !ui.button("보관 본문 이어 읽기"));
  }
  for (const patch of [{next_offset:end+1},{char_range:[1,end]},{truncated:false}]) {
    ui.render({pages:[{...batchPage,...patch}]},"batch_scrape",{urls:[url]});
    assert.ok(!ui.button("보관 본문 이어 읽기"));
  }
  for (const change of [{url:url+"2"},{content_sha256:raw},{offset:end-1},{next_offset:end+1},{content_chars:500}]) {
    ui.render({pages:[batchPage]},"batch_scrape",{urls:[url]});
    await ui.click("보관 본문 이어 읽기",{...response(end,tail),...change});
    assert.equal(ui.error.hidden,false);
    assert.ok(ui.button("보관 본문 이어 읽기"));
  }
});

test("held PDF extraction can be inspected by hash but no automatic citation or image follows", async () => {
  const ui = desktop();
  const pdf = {...page,read_archive_hint:pin,section_omission_reason:pdfHold,
    read_document_hint:{url_or_path:url},read_pdf_page_hint:{arguments:{url}},visual_status:"available"};
  ui.render({pages:[pdf],sections:[]},"research_web");
  assert.ok(!ui.button("PDF 추출 텍스트 읽기"));
  assert.deepEqual(await ui.click("보관된 PDF 추출문 확인",{
    ...response(0,"앞".repeat(start)+text+tail),quote_eligible:false,quote_omission_reason:pdfHold,
  }),pin);
  assert.match(ui.visible(),/PDF 자동 인용 보류/);
  assert.equal(ui.calls.length,1);
  assert.ok(!ui.button("인용 내보내기") && !ui.rows().some(e => e.tag === "img"));
  ui.render({pages:[pdf],sections:[]},"research_web",{save_to_archive:false});
  assert.ok(!ui.button("보관된 PDF 추출문 확인") && !ui.button("PDF 추출 텍스트 읽기"));
});

test("failed discovery is distinguishable from a confirmed empty search without guessing a URL", () => {
  const ui = desktop();
  const invalid = {outcome:"invalid_response",candidate_counts:{examined:15,relative_url:15}};
  for (const op of ["search_web","research_web"]) {
    const show = (attempt, status) => ui.render(op === "research_web" ?
      {sections:[],discovery:{attempts:[attempt]},status:status || "discovery_failed"} :
      {results:[],attempts:[attempt],status:status || "error"},op);
    show(invalid);
    assert.match(ui.visible(),/상대주소 15건/);
    assert.match(ui.visible(),/공개 주소/);
    assert.doesNotMatch(ui.visible(),/구간을 찾지 못했습니다|조건에 맞는 결과가 없습니다/);
    show({outcome:"ambiguous_empty_or_error"});
    assert.match(ui.visible(),/빈 결과와 오류/);
    assert.doesNotMatch(ui.visible(),/상대주소|조건에 맞는 결과가 없습니다/);
    show({outcome:"empty",candidate_counts:{examined:0,relative_url:0}},"no_results");
    assert.match(ui.visible(),/구간을 찾지 못했습니다|조건에 맞는 결과가 없습니다/);
    assert.doesNotMatch(ui.visible(),/상대주소|빈 결과와 오류/);
    show(invalid,"partial");
    assert.doesNotMatch(ui.visible(),/상대주소|빈 결과와 오류/);
  }
  assert.equal(ui.calls.length,0);
});

test("a heading-only lead reopens with an explicit hold and keeps it across the continuation", async () => {
  const ui = desktop();
  const lead = {...section,quote_eligible:false,quote_omission_reason:"heading_only_match"};
  ui.research(lead);
  assert.match(ui.visible(),/제목에서만/);
  assert.ok(!ui.button("보관 구간 다시 읽기") && !ui.button("보관 본문 이어 읽기"));
  assert.deepEqual(await ui.click("제목과 본문 대조",response(start,text+tail)),hint);
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === text));
  assert.ok(!ui.button("인용 내보내기"));
  assert.match(ui.visible(),/제목에서만/);
  assert.deepEqual(await ui.click("보관 본문 이어 읽기",response(end,tail)),{
    url,offset:end,expected_content_sha256:digest,
  });
  assert.ok(!ui.button("인용 내보내기"));
  assert.match(ui.visible(),/제목에서만/);
  ui.research(lead);
  await ui.click("제목과 본문 대조",response(start,text.replace("제","가")+tail));
  assert.equal(ui.error.hidden,false);
  for (const [row,source,args] of [
    [{read_archive_hint:null}], [{same_body_as_archive:false}], [{evidence_kind:"pdf_extracted_unverified"}],
    [{}, {archive_saved:false}], [{}, {content_sha256:raw}], [{}, {total_chars:undefined}],
    [{}, {quote_eligible:false}], [{}, {}, {save_to_archive:false}],
  ]) {
    ui.research({...lead,...row},{...page,...source},args);
    assert.ok(!ui.button("제목과 본문 대조") && !ui.button("보관 구간 다시 읽기") && !ui.button("보관 본문 이어 읽기"));
  }
});

test("the incomplete sentence lead pins the actual sentence, compares the overlap and clips a minimum read", async () => {
  const ui = desktop();
  const whole = "앞".repeat(4)+text;
  const clipped = {...section,quote_eligible:false,quote_omission_reason:"incomplete_sentence",
    sentence_char_range:[start-4,end]};
  ui.research(clipped);
  assert.match(ui.visible(),/문장이 잘려 자동 인용을 보류/);
  assert.ok(!ui.button("보관 구간 다시 읽기"));
  const expected = {...hint,offset:start-4};
  assert.deepEqual(await ui.click("보관본에서 문장 확인",response(start-4,whole+tail)),expected);
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === whole));
  assert.ok(!ui.rows().some(e => e.textContent.includes(tail)));
  assert.ok(!ui.button("인용 내보내기"));
  ui.research(clipped);
  await ui.click("보관본에서 문장 확인",response(start-4,whole.replace("제","가")+tail));
  assert.equal(ui.error.hidden,false);
  assert.ok(ui.button("보관본에서 문장 확인"));
  for (const range of [[-2,end],[start,start],[0,start],[0,end+100],[1.1,end]]) {
    ui.research({...clipped,sentence_char_range:range});
    assert.ok(!ui.button("보관본에서 문장 확인"));
  }
  ui.research(clipped,page,{save_to_archive:false});
  assert.ok(!ui.button("보관본에서 문장 확인"));
});

test("a very long sentence follows the actual next offset one user click at a time", async () => {
  const ui = desktop();
  const total = 50000;
  const whole = "앞".repeat(start)+text+"나".repeat(total-end);
  const sum = createHash("sha256").update(whole).digest("hex");
  const fullHint = {...hint,expected_content_sha256:sum};
  const data = {...section,content_sha256:sum,read_archive_hint:fullHint,quote_eligible:false,
    quote_omission_reason:"incomplete_sentence",sentence_char_range:[0,total]};
  ui.research(data,{...page,total_chars:total,content_sha256:sum});
  const chunk = (from,to) => ({url,offset:from,markdown:[...whole].slice(from,to).join(""),
    content_sha256:sum,next_offset:to === total ? null : to,content_chars:total});
  assert.deepEqual(await ui.click("보관본에서 문장 확인",chunk(0,15000)),{...fullHint,offset:0,max_chars:40000});
  assert.equal(ui.calls.length,1);
  assert.ok(!ui.button("인용 내보내기"));
  assert.deepEqual(await ui.click("나머지 문장 확인",chunk(15000,30000)),{...fullHint,offset:15000,max_chars:35000});
  assert.deepEqual(await ui.click("나머지 문장 확인",chunk(30000,total)),{...fullHint,offset:30000,max_chars:20000});
  assert.ok(!ui.button("나머지 문장 확인") && !ui.button("인용 내보내기"));
});

test("attachments are unread, same-origin and scoped, with explicit permission to save", async () => {
  const ui = desktop();
  const pdf = url+"/guide.pdf";
  const item = {url:pdf,format_hint:"pdf",link_text:"<script>alert(1)</script>",
    discovery_basis:"static_html_anchor_href",content_read:false};
  const invalid = [
    {url:"http://example.test/source/x.pdf"},{url:"https://example.test/outside.pdf"},
    {url:"https://example.test/source-more/x.pdf"},{url:"https://other.test/source/x.pdf"},
    {url:"https://bad@example.test/source/x.pdf"},{url:"https://127.0.0.1/source/x.pdf"},
    {url:url+"/bad.pdf?x=1"},{url:url+"/%2e%2e/out.pdf"},{url:url+"/x.pdf#frag"},
    {url:url+"/x.pdf",content_read:true},{url:url+"/x.pdf",format_hint:"docx"},
    {url:url+"/x.pdf",discovery_basis:"unknown"},{url:"javascript:alert(1)"},
  ].map(patch => ({...item,...patch}));
  const data = {sections:[],pages:[{...page,document_links:[...invalid,item,item]}]};
  const args = {root_url:url,domains:["example.test"]};
  ui.render(data,"research_web",args);
  assert.match(ui.visible(),/첨부 문서 후보 · 미열람/);
  assert.ok(ui.visible().includes(item.link_text) && !ui.rows().some(e => e.tag === "script"));
  assert.equal(ui.rows().filter(e => e.textContent === "첨부 문서 읽고 보관").length,1);
  assert.equal(ui.calls.length,0);
  assert.deepEqual(await ui.click("첨부 문서 읽고 보관",{
    markdown:"발췌",quote_eligible:false,quote_omission_reason:pdfHold,
  },"parse_document"),{url_or_path:pdf});
  ui.render(data,"research_web",{...args,save_to_archive:false});
  assert.ok(ui.visible().includes(item.link_text) && !ui.button("첨부 문서 읽고 보관"));
  ui.render(data,"research_web",{domains:["different.test"]});
  assert.ok(!ui.button("첨부 문서 읽고 보관"));
  assert.equal(ui.calls.length,1);
});

test("selected HTML fields keep literal text, provenance and the hash of the source page for each span", async () => {
  const ui = desktop();
  const target = "https://another.test/plan", label = "자료";
  const linkText = "["+label+"]("+target+")";
  const source = "<table><tr><th>구분</th><td>−1.5%</td></tr></table>";
  const prefix = "🌷 ";
  const markdown = prefix + linkText + "\n\n" + source + tail;
  const total = [...markdown].length;
  const sha = createHash("sha256").update(markdown).digest("hex");
  const at = offset => ({...pin,offset,expected_content_sha256:sha});
  const linkStart = [...prefix].length;
  const tableStart = linkStart + [...linkText].length + 2;
  const cells = ["<th>구분</th>","<td>−1.5%</td>"].map((cell,column) => {
    const first = tableStart + source.indexOf(cell);
    return {column,header:!column,rowspan:1,colspan:1,span:[first,first+cell.length]};
  });
  const link = {url:target,label,content_read:false,start:linkStart,end:tableStart-2,read_archive_hint:at(linkStart)};
  const table = {source,start:tableStart,end:tableStart+source.length,format:"html",rows:[{cells}],read_archive_hint:at(tableStart)};
  const data = {url,content_sha256:sha,archive_saved:true,total_chars:total,read_archive_hint:at(0),
    metadata:{title:"<svg onload=bad()>",authors:["저자"]},links:[link],tables:[table],
    omissions:{metadata:["published_at"],links:["response_limit"]},truncated:true};
  const args = {url,fields:["metadata","links","tables"]};
  ui.render(data,"scrape_url",args);
  assert.equal(ui.calls.length,0);
  assert.match(ui.visible(),/미열람/);
  assert.match(ui.visible(),/기본 정보 누락 · 발행일/);
  assert.match(ui.visible(),/본문 링크 누락 · 응답 한도/);
  assert.ok(ui.rows().some(e => e.tag === "td" && e.textContent === "−1.5%"));
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === source));
  assert.ok(ui.rows().some(e => e.tag === "a" && e.href === target && e.rel === "noopener noreferrer"));
  assert.ok(!ui.rows().some(e => e.tag === "svg") && !ui.button("인용 내보내기"));
  const reply = offset => ({url,offset,markdown:[...markdown].slice(offset).join(""),
    next_offset:null,content_chars:total,content_sha256:sha});
  assert.deepEqual(await ui.click("보관본에서 링크 위치 확인",reply(linkStart)),{...at(linkStart),max_chars:100});
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === linkText));
  ui.button("읽기 결과로 돌아가기").handlers.click();
  assert.deepEqual(await ui.click("보관본에서 표 확인",reply(tableStart)),{...at(tableStart),max_chars:100});
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === source));
  assert.ok(!ui.button("인용 내보내기"));
  assert.deepEqual(await ui.click("보관 본문 이어 읽기",reply(table.end)),at(table.end));
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === tail));
  assert.ok(!ui.button("인용 내보내기"));
  ui.render({...data,tables:[{...table,read_archive_hint:at(3)}],
    links:[{...link,read_archive_hint:{...at(linkStart),url:target},url:"javascript:bad()"}]},"scrape_url",args);
  assert.ok(!ui.button("보관본에서 링크 위치 확인") && !ui.button("보관본에서 표 확인"));
  assert.ok(!ui.rows().some(e => e.href?.startsWith("javascript:")));
});

test("field omissions never fabricate source credentials, spans, links, or rendered markup", async () => {
  const ui = desktop();
  const html = "<table><tr><td><img src='https://bad.test'></td></tr></table>";
  const table = {format:"html",source:html,start:0,end:html.length,rows:[{
    cells:[{header:false,column:0,colspan:1,rowspan:1,span:[11,html.length-13]}],
  }]};
  const fields = ["tables","links","markdown"];
  const data = {url:null,content_sha256:digest,archive_saved:false,total_chars:500,
    links:[{content_read:false,url:"https://user:password@example.test/",label:"비공개"}],tables:[table],
    markdown:"",start:0,end:0,next_offset:0,truncated:true,omissions:{source:["missing_or_filtered_url"],markdown:["filtered_url"]}};
  ui.render(data,"scrape_url",{url,fields});
  assert.match(ui.visible(),/출처 누락/);
  assert.match(ui.visible(),/본문 Markdown 누락/);
  assert.ok(!ui.rows().some(e => ["img","a","button","table"].includes(e.tag)));
  assert.ok(ui.rows().some(e => e.tag === "pre" && e.textContent === html));
  const clipped = {...page,markdown:batchPage.markdown,start:0,end,next_offset:end,truncated:true,read_archive_hint:pin};
  ui.render(clipped,"scrape_url",{url,fields:["markdown"]});
  assert.deepEqual(await ui.click("보관 본문 이어 읽기",response(end,tail)),{...pin,offset:end});
});

test("crawl receipts distinguish prefix omissions, cached pages, held PDFs and failures without claiming version identity", () => {
  const ui = desktop();
  ui.render({
    attempted:3,saved:2,results:[
      {url:url+"/one",cached:true,title:"<a>제목</a>",excerpt:"안내 문구"},
      {url:url+"/two",error:"<script>bad</script>"},
      {url:url+"/three",excerpt:"HIDDEN",quote_eligible:false,excerpt_omission_reason:pdfHold},
    ],
    path_filter:{start_url_included:false,omitted_candidates:{outside_prefix:3,excluded:2},
      omitted_sitemaps:{not_included:1},limits_reached:["max_pages","max_depth"]},
    sitemap_discovery:{truncated:true},
  },"crawl_docs",{start_url:url,include_paths:["/source/one"]});
  const visible = ui.visible();
  for (const label of ["시도 3개 · 보관 2개","시작 주소는 읽지 않았어요","수집 범위 밖 3회","제외 경로 2회",
    "하위 사이트맵","보관본 재사용","사이트맵을 일부만","읽기 실패","PDF 자동 인용 보류","문서 수 한도","깊이 한도"]) {
    assert.ok(visible.includes(label),label);
  }
  assert.ok(!ui.rows().some(e => e.tag === "script" || e.textContent.includes("HIDDEN")));
  assert.ok(!ui.button("인용 내보내기") && !ui.button("보관 추출문 확인"));
  ui.button("보관함에 제목 입력").handlers.click();
  assert.equal(ui.el("archive-query").value,"<a>제목</a>");
  assert.equal(ui.calls.length,0);
});

test("crawl rereads require an in-scope page and the captured Markdown hash", async () => {
  const ui = desktop();
  const row = {...page, title:"원문", excerpt:"앞".repeat(start)};
  const args = {start_url:url,include_paths:["/source"],exclude_paths:["/source/private"]};
  const show = (changes={}) => ui.render({
    attempted:1,saved:1,results:[{...row,...changes}],
  },"crawl_docs",args);
  show();
  const saved = response(0,"앞".repeat(start)+text+tail);
  assert.deepEqual(await ui.click("보관 추출문 확인",{...saved,warnings:["경고는 한 번"]}),
    {url,offset:0,expected_content_sha256:digest});
  assert.equal(ui.visible().split("경고는 한 번").length,2);
  show();
  await ui.click("보관 추출문 확인",{...saved,markdown:"바뀐 판본",content_sha256:raw});
  assert.ok(!ui.visible().includes("바뀐 판본"));
  assert.match(ui.error.textContent,/보관/);
  for (const changes of [{content_sha256:undefined},{url:url+"/private/one"},
                           {url:"https://other.example/source"},{final_url:url+"/private"}]) {
    show(changes);
    assert.ok(!ui.button("보관 추출문 확인"));
  }
});

test("show estimates only for dispatched calls, and never follow up a blocked candidate automatically", () => {
  const ui = desktop();
  ui.render({sections:[],discovery:{attempts:[
    {provider:"openai_web_search",request_dispatched:true,estimated_cost_usd:0.01162},
    {provider:"openai_web_search",request_dispatched:false,estimated_cost_usd:12345},
  ]},decision_api:{calls:1,input_tokens:0,estimated_cost_usd:0},candidates:[
    {url,followup_blocked_reason:"source_host_stopped"},
    {url:"https://example.test.spoof.test/"},
  ]},"research_web",{domains:["example.test"]});
  assert.match(ui.visible(),/웹 검색 \$0.011620.*의미 재순위 금액 미확인/);
  assert.ok(!ui.visible().includes("12345") && !ui.button("원문 읽고 보관") && !ui.button("인용 내보내기"));
  assert.ok(!ui.rows().some(e => e.href?.includes("spoof.test")));
  ui.render({results:[],attempts:[
    {provider:"openai_web_search", request_dispatched:true, estimated_cost_usd:0.010001},
  ]},"search_web");
  assert.match(ui.visible(),/웹 검색 \$0.010001/);
  assert.equal(ui.calls.length,0);
});

test("a fetched candidate can reopen a pinned capture without silently re-fetching or clearing a hold", async () => {
  const ui = desktop();
  const data = {sections:[],pages:[{...page,read_archive_hint:pin}],
    candidates:[{url,fetched:true,read_attempted:true},{url:url+"/scan.pdf",snippet_omission_reason:"pdf_no_extracted_text"}]};
  ui.render(data,"research_web",{save_to_archive:false});
  assert.ok(!ui.button("보관 추출문 확인") && !ui.button("원문 읽고 보관"));
  ui.render(data,"research_web",{save_to_archive:true});
  assert.match(ui.visible(),/PDF에서 텍스트를 추출하지 못했어요/);
  assert.equal(ui.calls.length,0);
  assert.deepEqual(await ui.click("보관 추출문 확인",response(0,"앞".repeat(start)+text+tail)),pin);
  assert.ok(!ui.button("인용 내보내기"));
  assert.match(ui.visible(),/검색 후보에서 연 추출문/);
});

test("archive_error hides stale preparing text and status card displays only a valid PC label", async () => {
  const statusReply = {
    status:"archive_error", version:"0.4.0", backend_connected:false, backend_mode:"starting",
    ui_port:12345, backend_port:0, browser_rendering:false, shared_execution:true,
    device_label:"크롤러 PC-cd34",
    archive_sync:{phase:"preparing", message:"공유 보관함을 준비하고 있어요.", done:0, total:1, conflict:false},
    archive_error:"크롤러 PC-ab12가 보관함 사용 권한을 갖고 있습니다. 그 PC에서 크롤러를 열고 ‘앱 종료’를 눌러 저장이 끝날 때까지 기다려 주세요.",
    keys_configured:{},
  };
  let current = statusReply;
  function element(tag) {
    return {
      tag, value:"", children:[], handlers:{}, textContent:"", hidden:false,
      append(...children) { this.children.push(...children); },
      replaceChildren() { this.children = []; },
      addEventListener(name, fn) { this.handlers[name] = fn; },
      focus() {}, scrollIntoView() {}, setAttribute() {}, querySelectorAll() { return []; },
      set innerHTML(_) { assert.fail("untrusted HTML"); },
    };
  }
  const ids = new Map();
  const el = id => { if (!ids.has(id)) ids.set(id, element("div")); return ids.get(id); };
  const context = vm.createContext({
    document:{createElement:element, createTextNode:element, getElementById:el, querySelectorAll:() => []},
    sessionStorage:{getItem:() => "synthetic-session"}, URL, location:{href:"http://localhost/"},
    setTimeout:() => 0, clearTimeout() {},
    fetch:async path => ({ok:true, json:async () => path === "/ui/api/status" ? current : {}}),
  });
  vm.runInContext(readFileSync(__dirname + "/../src/local_crawler/desktop/static/app.js","utf8"), context);
  const textOf = item => [item.textContent || "", ...item.children.flatMap(textOf)].join("\n");
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  const bannerText = textOf(el("banners"));
  assert.match(bannerText, /크롤러 PC-ab12가 보관함 사용 권한을 갖고 있습니다/);
  assert.doesNotMatch(bannerText, /공유 보관함을 준비하고 있어요/);
  const cardText = textOf(el("status-card"));
  assert.match(cardText, /준비 확인 필요/);
  assert.match(cardText, /이 PC 표시\n크롤러 PC-cd34/);
  assert.equal(el("shutdown").textContent, "화면 닫고 복구 기록 보존");

  current = {...statusReply, status:"preparing", archive_error:null, device_label:"bad\nsecret"};
  await context.refreshStatus();
  assert.match(textOf(el("banners")), /공유 보관함을 준비하고 있어요/);
  assert.doesNotMatch(textOf(el("status-card")), /bad|secret|이 PC 표시/);
  assert.match(textOf(el("status-card")), /보관함 준비 중/);
});
