import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { createHash } from "node:crypto";
import test from "node:test";
import { handleLock } from "./core.mjs";

const KEY = "synthetic-only-coordinator-access-key-0123456789";
const KEY_HASH = createHash("sha256").update(KEY).digest("hex");
const A = { owner_id: "a".repeat(32), proof: "A".repeat(43), device_label: "Synthetic PC A" };
const B = { owner_id: "b".repeat(32), proof: "B".repeat(43), device_label: "Synthetic PC B" };

test("stored API digest is not itself an authentication credential", async () => {
  const input = request("claim", A, { headers: {
    authorization: `Bearer ${KEY_HASH}`, "content-type": "application/json",
  }});
  assert.equal((await handleLock(input, null, KEY_HASH)).status, 401);
});

function database() {
  const sql = new DatabaseSync(":memory:");
  sql.exec(readFileSync(new URL("./schema.sql", import.meta.url), "utf8"));
  let calls = 0;
  return { close: () => sql.close(), get calls() { return calls; },
    prepare(query) {
      calls++;
      const stmt = sql.prepare(query);
      return { first: async () => stmt.get() || null,
        bind: (...args) => ({ first: async () => stmt.get(...args) || null }) };
    }};
}

function request(action, body, overrides = {}) {
  const method = action === "status" ? "GET" : "POST";
  return new Request(`https://private.test/api/lock/${action}`, {
    method, headers: { authorization: `Bearer ${KEY}`, "content-type": "application/json" },
    ...(method === "POST" ? { body: JSON.stringify(body) } : {}), ...overrides,
  });
}

test("recovered execution rotates generation and fences delayed old release", async () => {
  const db = database();
  try {
    const call = async (action, body) => {
      const response = await handleLock(request(action, body), db, KEY_HASH);
      return [response.status, await response.json()];
    };
    const [code, first] = await call("claim", A);
    assert.equal(code, 200);
    assert.equal(first.generation, 1);
    const recovered = (await call("claim", A))[1];
    assert.equal(recovered.generation, first.generation + 1);
    const staleA = { owner_id: A.owner_id, proof: A.proof, generation: 1 };
    assert.equal((await call("release", staleA))[0], 409);
    assert.equal((await call("claim", B))[0], 409);
    assert.equal((await call("release", { ...B, device_label: undefined, generation: 1 }))[0], 409);
    const proofA = { owner_id: A.owner_id, proof: A.proof, generation: recovered.generation };
    assert.equal((await call("verify", proofA))[0], 200);
    const status = (await call("status"))[1];
    assert.equal(status.active, true);
    assert.equal(status.automatic_takeover, false);
    assert.ok(!JSON.stringify(status).includes(A.proof));
    assert.ok(!JSON.stringify(status).includes(A.owner_id));
    assert.equal((await call("release", proofA))[0], 200);
    assert.equal((await call("claim", B))[1].generation, 3);
    assert.equal((await call("verify", proofA))[0], 409);
    assert.equal((await call("release", proofA))[0], 409);
  } finally { db.close(); }
});

test("authentication, origin and invalid body reject before SQL", async () => {
  const db = database();
  try {
    const missing = request("claim", A, { headers: { "content-type": "application/json" } });
    assert.equal((await handleLock(missing, db, KEY_HASH)).status, 401);
    const origin = request("claim", A, { headers: {
      authorization: `Bearer ${KEY}`, "content-type": "application/json", origin: "https://outside.test",
    }});
    assert.equal((await handleLock(origin, db, KEY_HASH)).status, 403);
    for (const body of [[], null, { ...A, extra: true }, { ...A, proof: "bad" }, { ...A, device_label: "bad\nlabel" }])
      assert.equal((await handleLock(request("claim", body), db, KEY_HASH)).status, 400);
    assert.equal(db.calls, 0);
  } finally { db.close(); }
});

test("oversized streamed body is cancelled without SQL or content echo", async () => {
  const db = database();
  let cancelled = false;
  try {
    const body = new ReadableStream({
      start(controller) { controller.enqueue(new Uint8Array(4097).fill(65)); },
      cancel() { cancelled = true; },
    });
    const input = request("claim", undefined, { body, duplex: "half" });
    const response = await handleLock(input, db, KEY_HASH);
    assert.equal(response.status, 413);
    assert.equal(cancelled, true);
    assert.equal(db.calls, 0);
    assert.deepEqual(await response.json(), { error: "invalid_body" });
  } finally { db.close(); }
});

test("database failures return no query, parameters or proof", async () => {
  const db = { prepare() { throw new Error(`private SQL ${A.proof}`); } };
  const response = await handleLock(request("claim", A), db, KEY_HASH);
  assert.equal(response.status, 503);
  assert.deepEqual(await response.json(), { error: "unavailable" });
});

test("early rejection cancels an unread body without draining it", async () => {
  const db = database();
  try {
    for (const [overrides, expected] of [
      [{ headers: { "content-type": "application/json" } }, 401],
      [{ headers: { authorization: `Bearer ${KEY}`, origin: "https://foreign.test" } }, 403],
      [{ method: "PUT" }, 405],
      [{ headers: { authorization: `Bearer ${KEY}`, "content-type": "text/plain" } }, 400],
      [{ headers: { authorization: `Bearer ${KEY}`, "content-type": "application/json", "content-length": "999999" } }, 413],
    ]) {
      let cancelled = false;
      const body = new ReadableStream({
        start(controller) { controller.enqueue(new Uint8Array([65])); },
        cancel() { cancelled = true; },
      });
      const input = request("claim", undefined, { body, duplex: "half", ...overrides });
      const response = await handleLock(input, db, KEY_HASH);
      assert.equal(response.status, expected);
      assert.equal(cancelled, true);
      assert.equal(db.calls, 0);
    }
  } finally { db.close(); }
});

test("small rejected bodies are consumed and stalled senders are cancelled", { timeout: 2000 }, async () => {
  const db = database();
  try {
    const input = request("claim", undefined, { body: "{}", headers: {
      "content-type": "application/json", "content-length": "2",
    }});
    assert.equal((await handleLock(input, db, KEY_HASH)).status, 401);
    assert.equal(input.bodyUsed, true);
    let cancelled = false;
    const stalled = new ReadableStream({
      start(controller) { controller.enqueue(new Uint8Array([65])); },
      cancel() { cancelled = true; },
    });
    const slow = request("claim", undefined, { body: stalled, duplex: "half", headers: {
      "content-type": "application/json", "content-length": "2",
    }});
    assert.equal((await handleLock(slow, db, KEY_HASH)).status, 401);
    assert.equal(cancelled, true);
    assert.equal(db.calls, 0);
  } finally { db.close(); }
});

test("oversized input stays rejected while bounded transport cleanup permits reuse", async () => {
  const db = database();
  try {
    const input = request("claim", undefined, { body: "A".repeat(4097), headers: {
      authorization: `Bearer ${KEY}`, "content-type": "application/json", "content-length": "4097",
    }});
    assert.equal((await handleLock(input, db, KEY_HASH)).status, 413);
    assert.equal(input.bodyUsed, true);
    assert.equal(db.calls, 0);
  } finally { db.close(); }
});

test("an uncooperative cancellation cannot hold an authentication response", { timeout: 2000 }, async () => {
  const stream = new ReadableStream({ cancel() { return new Promise(() => {}); } });
  const input = request("claim", undefined, { body: stream, duplex: "half", headers: {} });
  assert.equal((await handleLock(input, null, KEY_HASH)).status, 401);
});
