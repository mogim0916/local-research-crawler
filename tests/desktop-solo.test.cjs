"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const vm = require("node:vm");

const read = name => readFileSync(__dirname + "/../src/local_crawler/desktop/static/" + name, "utf8");
const html = read("index.html"), script = read("app.js");
const flush = () => new Promise(resolve => setImmediate(resolve));
const now = new Date(2026, 11, 31, 0, 3);
const at = days => new Date(2026, 11, 31 - days, 8, 1).toISOString();
const secret = "synthetic-비밀-🌱";
const local = {base_url:"http://127.0.0.1:4545", mcp_url:"http://127.0.0.1:4545/mcp/"};
const idle = {available:true, reason:null, phase:"idle", done:0, total:0, last_saved_at:null, result:null};
const solo = {solo:true, backup:idle, local_api:local, tunnel_checked:true, tunnel_ready:true};
const old = {status:"ready", version:"test", keyed_search_providers:[], connection_transfer_available:true};

async function desktop(settings = solo) {
  const ids = new Map(), timers = new Map(), calls = [], clipboard = [], questions = [];
  const writes = [];
  const state = {...old, ...settings};
  const replies = {local_api_key:{key:secret}, backup_start:{status:"started"}, backup_cancel:{status:"cancelling"}};
  function element(tag) {
    return {
      tag, value:"", children:[], handlers:{}, attrs:{}, hidden:false,
      get textContent() { return this.text || ""; },
      set textContent(value) { this.text = value; writes.push(this.id); },
      append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; writes.push(this.id); },
      addEventListener(type, fn) { this.handlers[type] = fn; },
      setAttribute(name, value) { this.attrs[name] = value; writes.push(this.id); },
      focus() { document.activeElement = this; },
      select() { this.selected = true; },
      querySelectorAll() { return []; }, scrollIntoView() {},
      set innerHTML(_) { assert.fail("HTML sink"); },
    };
  }
  for (const [tag, name, id] of html.matchAll(/<(\w+)[^>]* id="([^"]+)"[^>]*>/g)) {
    assert.ok(!ids.has(id), id);
    ids.set(id, Object.assign(element(name), {id, hidden:/\bhidden\b/.test(tag)}));
  }
  const el = id => ids.get(id);
  const document = {createElement:element, createTextNode:element, getElementById:el,
    querySelectorAll:selector => selector === ".pane" ? [el("pane-status")] : [],
    querySelector:() => el("footer") || element("footer")};
  const context = vm.createContext({
    document, URL, location:{href:"http://127.0.0.1:4567/"},
    Date:class extends Date { constructor(...args) { super(...(args.length ? args : [now])); } },
    sessionStorage:{getItem:k => k === "lrc-ui-session" ? "test-session" : null, removeItem() {}},
    navigator:{clipboard:{writeText:async text => { clipboard.push(text); }}},
    confirm(message) { questions.push(message); return false; },
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    async fetch(path, init) {
      const op = path.split("/").pop();
      calls.push({op, init});
      const result = op === "status" ? structuredClone(state) : (replies[op] || {});
      const data = await (typeof result === "function" ? result() : result);
      return {ok:!data.error, status:data.error ? 409 : 200, json:async () => data};
    },
  });
  vm.runInContext(script, context);
  await flush();
  context.switchPane("status");
  const text = item => [item.textContent, ...item.children.map(text)].join("\n");
  return {el, state, replies, context, document, calls, clipboard, questions, writes,
    card:() => text(el("status-card")), results:() => text(el("results")),
    click:id => el(id).handlers.click(),
    refresh:() => context.refreshStatus(), delays:() => [...timers.values()],
    async tick(delay) {
      assert.deepEqual([...timers.values()], [delay]);
      const fn = [...timers.keys()][0];
      timers.delete(fn);
      await fn();
    },
  };
}

test("older and shared servers retain transfer, tunnel, shutdown and polling behavior", async () => {
  const ui = await desktop({});
  for (const id of ["backup-card","local-api-card","backup-key-intro","backup-key-note"]) assert.ok(ui.el(id).hidden);
  for (const id of ["connection-export-form","transfer-intro","transfer-note"]) assert.ok(!ui.el(id).hidden);
  assert.match(ui.card(), /터널 상태\n이 화면에서 확인하지 않음\n컴퓨터 전환\n공유 연결 미설정/);
  assert.deepEqual(ui.delays(), []);
  await ui.click("shutdown");
  assert.equal(ui.questions[0], "앱 서버를 종료할까요?");
  Object.assign(ui.state, {shared_execution:true, archive_sync:{}, tunnel_checked:true, remote_connections_stop_with_app:true});
  await ui.refresh();
  assert.match(ui.card(), /터널 상태\n연결 확인 필요\n컴퓨터 전환\n다른 PC로/);
  await ui.tick(500);
  await ui.click("shutdown");
  assert.equal(ui.questions[1], "이 앱의 원격 연결도 종료될 수 있습니다. 앱을 종료할까요?");
});

test("solo refreshes a configured connection while ready and during recovery", async () => {
  const ui = await desktop({...solo, tunnel_ready:false});
  for (const id of ["backup-card","local-api-card","backup-key-intro","backup-key-note",
                    "connection-export-form","backup-controls"]) assert.equal(ui.el(id).hidden, false, id);
  assert.ok(ui.el("transfer-intro").hidden && ui.el("transfer-note").hidden);
  assert.match(ui.card(), /ChatGPT 연결\n연결하는 중\n사용 방식\n이 PC 전용/);
  assert.doesNotMatch(ui.card(), /터널 상태|컴퓨터 전환/);
  assert.equal(ui.el("backup-last").textContent, "아직 백업한 적이 없습니다.");
  ui.state.tunnel_ready = true;
  await ui.tick(10000);
  assert.match(ui.card(), /ChatGPT 연결\n연결됨/);
  ui.state.tunnel_ready = false;
  await ui.tick(30000);
  assert.match(ui.card(), /ChatGPT 연결\n연결하는 중/);
  assert.deepEqual(ui.delays(), [10000]);
  const reason = "<em>저장소를 설정하세요</em>";
  Object.assign(ui.state, {tunnel_checked:false, tunnel_ready:false, connection_transfer_available:false,
    backup:{...idle, available:false, reason}});
  await ui.refresh();
  assert.match(ui.card(), /ChatGPT 연결\n설정하지 않음/);
  assert.deepEqual(ui.delays(), []);
  assert.ok(ui.el("backup-controls").hidden && ui.el("connection-export-form").hidden);
  assert.ok(!ui.el("backup-reason").hidden);
  assert.equal(ui.el("backup-reason").textContent, reason);
  await ui.click("backup-action");
  assert.deepEqual(ui.calls.map(c => c.op), ["status","status","status","status"]);
});

test("start, upload and cancel keep focus, preserve the password and poll across panes", async () => {
  const ui = await desktop({...solo, tunnel_ready:false});
  const action = ui.el("backup-action"), message = ui.el("backup-message");
  const password = ui.el("connection-password"), bar = ui.el("backup-progress");
  const press = () => ui.click("backup-action");
  assert.equal(action.textContent, "지금 백업");
  const start = Promise.withResolvers();
  ui.replies.backup_start = start.promise;
  action.focus();
  const pending = press();
  await press();
  assert.equal(action.attrs["aria-disabled"], "true");
  assert.equal(ui.calls.filter(c => c.op === "backup_start").length, 1);
  ui.state.backup = {...idle, phase:"preparing", last_saved_at:at(3)};
  start.resolve({status:"started"});
  await pending;
  assert.equal(ui.document.activeElement, action);
  assert.equal(action.textContent, "백업 멈추기");
  await action.handlers.click({detail:2});
  assert.ok(!ui.calls.some(c => c.op === "backup_cancel"));
  assert.equal(message.textContent, "백업할 자료를 정리하고 있습니다. 몇 분 걸릴 수 있습니다.");
  assert.equal(ui.el("backup-last").textContent, "마지막 백업: 2026년 12월 28일 08:01 (3일 전)");
  assert.ok(bar.hidden);
  ui.state.backup = {...ui.state.backup, phase:"uploading", done:410_000_000, total:870_000_000};
  await ui.tick(1000);
  assert.equal(message.textContent, "암호화한 자료를 올리고 있습니다. 410 / 870 MB");
  assert.equal(bar.hidden, false);
  assert.equal(bar.max, ui.state.backup.total);
  assert.equal(bar.value, ui.state.backup.done);
  assert.equal(ui.document.activeElement, action);

  ui.writes.length = 0;
  await ui.tick(1000);
  assert.deepEqual(ui.writes, []);
  password.value = "비밀번호 試験 🌱";
  password.focus();
  ui.state.backup.done += 1024;
  ui.state.tunnel_ready = true;
  await ui.tick(1000);
  assert.equal(ui.document.activeElement, password);
  assert.equal(password.value, "비밀번호 試験 🌱");
  assert.equal(bar.value, ui.state.backup.done);
  ui.state.backup = {...idle, phase:"cancelling"};
  action.focus();
  await press();
  assert.equal(message.textContent, "백업을 멈추고 있습니다.");
  assert.ok(bar.hidden);
  assert.equal(ui.document.activeElement, action);
  await press();
  assert.equal(ui.calls.filter(c => c.op === "backup_cancel").length, 1);
  ui.context.switchPane("web");
  ui.state.backup = {...idle, result:{kind:"cancelled", message:"멈췄습니다.", at:at(1)}};
  await ui.tick(1000);
  assert.deepEqual(ui.delays(), [30000]);
  ui.context.switchPane("status");
  assert.equal(action.textContent, "지금 백업");
  assert.equal(message.textContent, "멈췄습니다. · 2026년 12월 30일 08:01");
  assert.doesNotMatch(message.className, /warning/);
  for (const {init} of ui.calls) {
    assert.equal(init.method, "POST");
    assert.equal(init.headers["X-LRC-Session"], "test-session");
    assert.equal(init.credentials, "omit");
    assert.deepEqual(JSON.parse(init.body), {});
  }
});

test("the release warning clears after a background retry even without a tunnel", async () => {
  const result = {kind:"saved", message:"백업은 저장됐지만 사용 권한 반납을 계속 시도합니다.", at:at(1)};
  const ui = await desktop({...solo, tunnel_checked:false, tunnel_ready:false,
                            backup:{...idle, result, release_pending:true}});
  assert.match(ui.el("backup-message").textContent, /계속/);
  assert.equal(ui.el("backup-action").textContent, "지금 백업");
  assert.deepEqual(ui.delays(), [10000]);
  ui.state.backup = {...idle, result:{...result, message:"백업했습니다."}};
  await ui.tick(10000);
  assert.doesNotMatch(ui.el("backup-message").textContent, /계속/);
  assert.deepEqual(ui.delays(), []);
});

test("a pending release keeps polling and disables another backup until it finishes", async () => {
  const result = {kind:"saved", message:"백업했습니다.", at:at(1)};
  const ui = await desktop({...solo, tunnel_checked:false, tunnel_ready:false,
                            backup:{...idle, phase:"releasing", result}});
  assert.deepEqual(ui.delays(), [1000]);
  assert.match(ui.el("backup-message").textContent, /백업했습니다/);
  assert.equal(ui.el("backup-action").attrs["aria-disabled"], "true");
  await ui.click("backup-action");
  assert.ok(!ui.calls.some(c => c.op.startsWith("backup_")));
  ui.state.backup = {...idle, result};
  await ui.tick(1000);
  assert.deepEqual(ui.delays(), []);
  assert.equal(ui.el("backup-action").attrs["aria-disabled"], "false");
});

test("a 409 is shown as text, and a retry during an older status request still gets a fresh poll", async () => {
  const ui = await desktop();
  const refusal = "백업할 수 없습니다. <img src='bad'> 🌱";
  ui.replies.backup_start = {error:refusal};
  await ui.click("backup-action");
  assert.equal(ui.el("backup-error").textContent, refusal);
  assert.equal(ui.el("backup-action").attrs["aria-disabled"], "false");

  const beforeStart = Promise.withResolvers();
  const fetch = ui.context.fetch;
  ui.context.fetch = () => beforeStart.promise;
  const oldPoll = ui.refresh();
  ui.context.fetch = fetch;
  ui.replies.backup_start = {status:"started"};
  await ui.click("backup-action");
  await ui.click("backup-action");
  ui.state.backup = {...idle, phase:"preparing"};
  beforeStart.resolve({ok:true, json:async () => ({...old, ...solo})});
  await oldPoll;
  assert.equal(ui.el("backup-error").textContent, "");
  assert.equal(ui.calls.filter(c => c.op === "backup_start").length, 2);
  assert.equal(ui.el("backup-action").textContent, "백업 멈추기");
  assert.deepEqual(ui.delays(), [1000]);
});

test("results, local calendar days and invalid or future timestamps", async () => {
  const ui = await desktop();
  const last = ui.el("backup-last"), message = ui.el("backup-message");
  for (const [stamp, expected] of [[at(0), /오늘/], [at(1), /어제/], [at(-1), /2027년 1월 1일 08:01$/],
                                   ["x".repeat(50000), /시간 확인 필요/]]) {
    ui.state.backup = {...idle, last_saved_at:stamp, result:{kind:"saved", message:"저장됨", at:at(1)}};
    await ui.refresh();
    assert.match(last.textContent, expected);
    assert.equal(message.textContent, "저장됨 · 2026년 12월 30일 08:01");
  }
  ui.state.backup.result = {kind:"failed", message:"오류 <b>失敗</b>", at:at(2)};
  await ui.refresh();
  assert.equal(message.className, "warning");
  assert.equal(message.textContent, "오류 <b>失敗</b> · 2026년 12월 29일 08:01");
  ui.state.backup.result = {kind:"unchanged", message:"변경 없음", at:at(1)};
  await ui.refresh();
  assert.doesNotMatch(message.className, /warning/);
  assert.match(message.textContent, /변경 없음/);
});

test("a status outage during a backup retries quietly and clears the warning on recovery", async () => {
  const ui = await desktop({...solo, backup:{...idle, phase:"preparing"}});
  const fetch = ui.context.fetch;
  ui.context.fetch = async () => { throw new Error("timeout"); };
  const field = ui.el("connection-password");
  field.focus();
  await ui.tick(1000);
  await ui.tick(1000);
  assert.equal(ui.document.activeElement, field);
  assert.equal(ui.el("banners").children.length, 1);
  assert.match(ui.el("banners").children[0].textContent, /앱 서버에 연결/);
  ui.context.fetch = fetch;
  ui.state.backup = idle;
  await ui.tick(1000);
  assert.equal(ui.el("banners").children.length, 0);
  assert.deepEqual(ui.delays(), [30000]);
});

test("copy uses the running server addresses, asks for the key on demand and never inserts a copied key", async () => {
  const ui = await desktop();
  assert.equal(ui.el("local-base").textContent, local.base_url);
  assert.equal(ui.el("local-mcp").textContent, local.mcp_url);
  await ui.click("copy-base");
  await ui.click("copy-mcp");
  assert.deepEqual(ui.calls.map(c => c.op), ["status"]);
  await ui.click("copy-key");
  assert.deepEqual(ui.calls.map(c => c.op), ["status","local_api_key"]);
  assert.deepEqual(ui.clipboard, [local.base_url,local.mcp_url,secret]);
  assert.equal(ui.el("copy-message").textContent, "키를 복사했습니다. 비밀번호처럼 다뤄 주세요.");
  assert.equal(ui.el("manual-copy").children.length, 0);
  assert.doesNotMatch(ui.card(), /synthetic/);
});

test("a refused clipboard selects a read-only field only until leaving, even with late replies", async () => {
  const ui = await desktop();
  const holder = ui.el("manual-copy");
  ui.context.navigator.clipboard.writeText = async () => { throw new Error("Denied"); };
  await ui.click("copy-key");
  const [field] = holder.children;
  assert.equal(field.value, secret);
  assert.ok(field.readOnly && field.selected);
  assert.equal(ui.document.activeElement, field);
  await ui.refresh();
  assert.equal(holder.children[0], field);
  const leaveAndReturn = () => { ui.context.switchPane("web"); ui.context.switchPane("status"); };
  leaveAndReturn();
  assert.equal(holder.children.length, 0);
  const response = Promise.withResolvers();
  ui.replies.local_api_key = response.promise;
  const request = ui.click("copy-key");
  leaveAndReturn();
  response.resolve({key:secret});
  await request;
  assert.equal(holder.children.length, 0);
  const write = Promise.withResolvers();
  ui.context.navigator.clipboard.writeText = () => write.promise;
  const late = ui.click("copy-key");
  await flush();
  leaveAndReturn();
  write.reject(new Error("Denied"));
  await late;
  assert.equal(holder.children.length, 0);
  assert.equal(ui.el("copy-message").textContent, "");
});

test("shutdown warns about a running backup, then closes as a local app and stops polling", async () => {
  const ui = await desktop({...solo, remote_connections_stop_with_app:true});
  await ui.click("shutdown");
  assert.equal(ui.questions[0], "이 앱의 원격 연결도 종료될 수 있습니다. 앱을 종료할까요?");
  for (const phase of ["preparing","uploading","cancelling"]) {
    ui.state.backup = {...idle, phase};
    await ui.refresh();
    await ui.click("shutdown");
    assert.equal(ui.questions.at(-1), "백업 중입니다. 종료하면 진행 중인 전송을 멈춥니다. 이미 저장된 백업은 그대로입니다. 앱을 종료할까요?");
  }
  assert.ok(ui.calls.every(c => c.op !== "shutdown"));
  ui.context.confirm = () => true;
  await ui.click("shutdown");
  assert.deepEqual(JSON.parse(ui.calls.at(-1).init.body), {confirm_remote_disconnect:true});
  assert.match(ui.results(), /앱 종료를 요청했어요/);
  assert.deepEqual(ui.delays(), []);
});
