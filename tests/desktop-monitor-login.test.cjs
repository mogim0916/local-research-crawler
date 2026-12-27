"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const vm = require("node:vm");

const site = "https://a.example.org/guide";
const signed = "<script>비공개 본문</script>";
const profile = {id:"opaque", name:"<개인 자료>", site:"example.org", created_at:1730000000};
const monitor = {id:"watch", name:"<새 소식>", status:"active", notice:true,
  targets:[{id:"A",type:"crawl",url:site,crawlOptions:{limit:7,maxDiscoveryDepth:2,excludePaths:["/draft"]}}],
  schedule:{cron:"0 9 * * 1-5",timezone:"Asia/Seoul"}};
const check = {id:"C",monitorId:"watch",status:"partial",trigger:"manual",createdAt:"2025-02-01T12:30:00Z",
  summary:{totalPages:2,changed:1,error:1}, notificationStatus:"failed"};

function desktop() {
  const read = file => readFileSync(__dirname+"/../src/local_crawler/desktop/static/"+file,"utf8");
  const ids = new Map(), timers = new Map(), events = {}, calls = [], replies = [], confirms = [];
  let timer = 0;
  function element(tag) {
    return {tag, value:"", textContent:"", handlers:{}, children:[], dataset:{}, hidden:false,
      append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; },
      setAttribute(k,v) { this[k] = v; }, focus() { this.focused = true; }, scrollIntoView() {}, querySelectorAll() { return []; },
      addEventListener(key,fn) { this.handlers[key] = fn; },
      set innerHTML(_) { assert.fail("unsafe DOM"); },
    };
  }
  for (const [tag,id] of read("index.html").matchAll(/<[^>]+ id="([^"]+)"[^>]*>/g)) {
    assert.ok(!ids.has(id),id);
    ids.set(id, Object.assign(element(tag.split(" ")[0].slice(1)), {id, value:tag.match(/value="([^"]*)"/)?.[1] || "",
      checked:/\bchecked\b/.test(tag),disabled:/\bdisabled\b/.test(tag),hidden:/\bhidden\b/.test(tag)}));
  }
  const el = id => ids.get(id);
  const context = vm.createContext({
    document:{createElement:element, createTextNode:element, getElementById:el,
      querySelectorAll:()=>[],querySelector:()=>element("footer")},
    addEventListener:(k,v)=>{events[k]=v;}, URL, location:{href:"http://localhost/"},
    sessionStorage:{getItem:()=>null, setItem:()=>assert.fail("stored"),removeItem(){}},
    localStorage:{setItem:()=>assert.fail("stored")}, history:{replaceState:()=>assert.fail("history")},
    setTimeout(fn) { timers.set(++timer,fn);return timer; }, clearTimeout(n) { timers.delete(n); },
    confirm:()=>confirms.shift() || false,
  });
  vm.runInContext(read("app.js"),context);
  context.api = async (op,args={})=>{
    calls.push([op,JSON.parse(JSON.stringify(args))]);
    const reply = replies.shift();
    assert.notEqual(reply,undefined,op);
    if (reply instanceof Error) throw reply;
    return reply;
  };
  const flatten = e => [e,...e.children.flatMap(flatten)];
  const text = id => flatten(el(id)).map(e=>e.textContent).join("\n");
  const btn = (id,label) => {
    const found = flatten(el(id)).find(e=>e.tag==="button" && e.textContent===label);
    assert.ok(found,label+" in "+id);
    return found.handlers.click();
  };
  const click = id=>el(id).handlers.click();
  const submit = id=>el(id).handlers.submit({preventDefault(){}});
  const tick = async () => {
    const [id,fn] = timers.entries().next().value;
    timers.delete(id);
    await fn();
  };
  return {el,context,calls,replies,confirms,timers,events,text,btn,click,submit,tick,
    settle:()=>new Promise(resolve=>setImmediate(resolve))};
}
const listing = {available:true,profiles:[profile],problems:[]};
async function open(ui, name, answer) {
  ui.replies.push(answer);
  ui.context.switchPane(name);
  await ui.settle();
}

test("profile login stays local, with manual finish, timeout and cancellation",async()=>{
  const ui=desktop(), {el,replies,calls,submit,click,tick,timers}=ui;
  await open(ui,"login",listing);
  el("login-name").value="내 도서관"; el("login-url").value=site;
  replies.push({attempt_id:"A"});
  await submit("login-form");
  assert.deepEqual(calls.at(-1),["login_open",{url:site,name:"내 도서관"}]);
  assert.equal(el("login-window").hidden,false);
  assert.ok(el("login-step").focused);
  replies.push({state:"open"});
  await tick();
  assert.deepEqual(calls.at(-1),["login_status",{attempt_id:"A"}]);
  replies.push({profile},listing);
  await click("login-finish");
  assert.deepEqual(calls.at(-2),["login_finish",{attempt_id:"A"}]);
  assert.ok(el("login-profile").focused);
  assert.equal(timers.size,0);
  for(const finished of ["timed_out","cancelled"]) {
    el("login-name").value="두 번째"; el("login-url").value=site;
    replies.push({attempt_id:"B"});
    await submit("login-form");
    if(finished==="timed_out"){
      replies.push({state:"timed_out"});
      await tick();
      assert.match(el("login-note").textContent,/시간/);
    }else{
      replies.push({cancelled:true});
      await click("login-cancel");
      assert.deepEqual(calls.at(-1),["login_cancel",{attempt_id:"B"}]);
    }
    assert.equal(el("login-window").hidden,true);
    assert.equal(timers.size,0);
  }
  assert.ok(calls.every(([op])=>op.startsWith("login_")));
});

test("unavailable DPAPI, delete confirmation and signed results are isolated",async()=>{
  const ui=desktop(),{el,click,submit,calls,replies,text}=ui;
  await open(ui,"login",{available:false,profiles:[],problems:[]});
  assert.match(el("login-note").textContent,/Windows/);
  assert.ok(el("login-create").disabled);
  replies.push(listing);
  await click("login-refresh");
  el("login-profile").value=profile.id;
  el("login-read-url").value="https://example.org.bad.test/";
  await submit("login-read-form");
  assert.equal(calls.length,2);
  el("login-read-url").value=site;
  replies.push({url:site,private:true,title:"제목",warning:"다시 로그인",markdown:signed,html:"never show"});
  await submit("login-read-form");
  assert.deepEqual(calls.at(-1),["login_read",{profile_id:profile.id,url:site}]);
  assert.equal(el("login-text").textContent,"다시 로그인\n\n"+signed);
  assert.doesNotMatch(text("results"),/비공개|never show/);
  assert.equal(vm.runInContext("readingList",ui.context),null);
  ui.events.pagehide();
  assert.equal(el("login-text").textContent,"");
  assert.equal(el("login-read-url").value,"");
  assert.equal(el("login-profile").children.length,0);
  replies.push(listing);
  ui.events.pageshow({persisted:true});
  await ui.settle();
  assert.equal(el("login-text").textContent,"");
  await click("login-delete");
  assert.equal(calls.length,4);
  ui.confirms.push(true);
  replies.push({deleted:true},{available:true,profiles:[],problems:[]});
  await click("login-delete");
  assert.deepEqual(calls.at(-2),["login_delete",{profile_id:profile.id}]);
  assert.ok(!JSON.stringify(calls).includes(signed));
});

test("a window which opened after switching panes is cancelled",async()=>{
  const ui=desktop();
  await open(ui,"login",listing);
  ui.el("login-name").value="연구실";
  ui.el("login-url").value=site;
  let opened;
  ui.replies.push(new Promise(resolve=>{opened=resolve;}),{cancelled:true});
  const pending=ui.submit("login-form");
  ui.context.switchPane("web");
  opened({attempt_id:"late"});
  await pending;
  assert.deepEqual(ui.calls.at(-1),["login_cancel",{attempt_id:"late"}]);
  assert.equal(ui.timers.size,0);
  assert.equal(ui.el("login-window").hidden,true);
});

test("late private responses never repaint after leaving or shutdown",async()=>{
  for(const leave of [c=>c.switchPane("web"), c=>c.showShutdown()]) {
    const ui=desktop();
    await open(ui,"login",listing);
    ui.el("login-profile").value=profile.id;
    ui.el("login-read-url").value=site;
    let finish;
    ui.replies.push(new Promise(resolve=>{finish=resolve;}));
    const read=ui.submit("login-read-form");
    leave(ui.context);
    finish({private:true,markdown:signed});
    await read;
    assert.equal(ui.el("login-text").textContent,"");
    assert.ok(!ui.text("results").includes(signed));
  }
});

test("create, edit, pause, resume and delete are allowlisted operations",async()=>{
  const ui=desktop(),{el,btn,submit,calls,replies,confirms}=ui;
  await open(ui,"monitors",{monitors:[]});
  for(const [key,value] of Object.entries({name:"자료",url:site,type:"crawl",limit:"7",depth:"2",
    exclude:"/draft",schedule:"평일 9시",timezone:"Asia/Seoul"})) el("monitor-"+key).value=value;
  el("monitor-notice").checked=true;
  replies.push({monitor},{monitors:[monitor]});
  await submit("monitor-form");
  const sent=calls.find(([,a])=>a.operation==="create")[1].params.config;
  assert.deepEqual(sent.schedule,{text:"평일 9시",timezone:"Asia/Seoul"});
  assert.equal(sent.targets[0].crawlOptions.limit,7);
  assert.equal(sent.targets[0].crawlOptions.maxDiscoveryDepth,2);
  assert.deepEqual(sent.targets[0].crawlOptions.excludePaths,["/draft"]);
  assert.equal(sent.notice,true);
  await btn("monitor-list","수정");
  assert.equal(el("monitor-name").value,monitor.name);
  el("monitor-name").value="변경";
  replies.push({monitor},{monitors:[monitor]});
  await submit("monitor-form");
  const update=calls.find(([,a])=>a.operation==="update")[1].params;
  assert.equal(update.monitor_id,monitor.id);
  assert.equal(update.config.name,"변경");
  assert.deepEqual(update.config.schedule,monitor.schedule);
  for(const [label,status] of [["일시정지","paused"],["다시 시작","active"]]){
    const m={...monitor,status};
    replies.push({monitor:m},{monitors:[m]});
    await btn("monitor-list",label);
    assert.deepEqual(calls.at(-2)[1].params.config,{status});
  }
  const before=calls.length;
  await btn("monitor-list","삭제");
  assert.equal(calls.length,before);
  confirms.push(true);replies.push({deleted:true},{monitors:[]});
  await btn("monitor-list","삭제");
  assert.equal(calls.at(-2)[1].operation,"delete");
  assert.ok(calls.every(([op])=>op==="manage_monitors"));
});

test("manual checks, page differences and errors are read as data",async()=>{
  const ui=desktop(),{btn,text,calls,replies}=ui;
  await open(ui,"monitors",{monitors:[monitor]});
  replies.push({check},{checks:[check]});
  await btn("monitor-list","지금 확인");
  assert.deepEqual(calls.slice(-2).map(([,a])=>a.operation),["run","checks"]);
  assert.match(text("monitor-history"),/실패/);
  const diff="+<img onerror=fail> 새 소식";
  replies.push({check:{...check,pages:[{url:site,status:"changed",diff:{text:diff}}]},next:1});
  await btn("monitor-history","페이지별 차이");
  assert.ok(text("monitor-diff").includes(diff));
  assert.ok(ui.el("monitor-diff").focused);
  replies.push({check:{...check,pages:[{url:site,status:"error",error:"robots.txt 읽기 제한"}]}});
  await btn("monitor-diff","다음 페이지");
  assert.match(text("monitor-diff"),/robots\.txt/);
  assert.equal(calls.at(-1)[1].params.offset,1);
  replies.push(new Error("저장소를 확인해 주세요."));
  await btn("monitor-list","최근 확인");
  assert.match(ui.el("error").textContent,/저장소/);
});


test("a phrase that starts with a number is not a cron line",async()=>{
  const ui=desktop(),{el,submit,calls,replies}=ui;
  await open(ui,"monitors",{monitors:[]});
  for(const [text,kind] of [["30분마다","text"],["30 분마다","text"],["2 시간마다 확인","text"],
                            ["*/30 * * * *","cron"],["0 9 * * mon-fri","cron"]]) {
    for(const [key,value] of Object.entries({name:"공지",url:site,type:"scrape",schedule:text}))
      el("monitor-"+key).value=value;
    replies.push({monitor},{monitors:[]});
    await submit("monitor-form");
    const sent=calls.filter(([,a])=>a.operation==="create").at(-1)[1].params.config;
    assert.deepEqual(sent.schedule,{[kind]:text});
  }
});
test("a blank zone asks the PC to schedule the public address",async()=>{
  const ui=desktop(),{el,submit,calls,replies}=ui;
  await open(ui,"monitors",{monitors:[]});
  assert.equal(el("monitor-timezone").value,"");
  for(const [key,value] of Object.entries({name:"공지",url:site+"?token=public",type:"scrape",schedule:"매일 9시"}))
    el("monitor-"+key).value=value;
  replies.push({monitor},{monitors:[monitor]});
  await submit("monitor-form");
  const sent=calls.find(([,a])=>a.operation==="create")[1].params.config;
  assert.deepEqual(sent.schedule,{text:"매일 9시"});
  assert.ok(sent.targets[0].url.endsWith("?token=public"));
});
