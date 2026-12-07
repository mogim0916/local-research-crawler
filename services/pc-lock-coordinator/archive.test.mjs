import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { createHash } from "node:crypto";
import test from "node:test";
import { handleArchive } from "./archive.mjs";
import { handleLock } from "./core.mjs";

const KEY = "synthetic-only-archive-service-key-0123456789";
const digest = bytes => createHash("sha256").update(bytes).digest("hex");
const KEY_HASH = digest(KEY);
const KID = "c".repeat(64);
const A = { owner_id: "a".repeat(32), proof: "A".repeat(43), device_label: "Synthetic PC A" };
const B = { owner_id: "b".repeat(32), proof: "B".repeat(43), device_label: "Synthetic PC B" };
const PART_SIZE = 8388608;

function environment() {
  const sql = new DatabaseSync(":memory:");
  sql.exec(readFileSync(new URL("./schema.sql", import.meta.url), "utf8"));
  let failQuery = null;
  const db = {
    sql,
    failWith(value) { failQuery = value; },
    prepare(query) {
      let args = [];
      const run = all => {
        if (failQuery?.(query)) throw new Error("synthetic secret SQL failure");
        return all ? sql.prepare(query).all(...args) : sql.prepare(query).get(...args) || null;
      };
      return { bind(...values) { args = values; return this; }, first: async () => run(false),
        all: async () => ({ results: run(true) }), run: async () => ({ results: run(true) }) };
    },
    async batch(statements) {
      sql.exec("BEGIN IMMEDIATE");
      try {
        const results = [];
        for (const statement of statements) results.push(await statement.all());
        sql.exec("COMMIT");
        return results;
      } catch (error) { sql.exec("ROLLBACK"); throw error; }
    },
  };
  const stored = new Map();
  const bucket = { puts: 0, beforePut: null, afterPut: null, afterGet: null,
    async put(key, data) {
      this.puts++;
      await this.beforePut?.();
      stored.set(key, new Uint8Array(data));
      await this.afterPut?.();
      return { key };
    },
    async get(key) {
      const bytes = stored.get(key);
      await this.afterGet?.();
      return bytes ? { size: bytes.byteLength, body: new Blob([bytes]).stream() } : null;
    },
  };
  return { db, bucket, close: () => sql.close() };
}

function request(path, body, { method = "POST", actor = A, generation = 1, headers = {}, ...overrides } = {}) {
  const binary = body instanceof Uint8Array;
  return new Request(`https://private.test/api/v2/${path}`, {
    method, headers: {
      authorization: `Bearer ${KEY}`, "content-type": binary ? "application/octet-stream" : "application/json",
      "x-lrc-owner": actor.owner_id, "x-lrc-proof": actor.proof, "x-lrc-generation": String(generation),
      ...(binary ? { "x-lrc-part-sha256": digest(body) } : {}), ...headers,
    }, ...(method === "GET" ? {} : { body: binary ? body : JSON.stringify(body) }), ...overrides,
  });
}

async function call(env, path, body, options) {
  const response = await handleArchive(request(path, body, options), env.db, env.bucket, KEY_HASH);
  const value = response.headers.get("content-type")?.startsWith("application/json") ? await response.json() : new Uint8Array(await response.arrayBuffer());
  return { status: response.status, value };
}

async function claim(env, actor = A) {
  const result = await call(env, "lock/claim", actor);
  assert.equal(result.status, 200);
  return result.value;
}

function metadata(id, data, kind = "snapshot", key_id = KID) {
  return { object_id: id.repeat(32), kind, key_id, total_size: data.length,
    part_count: Math.ceil(data.length / PART_SIZE), sha256: digest(data) };
}

async function object(env, id = "1", data = new Uint8Array([1, 2, 3]), options = {}, kind = "snapshot") {
  const v = metadata(id, data, kind);
  assert.equal((await call(env, "archive/objects", v, options)).status, 200);
  const parts = [];
  for (let idx = 0; idx < v.part_count; idx++) {
    const bytes = data.slice(idx * PART_SIZE, (idx + 1) * PART_SIZE);
    assert.equal((await call(env, `archive/objects/${v.object_id}/parts/${idx}`, bytes, { ...options, method: "PUT" })).status, 200);
    parts.push(`${idx}:${digest(bytes)}\n`);
  }
  const parts_digest = digest(parts.join(""));
  assert.equal((await call(env, `archive/objects/${v.object_id}/seal`, { parts_digest }, options)).status, 200);
  return { ...v, parts_digest };
}

const commit = (obj, revision = 0, packs = []) => ({ object_id: obj.object_id, key_id: obj.key_id, expected_revision: revision, pack_ids: packs });

test("ciphertext round trip, open metadata resume, sealed metadata and head DTO", async () => {
  const env = environment();
  try {
    assert.deepEqual(await claim(env), { status: "owned", generation: 1, automatic_takeover: false, library: null });
    const v = metadata("1", new Uint8Array([1, 2, 3]));
    assert.equal((await call(env, "archive/objects", v)).status, 200);
    const open = await call(env, `archive/objects/${v.object_id}`, null, { method: "GET" });
    assert.equal(open.status, 200);
    assert.equal(open.value.object.state, "open");
    assert.deepEqual(open.value.parts, []);
    assert.equal((await call(env, `archive/objects/${v.object_id}/parts/0`, null, { method: "GET" })).status, 409);
    const sealed = await object(env);
    const read = await call(env, `archive/objects/${sealed.object_id}`, null, { method: "GET" });
    assert.equal(read.value.object.state, "sealed");
    assert.deepEqual(read.value.parts, [{ idx: 0, sha256: sealed.sha256, size: 3 }]);
    assert.deepEqual((await call(env, `archive/objects/${sealed.object_id}/parts/0`, null, { method: "GET" })).value, new Uint8Array([1, 2, 3]));
    const result = await call(env, "archive/commit", commit(sealed));
    assert.equal(result.status, 200);
    assert.equal(result.value.library.head_revision, 1);
    assert.equal(result.value.library.head_kind, "seed");
    assert.match(result.value.library.updated_at, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/);
    assert.match(read.value.object.created_at, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/);
    assert.equal(result.value.already_committed, false);
    assert.equal((await call(env, "archive/commit", commit(sealed))).value.already_committed, true);
    assert.deepEqual((await call(env, "archive/library", null, { method: "GET" })).value, { library: result.value.library });
  } finally { env.close(); }
});

test("R2 acknowledgment precedes D1 part; failed R2 leaves no row", async () => {
  const env = environment();
  try {
    await claim(env);
    const data = new Uint8Array([4]);
    const v = metadata("1", data);
    await call(env, "archive/objects", v);
    env.bucket.beforePut = () => assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_parts").get().n, 0);
    env.bucket.afterPut = () => assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_parts").get().n, 0);
    assert.equal((await call(env, `archive/objects/${v.object_id}/parts/0`, data, { method: "PUT" })).status, 200);
    assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_parts").get().n, 1);
    await call(env, "archive/objects", metadata("2", data));
    env.bucket.beforePut = () => { throw new Error("private R2 error"); };
    assert.deepEqual(await call(env, `archive/objects/${"2".repeat(32)}/parts/0`, data, { method: "PUT" }), { status: 503, value: { error: "unavailable" } });
    assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_parts").get().n, 1);
  } finally { env.close(); }
});

test("generation changes while R2 put is pending reject late D1 insert", async () => {
  const env = environment();
  try {
    await claim(env);
    const data = new Uint8Array([1]);
    const v = metadata("1", data);
    await call(env, "archive/objects", v);
    env.bucket.afterPut = async () => { assert.equal((await claim(env)).generation, 2); };
    const result = await call(env, `archive/objects/${v.object_id}/parts/0`, data, { method: "PUT" });
    assert.equal(result.status, 409);
    assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_parts").get().n, 0);
    assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_library").get().n, 0);
  } finally { env.close(); }
});

test("all idempotent successes fence stale generations and previous owners", async () => {
  const env = environment();
  try {
    await claim(env);
    const sealed = await object(env);
    const data = new Uint8Array([1, 2, 3]);
    await call(env, "archive/commit", commit(sealed));
    assert.equal((await call(env, `archive/objects/${sealed.object_id}/parts/0`, data, { method: "PUT" })).value.already_uploaded, true);
    assert.equal(env.bucket.puts, 1);
    assert.equal((await claim(env)).generation, 2);
    const attempts = [
      ["archive/objects", metadata("1", data)],
      [`archive/objects/${sealed.object_id}/parts/0`, data, { method: "PUT" }],
      [`archive/objects/${sealed.object_id}/seal`, { parts_digest: sealed.parts_digest }],
      ["archive/commit", commit(sealed)],
      [`archive/objects/${sealed.object_id}`, null, { method: "GET" }],
    ];
    for (const args of attempts) assert.equal((await call(env, ...args)).status, 409);
    assert.equal((await call(env, "lock/release", { owner_id: A.owner_id, proof: A.proof, generation: 2, key_id: KID, known_revision: 1 })).status, 200);
    const b = await claim(env, B);
    assert.equal(b.generation, 3);
    for (const [path, data, options] of attempts) assert.equal((await call(env, path, data, { ...options, generation: 2 })).status, 409);
    // A new current owner can read sealed shared bytes, never mutate A's objects.
    assert.equal((await call(env, `archive/objects/${sealed.object_id}`, null, { method: "GET", actor: B, generation: 3 })).status, 200);
    assert.equal((await call(env, "archive/objects", metadata("1", data), { actor: B, generation: 3 })).status, 409);
  } finally { env.close(); }
});

test("8 MiB limit, final part sizes and SHA are enforced before R2", async () => {
  const env = environment();
  try {
    await claim(env);
    const data = new Uint8Array(PART_SIZE);
    const v = metadata("1", data);
    await call(env, "archive/objects", v);
    assert.equal((await call(env, `archive/objects/${v.object_id}/parts/0`, data, { method: "PUT" })).status, 200);
    assert.equal(env.bucket.puts, 1);
    for (const [bad, headers, code] of [
      [new Uint8Array(PART_SIZE + 1), {}, 413],
      [new Uint8Array(PART_SIZE - 1), {}, 400],
      [data, { "x-lrc-part-sha256": "f".repeat(64) }, 400],
      [data, { "content-length": String(PART_SIZE + 1) }, 413],
    ]) assert.equal((await call(env, `archive/objects/${v.object_id}/parts/0`, bad, { method: "PUT", headers })).status, code);
    assert.equal(env.bucket.puts, 1);
    const large = new Uint8Array(PART_SIZE + 1);
    await call(env, "archive/objects", metadata("2", large));
    assert.equal((await call(env, `archive/objects/${"2".repeat(32)}/parts/0`, new Uint8Array([0]), { method: "PUT" })).status, 400);
    const sealed = await object(env, "2", large);
    assert.equal(sealed.part_count, 2);
  } finally { env.close(); }
});

test("bad metadata, extra fields, duplicate pack IDs and JSON budgets reject", async () => {
  const env = environment();
  try {
    await claim(env);
    const v = metadata("1", new Uint8Array([1]));
    for (const bad of [null, [], { ...v, extra: 1 }, { ...v, total_size: 0 }, { ...v, part_count: 4097 },
      { ...v, total_size: 34359738369 }, { ...v, total_size: 268435457, part_count: 33, kind: "pack" },
      { ...v, part_count: 2 }, { ...v, sha256: "bad" }, { ...v, key_id: "bad" }])
      assert.equal((await call(env, "archive/objects", bad)).status, 400);
    assert.equal((await call(env, "archive/objects", { ...v, extra: "x".repeat(262144) })).status, 413);
    const sealed = await object(env);
    assert.equal((await call(env, "archive/commit", commit(sealed, 0, ["2".repeat(32), "2".repeat(32)]))).status, 400);
    assert.equal((await call(env, "archive/commit", commit(sealed, 0, ["2".repeat(32)]))).status, 409);
  } finally { env.close(); }
});

test("sealed objects and existing parts cannot be changed, invalid digest cannot seal", async () => {
  const env = environment();
  try {
    await claim(env);
    const data = new Uint8Array([1, 2, 3]);
    const v = metadata("1", data);
    await call(env, "archive/objects", v);
    assert.equal((await call(env, `archive/objects/${v.object_id}/seal`, { parts_digest: digest("") })).status, 409);
    const sealed = await object(env);
    assert.equal((await call(env, `archive/objects/${v.object_id}/parts/0`, new Uint8Array([3, 2, 1]), { method: "PUT" })).status, 409);
    assert.equal((await call(env, "archive/objects", { ...v, sha256: digest("other") })).status, 409);
    assert.equal((await call(env, `archive/objects/${v.object_id}/seal`, { parts_digest: digest("other") })).status, 409);
    assert.equal((await call(env, `archive/objects/${v.object_id}/seal`, { parts_digest: sealed.parts_digest })).status, 200);
    assert.equal(env.bucket.puts, 1);
  } finally { env.close(); }
});

test("app authentication, any Origin and query reject without DB, unread body cancels", async () => {
  const badDB = { prepare() { throw new Error("must not reach DB"); } };
  for (const [headers, suffix, code] of [
    [{ authorization: "" }, "", 401], [{ authorization: `Bearer ${KEY_HASH}` }, "", 401],
    [{ origin: "https://private.test" }, "", 403], [{ origin: "https://other.test" }, "", 403],
    [{}, "?secret=unwanted", 404], [{}, "?", 404],
  ]) {
    let cancelled = false;
    const stream = new ReadableStream({ cancel() { cancelled = true; } });
    const input = request(`archive/objects${suffix}`, null, { body: stream, duplex: "half", headers });
    const response = await handleArchive(input, badDB, null, KEY_HASH);
    assert.equal(response.status, code);
    assert.equal(cancelled, true);
  }
});

test("failed claim batch cannot authorize based on the returned library", async () => {
  const env = environment();
  try {
    await claim(env);
    const sealed = await object(env);
    await call(env, "archive/commit", commit(sealed));
    assert.equal((await call(env, "lock/claim", B)).status, 409);
    env.db.failWith(query => query.includes("SELECT key_id,head_revision"));
    assert.equal((await call(env, "lock/claim", A)).status, 503);
    // A batch failure rolls back the preceding generation increment.
    assert.equal(env.db.sql.prepare("SELECT generation FROM runtime_slot").get().generation, 1);
  } finally { env.close(); }
});

test("D1 errors after R2 put preserve head and allow a safe content-addressed retry", async () => {
  const env = environment();
  try {
    await claim(env);
    const data = new Uint8Array([1]);
    const v = metadata("1", data);
    await call(env, "archive/objects", v);
    env.db.failWith(query => query.startsWith("INSERT INTO archive_parts"));
    const put = () => call(env, `archive/objects/${v.object_id}/parts/0`, data, { method: "PUT" });
    assert.equal((await put()).status, 503);
    assert.equal(env.db.sql.prepare("SELECT count(*) AS n FROM archive_parts").get().n, 0);
    env.db.failWith(null);
    assert.equal((await put()).status, 200);
    assert.equal((await put()).value.already_uploaded, true);
    assert.equal(env.bucket.puts, 2);
  } finally { env.close(); }
});

test("v2 release requires latest known revision and legacy release/claim stop after seed", async () => {
  const env = environment();
  try {
    await claim(env);
    const sealed = await object(env);
    await call(env, "archive/commit", commit(sealed));
    const release = { owner_id: A.owner_id, proof: A.proof, generation: 1, key_id: KID, known_revision: 1 };
    for (const body of [{ ...release, known_revision: 0 }, { ...release, key_id: null }, { ...release, key_id: "f".repeat(64) }])
      assert.equal((await call(env, "lock/release", body)).status, 409);
    const legacy = async (action, body) => handleLock(new Request(`https://private.test/api/lock/${action}`, {
      method: "POST", headers: { authorization: `Bearer ${KEY}`, "content-type": "application/json" }, body: JSON.stringify(body),
    }), env.db, KEY_HASH);
    assert.equal((await legacy("claim", A)).status, 409);
    assert.equal((await legacy("release", { owner_id: A.owner_id, proof: A.proof, generation: 1 })).status, 409);
    assert.equal((await legacy("verify", { owner_id: A.owner_id, proof: A.proof, generation: 1 })).status, 200);
    assert.equal((await call(env, "lock/release", release)).status, 200);
    assert.equal((await legacy("claim", B)).status, 409);
    assert.equal((await claim(env, B)).generation, 2);
  } finally { env.close(); }
});

test("wrong-key open objects cannot upload after a different key initializes the library", async () => {
  const env = environment();
  try {
    await claim(env);
    const data = new Uint8Array([8]);
    const badKey = metadata("2", data, "pack", "d".repeat(64));
    assert.equal((await call(env, "archive/objects", badKey)).status, 200);
    const snapshot = await object(env);
    assert.equal((await call(env, "archive/commit", commit(snapshot))).status, 200);
    const puts = env.bucket.puts;
    assert.equal((await call(env, `archive/objects/${badKey.object_id}/parts/0`, data, { method: "PUT" })).status, 409);
    assert.equal((await call(env, "archive/objects", badKey)).status, 409);
    assert.equal(env.bucket.puts, puts);
  } finally { env.close(); }
});

test("open metadata is private to its owner; current next owner reads sealed objects", async () => {
  const env = environment();
  try {
    await claim(env);
    const open = metadata("2", new Uint8Array([5]));
    assert.equal((await call(env, "archive/objects", open)).status, 200);
    const sealed = await object(env);
    assert.equal((await call(env, "lock/release", { owner_id: A.owner_id, proof: A.proof, generation: 1, key_id: null, known_revision: 0 })).status, 200);
    await claim(env, B);
    const options = { method: "GET", actor: B, generation: 2 };
    assert.equal((await call(env, `archive/objects/${open.object_id}`, null, options)).status, 409);
    assert.equal((await call(env, `archive/objects/${sealed.object_id}`, null, options)).status, 200);
  } finally { env.close(); }
});

test("ownership changed during R2 get does not return a stale download", async () => {
  const env = environment();
  try {
    await claim(env);
    const sealed = await object(env);
    env.bucket.afterGet = async () => { await claim(env); };
    assert.equal((await call(env, `archive/objects/${sealed.object_id}/parts/0`, null, { method: "GET" })).status, 409);
  } finally { env.close(); }
});
