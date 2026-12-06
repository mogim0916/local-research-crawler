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
