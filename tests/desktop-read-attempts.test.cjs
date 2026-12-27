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
    ids.set(id, {...element(), value: tag.match(/value="([^"]*)"/)?.[1] ?? "", checked:/\bchecked\b/.test(tag)});
  }
  const el = id => ids.get(id);
  const attempts = el("web-max-read-attempts");
  assert.ok(attempts);
  el("web-research-options").querySelectorAll = () => [attempts];
  el("web-kind").value = "research_web";
  el("web-query").value = "museum history";
  el("reader-mode").value = "batch_scrape";
  const context = vm.createContext({
    clearTimeout() {},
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
  async function submitReader(mode) {
    calls.length = 0;
    el("reader-mode").value = mode;
    el("reader-mode").handlers.change();
    assert.equal(calls.length,0);
    await el("reader-form").handlers.submit({preventDefault() {}});
    assert.ok(calls.length <= 1);
    return calls.length ? JSON.parse(JSON.stringify(calls[0])) : undefined;
  }
  return {el, submit, attempts, render: context.render, read:submitReader, calls, context};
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

test("queryless modes isolate their inputs and the cost and save preview never trigger requests", async () => {
  const {el,read,calls} = desktop();
  const url = "https://docs.example.test/자료";
  el("batch-urls").value = " " + url + " \n\n" + url + "#again";
  el("reader-form").handlers.input();
  assert.match(el("reader-cost").textContent,/2\/5.*60초.*24회.*24 MiB/);
  assert.equal(calls.length,0);
  assert.deepEqual(await read("batch_scrape"),{op:"batch_scrape",args:{
    urls:[url,url+"#again"],max_chars_per_page:4000,save_to_archive:true,
  }});
  el("batch-chars").value = "100";
  el("batch-save").checked = false;
  assert.equal((await read("batch_scrape")).args.save_to_archive,false);
  assert.match(el("reader-submit").textContent,/저장 없이/);
  el("fields-url").value = url;
  assert.deepEqual(await read("scrape_url"),{op:"scrape_url",args:{
    url,fields:["metadata","links","tables"],
  }});
  assert.ok(el("reader-batch").hidden && el("reader-batch").disabled);
  assert.ok(!el("reader-fields").hidden && !el("reader-fields").disabled);
  assert.match(el("reader-submit").textContent,/보관/);
  for (const key of ["metadata","links","tables"]) el("fields-"+key).checked = false;
  assert.equal(await read("scrape_url"),undefined);
  assert.match(el("reader-error").textContent,/하나 이상/);
  el("fields-markdown").checked = true;
  assert.deepEqual(await read("scrape_url"),{op:"scrape_url",args:{url,fields:["markdown"]}});
});

test("invalid counts, private addresses and credential query keys never reach the reader", async () => {
  const {el,read} = desktop();
  const url = "https://museum.example.test/";
  for (const invalid of ["", Array(6).fill(url).join("\n"),url + "x".repeat(4097), "not a URL",
    "file:///inbox/paper.pdf","javascript:alert(0)","https://user:pass@museum.example.test/",
    "http://localhost/","http://10.1.2.3","https://[::1]/","http://127.1/p","http://0x7f000001/",
    url + "?Token=one", url + "?%2574oken=sensitive",url+"?X-Amz-Signature=two"]) {
    el("batch-urls").value = invalid;
    assert.equal(await read("batch_scrape"),undefined,invalid);
    assert.ok(!el("reader-error").hidden);
  }
  el("batch-urls").value = Array(5).fill(url).join("\n");
  for (const count of ["", "0", "99", "100.1", "12001"]) {
    el("batch-chars").value = count;
    assert.equal(await read("batch_scrape"),undefined);
  }
  el("batch-chars").value = "12000";
  assert.equal((await read("batch_scrape")).args.urls.length,5);
});

test("path filters preserve literal origin-relative paths, bounds and the default prefix", async () => {
  const {el,read} = desktop();
  const url = "https://docs.example.test/guide/API";
  el("crawl-start").value = url;
  assert.deepEqual(await read("crawl_docs"),{op:"crawl_docs",args:{start_url:url,max_depth:2,max_pages:15}});
  el("crawl-prefix").value = "https://docs.example.test/guide/";
  el("crawl-include").value = "/guide/API\n/guide/공개";
  el("crawl-exclude").value = "/guide/API/old\n";
  el("crawl-pages").value = "50";
  el("crawl-depth").value = "0";
  assert.deepEqual(await read("crawl_docs"),{op:"crawl_docs",args:{start_url:url,
    url_prefix:"https://docs.example.test/guide/",include_paths:["/guide/API","/guide/공개"],
    exclude_paths:["/guide/API/old"],max_depth:0,max_pages:50}});
  assert.match(el("reader-cost").textContent,/최대 1개/);
  for (const entry of ["guide",url,"/guide/../a","/a//b","/*","/guide?x=1","/guide#p",
    "/%2e%2e","/guide%2Fprivate","/guide%252fprivate","/"+ "가".repeat(512), Array(17).fill("/").join("\n")]) {
    el("crawl-include").value = entry;
    assert.equal(await read("crawl_docs"),undefined,entry);
  }
  el("crawl-include").value = "";
  for (const prefix of ["https://docs.example.test/gui","http://docs.example.test/",
    "https://other.test/","https://docs.example.test/guide/../","https://docs.example.test:8443/"]) {
    el("crawl-prefix").value = prefix;
    assert.equal(await read("crawl_docs"),undefined,prefix);
  }
  el("crawl-prefix").value = "";
  el("crawl-depth").value = "6";
  assert.equal(await read("crawl_docs"),undefined);
  el("crawl-depth").value = "5";
  el("crawl-pages").value = "51";
  assert.equal(await read("crawl_docs"),undefined);
});

test("a pending reader request cannot be repeated by Enter and inactive sync locks the form", async () => {
  const {el,context} = desktop();
  el("batch-urls").value = "https://docs.example.test/";
  let release, count = 0;
  context.run = () => new Promise(resolve => { count++; release = resolve; });
  const submit = () => el("reader-form").handlers.submit({preventDefault() {}});
  const pending = submit();
  assert.equal(el("reader-submit").disabled,true);
  await submit();
  assert.equal(count,1);
  vm.runInContext('status = {archive_sync:{},status:"preparing"}',context);
  release();
  await pending;
  await submit();
  assert.equal(count,1);
  assert.equal(el("reader-submit").disabled,true);
});

test("the paid-route notice follows the available search and ranking routes before submitting a question", () => {
  const {el,context,calls} = desktop();
  vm.runInContext('status = {openai_web_search:true,openai_decisions:true}',context);
  el("web-sources").value = "web";
  el("web-sources").handlers.change();
  assert.match(el("web-cost").textContent,/웹 검색.*의미 재순위.*사용료/);
  el("web-urls").value = "https://docs.example.test/";
  el("web-urls").handlers.input();
  assert.doesNotMatch(el("web-cost").textContent,/웹 검색/);
  assert.match(el("web-cost").textContent,/의미 재순위/);
  vm.runInContext('status.openai_decisions = false',context);
  el("web-urls").handlers.input();
  assert.ok(el("web-cost").hidden);
  el("web-kind").value = "search_web";
  el("web-kind").handlers.change();
  assert.match(el("web-cost").textContent,/웹 검색/);
  assert.equal(calls.length,0);
});

test("only web modes share an optional language hint and scoped reading keeps it", () => {
  const {el,submit} = desktop();
  const kind = el("web-kind"), hint = el("web-language");
  for (const mode of ["research_web","search_web"]) {
    kind.value = mode;
    kind.handlers.change();
    assert.equal(el("web-language-control").hidden,false);
    assert.equal(hint.disabled,false);
    hint.value = "  ";
    assert.equal("language" in submit("").args,false);
    hint.value = " ko ";
    assert.equal(submit("").args.language,"ko");
    hint.value = "ja";
    assert.equal(submit("").args.language,"ja");
    el("web-root").value = "https://docs.example.test/";
    el("web-root").handlers.input();
    const args = submit("").args;
    assert.equal(args.language,"ja");
    assert.equal(args.root_url,mode === "research_web" ? el("web-root").value : undefined);
    assert.equal("sources" in args,false);
  }
  for (const mode of ["search_public_documents","search_news","search_filings"]) {
    kind.value = mode;
    kind.handlers.change();
    assert.equal(el("web-language-control").hidden,true);
    assert.equal(hint.disabled,true);
    assert.equal("language" in submit("").args,false);
  }
});

test("display the Korean setting once per web response only when reported", () => {
  const {el,render} = desktop();
  function notices(data,op) {
    render(data,op,{});
    return el("results").children.map(node => node.textContent).join("\n");
  }
  const attempts = [{backend:"korean_ordered"},{backend:"korean_ordered"}];
  assert.equal(notices({attempts,results:[]},"search_web").match(/한국어 우선/g)?.length,1);
  assert.match(notices({discovery:{attempts},sections:[]},"research_web"),/한국어 우선/);
  assert.doesNotMatch(notices({attempts:[{backend:"auto"}],results:[]},"search_web"),/한국어 우선/);
  assert.doesNotMatch(notices({attempts,results:[]},"search_news"),/한국어 우선/);
  const searx = {provider:"searxng", provider_metadata:{configured_language:"ko"}};
  for (const op of ["search_web","research_web"]) {
    const count = rows => notices(op === "research_web"
      ? {discovery:{attempts:rows},sections:[]} : {attempts:rows,results:[]}, op)
      .match(/웹 검색 설정 · 한국어 우선/g)?.length ?? 0;
    assert.equal(count([searx]),1);
    assert.equal(count([...attempts,searx]),1);
    assert.equal(count([{...searx,provider:"other"},
      {provider:"searxng",provider_metadata:{configured_language:"en"}}]),0);
  }
  const failure = {provider:"ddgs", outcome:"ambiguous_empty_or_error",
    provider_metadata:{yahoo_temporary_error:true}};
  assert.match(notices({status:"error",attempts:[failure],results:[]},"search_web"),/Yahoo.*일시/);
  assert.doesNotMatch(notices({status:"ok",attempts:[failure],results:[]},"search_web"),/Yahoo.*일시/);
});

test("a document shows what text recognition did and offers to go on in the same mode", () => {
  const {el, render, calls} = desktop();
  const texts = [], buttons = [];
  (function walk(item) {
    if (!item) return;
    if (item.textContent) texts.push(item.textContent);
    if (item.handlers?.click) buttons.push(item);
    (item.children || []).forEach(walk);
  })((render({url:"https://files.example/scan.pdf", title:"스캔", markdown:"본문", warnings:[],
    ocr:{status:"partial", notice:"1-2쪽은 글자 인식(OCR)으로 읽었습니다.", next_pages:"3-4"}},
    "parse_document", {url_or_path:"https://files.example/scan.pdf", pdf_mode:"ocr"}), el("results")));
  assert.ok(texts.some(text => text.includes("글자 인식(OCR)으로 읽었습니다")));
  const more = buttons.find(item => item.textContent.includes("3-4쪽"));
  assert.ok(more);
  calls.length = 0;
  more.handlers.click();
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0])), {op:"parse_document",
    args:{url_or_path:"https://files.example/scan.pdf", pages:"3-4", pdf_mode:"ocr"}});
});

test("the chosen PDF mode is sent, and automatic is not", () => {
  const {el, calls} = desktop();
  el("document-url").value = "https://files.example/a.hwp";
  for (const [mode, expected] of [["auto", undefined], ["fast", "fast"]]) {
    el("document-pdf-mode").value = mode;
    calls.length = 0;
    el("document-form").handlers.submit({preventDefault() {}});
    assert.equal(calls[0].args.pdf_mode, expected);
  }
});
