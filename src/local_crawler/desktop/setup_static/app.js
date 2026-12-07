"use strict";
const byId = id => document.getElementById(id);
const form = byId("setup-form");
const fileInput = byId("activation-file");
const passwordInput = byId("activation-password");
const importButton = byId("import-button");
const cancelButton = byId("cancel-button");
const message = byId("message");
let session = null;
let busy = false;
let finished = false;
const importError = "가져오지 못했습니다. 연결 설정 파일과 암호를 다시 확인해 주세요.";

function clearInputs() {
  fileInput.value = "";
  passwordInput.value = "";
}
function setBusy(value) {
  busy = value;
  fileInput.disabled = value || finished;
  passwordInput.disabled = value || finished;
  importButton.disabled = value || finished || !session;
  cancelButton.disabled = value || finished || !session;
}
async function api(operation, body) {
  const response = await fetch("/ui/api/" + operation, {
    method: "POST", credentials: "omit", cache: "no-store",
    headers: {"Content-Type": "application/json", "X-LRC-Session": session},
    body: JSON.stringify(body)
  });
  if (!response.ok) throw new Error(importError);
  return response.json();
}
async function bootstrap() {
  const url = new URL(window.location.href);
  let code = url.searchParams.get("b");
  history.replaceState(null, "", "/");
  try {
    if (!code) throw new Error();
    const response = await fetch("/ui/api/session", {
      method: "POST", credentials: "omit", cache: "no-store",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({code})
    });
    if (!response.ok) throw new Error();
    session = (await response.json()).session;
    const status = await api("status", {});
    if (status.connection_repair === true) {
      byId("setup-title").textContent = "이 PC의 연결 인증을 복구해요";
      byId("setup-introduction").textContent = "같은 연구실에서 새로 내보낸 연결 설정 파일과 암호를 가져와 주세요.";
      byId("setup-notice").textContent = "기기 신원과 실행 권한 기록을 보존해 인증값을 고칩니다. 기존 암호화 설정도 보존합니다. 다른 연구실로 옮기는 파일은 이 복구 화면에서 사용할 수 없어요.";
    }
    message.textContent = "파일과 암호를 입력해 연결 설정을 가져와 주세요.";
  } catch (_) {
    message.textContent = "설정 화면을 다시 열어 주세요. 바탕화면이나 시작 메뉴의 앱 아이콘을 누르면 됩니다.";
  } finally {
    code = null;
    setBusy(false);
  }
}
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || finished || !session) return;
  setBusy(true);
  let file = fileInput.files[0];
  let activation = null;
  let password = passwordInput.value;
  let payload = null;
  passwordInput.value = "";
  try {
    if (!file || !/\.json$/i.test(file.name) || file.size === 0 || file.size > 48 * 1024
        || password.length < 12 || password.length > 1024) throw new Error();
    activation = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
    payload = {activation, password};
    clearInputs();
    message.textContent = "이 PC에 연결 설정을 안전하게 저장하고 있습니다…";
    const result = await api("connection_import", payload);
    if (result.configured !== true) throw new Error();
    finished = true;
    session = null;
    message.textContent = "연결 설정을 저장했습니다. 새 연구실 화면이 곧 열립니다. 이 설정 창은 닫아도 됩니다.";
  } catch (_) {
    message.textContent = importError;
  } finally {
    if (payload) { payload.activation = ""; payload.password = ""; }
    payload = null;
    activation = null;
    password = null;
    file = null;
    clearInputs();
    setBusy(false);
  }
});
cancelButton.addEventListener("click", async () => {
  if (busy || finished || !session) return;
  clearInputs();
  setBusy(true);
  try {
    await api("shutdown", {});
    finished = true;
    session = null;
    message.textContent = "설정을 취소했습니다. 이 창을 닫아 주세요. 나중에 앱 아이콘으로 다시 시작할 수 있습니다.";
  } catch (_) {
    message.textContent = "설정 화면에 연결할 수 없습니다. 창을 닫고 앱 아이콘으로 다시 열어 주세요.";
  } finally {
    setBusy(false);
  }
});
window.addEventListener("pagehide", () => { clearInputs(); session = null; });
clearInputs();
bootstrap();
