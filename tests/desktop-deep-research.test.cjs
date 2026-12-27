"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const vm = require("node:vm");

const read = name => readFileSync(__dirname + "/../src/local_crawler/desktop/static/" + name, "utf8");
const html = read("index.html");
const script = read("app.js");
const url = "https://museum.example/guide";
const digest = "a".repeat(64);
const quote = '한글🌷 <img onerror="bad()"> {"url":"file:///bad"}';
const start = 7, end = start + [...quote].length;
const hint = {url, offset:start, max_chars:100, expected_content_sha256:digest};
const source = {id:"S1",url,title:"<script>표제</script>",content_sha256:digest,published_at:"2026-12-01"};
const passage = {source_id:"S1",char_range:[start,end],quote,read_archive_hint:hint};
const result = {run_id:"run1",status:"partial",stop_reason:"timeout",answer:"서울 [S1]",
  claims:[{id:"C1",text:"서울",evidence:[passage]}],sources:[source],passages:[],questions:[],
  conflicts:[{about:"기준 연도",claims:["C1","C2"]}],gaps:["다른 지역 자료 부족"],warnings:["원문 대조 필요"],
  usage:{searches:2,pages:3,seconds:4.5,model_requests:1,usd:0.012},semantic_truth_verified:false};
const archived = {url,offset:start,markdown:quote,content_chars:end,content_sha256:digest};
const defaults = {query:"문화 자료 🌷",only_urls:false,effort:"medium",use_model:false};

async function desktop(settings = {}) {
  const ids = new Map(), calls = [], saved = new Map();
  function element(tag) {
    return {
      tag, value:"", children:[], handlers:{}, textContent:"",
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
      addEventListener(type, fn) { this.handlers[type] = fn; },
      setAttribute(key, value) { this[key] = value; },
      querySelectorAll() { return []; }, focus() {}, scrollIntoView() {},
      set innerHTML(_) { assert.fail("HTML sink"); },
      set style(_) { assert.fail("inline style"); },
    };
  }
  for (const [tag,id] of html.matchAll(/<[^>]+ id="([^"]+)"[^>]*>/g)) {
    assert.ok(!ids.has(id),id);
    ids.set(id,Object.assign(element(tag.split(" ")[0].slice(1)), {
      id, value:tag.match(/value="([^"]*)"/)?.[1] || "", checked:/\bchecked\b/.test(tag),
      hidden:/\bhidden\b/.test(tag), disabled:/\bdisabled\b/.test(tag),
    }));
  }
  const el = id => ids.get(id);
  el("web-kind").value = "research_web";
  el("web-query").value = defaults.query;
  el("deep-effort").value = "medium";
  el("web-sources").value = "web";
  el("deep-options").querySelectorAll = () => [...ids.values()].filter(e =>
    e.id.startsWith("deep-") && ["input","textarea"].includes(e.tag));
  el("web-research-options").querySelectorAll = () => [el("web-urls"),el("web-root"),el("web-max-pages")];
  let status = settings === null ? null : {status:"ready",keyed_search_providers:[],...settings}, reply = result;
  const context = vm.createContext({
    document:{createElement:element,createTextNode:element,getElementById:el,querySelectorAll:()=>[]},
    URL, location:{href:"http://localhost/"}, sessionStorage:{getItem:k=>k==="lrc-ui-session"?"synthetic":saved.get(k),
      setItem:(k,v)=>saved.set(k,v),removeItem:k=>saved.delete(k)},
    setTimeout:()=>0, clearTimeout() {},
    async fetch(path, init) {
      if (path === "/ui/api/status") return {ok:status !== null,json:async()=>status ?? {error:"상태 조회 실패"}};
      calls.push({path,args:JSON.parse(init.body)});
      const data = await reply;
      return {ok:!data.error,status:data.error?400:200,json:async()=>data};
    },
  });
  vm.runInContext(script,context);
  await new Promise(resolve => setImmediate(resolve));
  const change = (id,value) => {
    el(id).value = value;
    el(id).handlers[id === "web-kind" || id === "web-sources" ? "change" : "input"]();
  };
  const walk = e => [e,...e.children.flatMap(walk)];
  const rows = () => walk(el("results"));
  const buttons = () => rows().filter(e => e.tag === "button");
  const click = (label,data,index=0) => {
    const b = buttons().filter(e => e.textContent === label)[index];
    assert.ok(b,label);
    reply = data;
    return b.handlers.click();
  };
  return {el, change, calls, rows, buttons, click, saved, pane:context.switchPane,
    reply:value=>{reply=value;},poll:()=>context.pollDeep(),
    mode:(kind="deep_research") => change("web-kind", kind),
    submit:(data=result) => { reply = data; return el("web-form").handlers.submit({preventDefault(){}}); },
    text:() => rows().map(e => e.textContent).join("\n"),
    render:(data,args={}) => context.render(data,"deep_research",args),
    refresh:next => { status = next === null ? null : {...status,...next}; return context.refreshStatus(); },
  };
}

test("ordinary and deep exploration have distinct scope and bounded defaults, with no automatic requests",async()=>{
  const {el,mode,calls,change,submit} = await desktop();
  assert.match(html,/<option value="deep_research">심층 조사/);
  assert.ok(el("deep-options").disabled && el("deep-options").hidden);
  change("web-urls","https://other.example/");
  el("web-context").value = "일반 탐구만";
  el("web-category").value = "university";
  el("web-max-pages").value = "1";
  mode();
  assert.equal(el("web-query").maxLength,2000);
  assert.ok(!el("deep-options").disabled && !el("deep-options").hidden);
  for (const id of ["web-category","web-urls","web-limit","web-root"]) assert.ok(el(id).disabled,id);
  assert.equal(calls.length,0);
  await submit();
  assert.deepEqual(calls[0],{path:"/ui/api/deep_research",args:defaults});
  el("web-domains").value = "Museum.example, gallery.example";
  el("web-language").value = " ko-KR ";
  change("deep-effort","high");
  const urls = Array.from({length:20},(_,i) => url + "/" + i);
  change("deep-urls",urls.join("\n"));
  await submit();
  assert.deepEqual(calls[1].args,{...defaults,urls,domains:["museum.example","gallery.example"],
    language:"ko-KR",effort:"high"});
  mode("search_web");
  assert.ok(el("deep-options").disabled && !el("web-limit").disabled);
  await submit();
  assert.deepEqual(calls[2].args,{query:defaults.query,domains:["Museum.example","gallery.example"],
    language:"ko-KR",category:"university",limit:8});
});

test("pre-submit disclosure follows enabled providers and the route, even after a status update",async()=>{
  const {el,mode,refresh,change,calls} = await desktop();
  const notice = el("web-cost");
  assert.ok(notice.hidden);
  mode();
  assert.ok(notice.hidden);
  await refresh({keyed_search_providers:["naver","kakao","brave","<untrusted>"]});
  assert.ok(!notice.hidden);
  assert.match(notice.textContent,/검색어.*도메인.*naver.*kakao.*brave.*전송.*요금/);
  await refresh({openai_web_search:true,openai_decisions:true,ddgs_search:true});
  assert.doesNotMatch(notice.textContent,/OpenAI|DDGS|untrusted|재순위/);
  change("deep-urls",url);
  assert.ok(!notice.hidden);
  el("deep-only").checked = true;
  change("deep-only","on");
  assert.ok(notice.hidden);
  mode("search_web");
  assert.match(notice.textContent,/naver.*OpenAI/);
  mode("research_web");
  assert.match(notice.textContent,/naver.*의미 재순위/);
  change("web-sources","met");
  assert.doesNotMatch(notice.textContent,/naver/);
  change("web-sources","web");
  change("web-root",url);
  assert.doesNotMatch(notice.textContent,/naver/);
  mode("search_news");
  assert.ok(notice.hidden);
  assert.equal(calls.length,0);
});

test("bad query, scope, language and limits fail before dispatch",async()=>{
  const {el,mode,submit,calls} = await desktop();
  mode();
  for (const [id,values] of Object.entries({
    "web-query":[" ","가".repeat(2001),"🌷".repeat(100000)],
    "deep-urls":["file:///bad","http://127.1/","http://local.lan/","https://a:b@example.org/",
      url+"?%74oken=bad",url+"#access_token=bad",url+"#/redirect?password=bad",Array(21).fill(url).join("\n")],
    "web-domains":["https://museum.example","localhost","example.org:9000","u@museum.example",
      Array(11).fill("museum.example").join(",")],
    "web-language":["한국어","ko-!"],
  })) {
    const old = el(id).value;
    for (const value of values) {
      el(id).value = value;
      await submit();
      assert.equal(calls.length,0,id);
      assert.ok(!el("error").hidden);
    }
    el(id).value = old;
  }
});

test("only_urls requires explicit URLs even when Enter submits the form",async()=>{
  const {mode,change,submit,calls,el} = await desktop();
  mode();
  el("deep-only").checked = true;
  change("deep-only","on");
  assert.equal(el("deep-urls")["aria-required"],"true");
  change("deep-urls"," \n ");
  await submit();
  assert.equal(calls.length,0);
  assert.match(el("error").textContent,/주소|URL/);
  change("deep-urls",url);
  await submit();
  assert.deepEqual(calls[0].args,{...defaults,only_urls:true,urls:[url]});
  change("deep-urls","");
  el("deep-only").checked = false;
  change("deep-only","");
  assert.equal(el("deep-urls")["aria-required"],"false");
});

for (const op of ["deep_research","search_web","research_web"]) {
  test("no undisclosed search via Enter with missing or stale status in " + op,async()=>{
    const {mode,el,submit,calls,refresh} = await desktop(null);
    mode(op);
    assert.ok(el("web-submit").disabled);
    await submit();
    assert.equal(calls.length,0);
    await refresh({status:"ready",keyed_search_providers:["naver"]});
    assert.match(el("web-cost").textContent,/naver/);
    assert.equal(el("web-submit").disabled,false);
    await refresh(null);
    await submit();
    assert.equal(calls.length,0);
    await refresh({status:"ready",keyed_search_providers:["naver"]});
    await submit();
    assert.equal(calls.length,1);
  });
}

test("deep domain filters accept distinct DNS names only, including internationalized names",async()=>{
  const {mode,el,submit,calls} = await desktop();
  mode();
  for (const value of ["8.8.8.8","8.8","123.456","[2606:4700:4700::1111]","0x08080808","name..test",
    ".example.org","*.example.org","foo.example..","_a.example","a-.example","ex ample.org",
    "a".repeat(64)+".example",Array(4).fill("a".repeat(63)).join("."),"museum.example, 8.8.8.8",
    "museum.example,,art.example"]) {
    el("web-domains").value = value;
    await submit();
    assert.equal(calls.length,0,value);
  }
  el("web-domains").value = "Museum.example., museum.example, 예시.한국";
  await submit();
  assert.deepEqual(calls[0].args.domains,["museum.example",new URL("https://예시.한국").hostname]);
});

test("discovery waits for usable provider status, including an empty list, before dispatch",async()=>{
  const {mode,el,submit,calls,refresh} = await desktop({keyed_search_providers:undefined});
  mode();
  for (const next of [{},{keyed_search_providers:"naver"},{keyed_search_providers:[{name:"naver"}]},
    {keyed_search_providers:["untrusted"]},{status:"starting",keyed_search_providers:[]}]) {
    await refresh(next);
    await submit();
    assert.equal(calls.length,0);
    assert.ok(el("web-submit").disabled);
    assert.doesNotMatch(el("web-cost").textContent,/untrusted/);
  }
  await refresh({status:"ready",keyed_search_providers:[]});
  await submit();
  assert.equal(calls.length,1);
  assert.ok(el("web-cost").hidden);
});

test("an edit without an input event cannot send a query before the updated cost notice appears",async()=>{
  for (const [op,id] of [["deep_research","deep-urls"],["research_web","web-urls"]]) {
    const {mode,el,submit,calls,change} = await desktop({keyed_search_providers:["kakao"]});
    mode(op);
    if (op === "deep_research") el("deep-only").checked = true;
    change(id,url);
    assert.ok(el("web-cost").hidden);
    el("deep-only").checked = false;
    el(id).value = "";
    await submit();
    assert.equal(calls.length,0);
    assert.match(el("web-cost").textContent,/kakao/);
    await submit();
    assert.equal(calls.length,1);
  }
});

test("model is opt-in, with the dollar limit before submission",async()=>{
  const {el,mode,change,submit,calls,refresh} = await desktop();
  mode();
  assert.ok(el("deep-model-control").hidden && !el("deep-no-model").hidden);
  el("deep-model").checked = true;
  await submit();
  assert.equal(calls[0].args.use_model,false);
  await refresh({llm_enabled:true});
  assert.ok(!el("deep-model-control").hidden && !el("deep-model").checked);
  assert.match(html,/공개 페이지 본문.*모델/);
  for (const [effort,cost] of [["low","$0.05"],["medium","$0.10"],["high","$0.30"]]) {
    change("deep-effort",effort);
    assert.equal(el("deep-price").textContent,cost);
    el("deep-model").checked = true;
    await submit();
    assert.deepEqual(calls.at(-1).args,{...defaults,effort,use_model:true});
  }
});

test("polling follows a run across panes, ignores a late reply and permits cancellation",async()=>{
  const {el,mode,submit,calls,reply,pane,saved,poll,text} = await desktop();
  mode();
  const state = {run_id:"abc",status:"running",progress:{step:"read",pages:3,claims:2,seconds:6}};
  await submit(state);
  await submit(state);
  assert.equal(calls.length,1);
  assert.match(el("deep-step").textContent,/읽어요.*3쪽.*2개.*6초/);
  assert.equal(saved.get("lrc-research-run"),"abc");
  pane("archive");
  await poll();
  assert.equal(calls.length,1);
  let release;
  reply(new Promise(resolve=>{release=resolve;}));
  pane("web");
  assert.deepEqual(calls.at(-1).args,{run_id:"abc",cancel:false});
  reply({status:"cancelled",run_id:"abc"});
  await el("deep-stop").handlers.click();
  assert.deepEqual(calls.at(-1).args,{run_id:"abc",cancel:true});
  release(result);
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(text(),/중단/);
  assert.ok(!saved.has("lrc-research-run") && !el("web-submit").disabled);
});

test("a running investigation reports a terminal error and enables a new question",async()=>{
  const {el,mode,submit,poll,reply} = await desktop();
  mode();
  await submit({run_id:"abc",status:"running",progress:{}});
  reply({error:"질문을 확인하세요."});
  await poll();
  assert.match(el("error").textContent,/질문을 확인하세요/);
  assert.ok(!el("web-submit").disabled);
});

test("each line of the answer has its own paragraph with text and checked links",async()=>{
  const {render,rows} = await desktop();
  render({...result,answer:"서울 [S1]\r\n<img src=x> [S1]\n東京 [S2]"});
  const lines = rows().filter(e=>e.tag==="p" && e.children.some(c=>c.tag==="span"));
  assert.deepEqual(lines.map(p=>p.children.map(c=>c.textContent).join("")),["서울 [S1]","<img src=x> [S1]","東京 [S2]"]);
  assert.deepEqual(lines.flatMap(p=>p.children.filter(c=>c.tag==="a").map(c=>c.href)),[url,url]);
});

test("render citations and evidence as text, then reopen only the pinned span",async()=>{
  const {mode,submit,calls,rows,text,click,buttons} = await desktop();
  mode();
  await submit({...result,claims:[{...result.claims[0],evidence:[{...passage,
    read_archive_hint:{...hint,operation:"scrape_url",field:"password"}}]}]});
  for (const value of ["기준 연도","다른 지역","원문 대조 필요","검색 2회","3쪽","4.5초","모델 호출 1회",
    "$0.012","2026-12-01",source.title,quote]) assert.ok(text().includes(value),value);
  assert.ok(!rows().some(e=>["img","iframe","script"].includes(e.tag)));
  const link = rows().find(e=>e.tag==="a" && e.textContent==="[S1]");
  assert.equal(link.href,url);
  assert.equal(link.rel,"noopener noreferrer");
  assert.equal(buttons().length,1);
  await click("보관 구간 다시 읽기",{...archived,markdown:quote+"추가",content_chars:end+2});
  assert.deepEqual(calls[1],{path:"/ui/api/read_archive",args:hint});
  assert.ok(text().includes(quote));
  assert.doesNotMatch(text(),/추가/);
  await click("읽기 결과로 돌아가기");
  assert.ok(text().includes(quote));
});

test("passages stay with their page, invalid destinations cannot open anything",async()=>{
  const {render,text,rows,buttons} = await desktop();
  const other = {...source,id:"S2",title:"北京",url:url+"/more",published_at:null,fetched_at:"2026-12-02T00:00"};
  render({...result,status:"evidence",answer:"",claims:[],sources:[source,other],passages:[
    {...passage,source_id:"S2",quote:"다른 구절",read_archive_hint:{...hint,url:other.url}},passage]});
  const cards = rows().filter(e=>e.tag==="article");
  assert.equal(cards.length,2);
  assert.ok(text().indexOf(quote)<text().indexOf("北京") && text().includes("2026-12-02"));
  assert.equal(buttons().length,2);
  render({...result,status:"evidence",answer:"",claims:[],sources:[source],passages:[{...passage,
    quote:'[수원 화성](https://a.example/가_(나) "성")은 **1796년** 완공. [![밤](https://a.example/b.jpg)](https://a.example/c)'}]});
  assert.ok(text().includes("수원 화성은 1796년 완공. 밤") && !text().includes("a.example"));
  for (const bad of ["javascript:alert(1)","data:text/html,bad","http://localhost/","https://abc@museum.example/",
    url+"?access_token=bad",url+"#access_token=bad","http://192.168.1.1/","https://example.org/\u202eevil"]) {
    render({...result,sources:[{...source,url:bad}]});
    assert.ok(!rows().some(e=>["a","button"].includes(e.tag)));
  }
  render(result,{domains:["other.example"]});
  assert.equal(buttons().length,0);
  for (const flags of [{private:true},{metadata:{restricted:true}},{quote_eligible:false},{paywalled:true}]) {
    render({...result,sources:[{...source,...flags}]});
    assert.doesNotMatch(text(),/한글🌷|서울/);
  }
});

test("replay respects nested access restrictions even for matching offsets, digest and Unicode text",async()=>{
  const {render,click,el,text,buttons} = await desktop();
  for (const flags of [{private:true},{metadata:{private:true}},{metadata:{sign_in:{}}},{crawl_read:{metadata:{private:true}}},
    {restricted:true},{metadata:{quote_eligible:false}},{crawl_read:{restricted:true}}]) {
    render(result);
    await click("보관 구간 다시 읽기",{...archived,...flags});
    assert.ok(!el("error").hidden);
    assert.doesNotMatch(text(),/보관 구간 대조|한글🌷/);
    assert.equal(buttons().length,0);
  }
});

test("even a consistent display is withdrawn when the pinned archive disproves the quote",async()=>{
  const {el,render,click,rows,text} = await desktop();
  const replaced = quote.replace("한글","변조");
  render(result);
  await click("보관 구간 다시 읽기",{...archived,markdown:replaced});
  assert.match(el("error").textContent,/확인할 수 없/);
  assert.doesNotMatch(text(),/변조|한글🌷|표제/);
  assert.ok(!rows().some(e=>e.tag==="a" || e.tag==="button"));
});

test("archive lock and an in-flight read suppress extra reopen attempts",async()=>{
  const {mode,refresh,render,buttons,click,calls} = await desktop();
  mode();
  render(result);
  await refresh({archive_sync:{},status:"preparing"});
  await click("보관 구간 다시 읽기",archived);
  assert.equal(calls.length,0);
  await refresh({status:"ready"});
  let release;
  const pending = click("보관 구간 다시 읽기",new Promise(resolve=>{release=resolve;}));
  assert.equal(buttons()[0].disabled,true);
  await click("보관 구간 다시 읽기",archived);
  release(archived);
  await pending;
  assert.equal(calls.length,1);
});
