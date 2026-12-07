// Server sees ciphertext only. Every successful operation is fenced by the
// current runtime owner, including retries and reads of existing objects.
import { authorized, hash, reply, readBody, validBody, discardUnreadBody, queries as lockQueries } from "./core.mjs";
import queries from "./archive-queries.json" with { type: "json" };
export { queries };

const PART_SIZE = 8 * 1024 * 1024;
const MAX_OBJECT = 32 * 1024 ** 3;
const HEX32 = /^[0-9a-f]{32}$/;
const HEX64 = /^[0-9a-f]{64}$/;
const natural = n => Number.isSafeInteger(n) && n >= 0;
const exact = (v, keys) => v && typeof v === "object" && !Array.isArray(v)
  && Object.keys(v).length === keys.length && keys.every(k => Object.hasOwn(v, k));
const fail = () => reply(409, { error: "not_owned_or_conflict" });
const first = (db, sql, args = []) => db.prepare(sql).bind(...args).first();
const results = result => result?.results || [];

function credentials(request) {
  const owner = request.headers.get("x-lrc-owner") || "";
  const proof = request.headers.get("x-lrc-proof") || "";
  const generation = request.headers.get("x-lrc-generation") || "";
  if (!HEX32.test(owner) || !/^[A-Za-z0-9_-]{43}$/.test(proof)
      || !/^[1-9][0-9]{0,15}$/.test(generation) || !Number.isSafeInteger(Number(generation))) return null;
  return { owner, proof, generation: Number(generation) };
}

async function body(request, limit = 256 * 1024) {
  try { return { value: await readBody(request, limit) }; }
  catch (error) { return { error: reply(error.message === "too_large" ? 413 : 400, { error: "invalid_body" }) }; }
}

async function bytes(request) {
  if ((request.headers.get("content-type") || "").split(";", 1)[0].trim().toLowerCase() !== "application/octet-stream"
      || request.headers.has("content-encoding")) throw new Error("invalid_body");
  const length = request.headers.get("content-length");
  if (length && (!/^\d+$/.test(length) || Number(length) > PART_SIZE)) throw new Error("too_large");
  if (!request.body) throw new Error("invalid_body");
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      size += next.value.byteLength;
      if (size > PART_SIZE) throw new Error("too_large");
      chunks.push(next.value);
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  if (!size || (length && Number(length) !== size)) throw new Error("invalid_body");
  const output = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { output.set(chunk, offset); offset += chunk.length; }
  return output;
}

async function sha256(value) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", value)),
    n => n.toString(16).padStart(2, "0")).join("");
}

async function lock(request, db, action) {
  const parsed = await body(request, 4096);
  if (parsed.error) return parsed.error;
  const v = parsed.value;
  if (action === "claim") {
    if (!validBody(v, "claim")) return reply(400, { error: "invalid_body" });
    // D1 batch is atomic; only the modifying claim result grants authority.
    const batch = await db.batch([
      db.prepare(lockQueries.claim_v2).bind(v.owner_id, await hash(v.proof), v.device_label),
      db.prepare(queries.library),
    ]);
    const claimed = results(batch[0])[0];
    if (!claimed) return reply(409, { error: "in_use", automatic_takeover: false });
    return reply(200, { status: "owned", generation: claimed.generation,
      automatic_takeover: false, library: results(batch[1])[0] || null });
  }
  if (!exact(v, ["owner_id", "proof", "generation", "key_id", "known_revision"])
      || !validBody({ owner_id: v.owner_id, proof: v.proof, generation: v.generation }, "release")
      || !(v.key_id === null || (typeof v.key_id === "string" && HEX64.test(v.key_id)))
      || !natural(v.known_revision)) return reply(400, { error: "invalid_body" });
  const row = await first(db, lockQueries.release_v2,
    [v.owner_id, await hash(v.proof), v.generation, v.key_id, v.known_revision]);
  return row ? reply(200, { status: "released", generation: row.generation, automatic_takeover: false }) : fail();
}

async function core(request, db, bucket, apiKeyHash) {
  if (!await authorized(request, apiKeyHash)) return reply(401, { error: "unauthorized" });
  if (request.headers.has("origin")) return reply(403, { error: "origin_not_allowed" });
  const url = new URL(request.url);
  if (url.href.includes("?")) return reply(404, { error: "not_found" });
  const lockMatch = /^\/api\/v2\/lock\/(claim|release)$/.exec(url.pathname);
  const match = /^\/api\/v2\/archive\/(library|objects|commit|objects\/([0-9a-f]{32})(?:\/(seal|parts\/([0-9]{1,4})))?)$/.exec(url.pathname);
  if (!lockMatch && !match) return reply(404, { error: "not_found" });
  const route = lockMatch ? "lock" : match[1];
  const idxText = match?.[4];
  const method = route === "lock" || route === "objects" || route === "commit" || match?.[3] === "seal" ? "POST" : "GET";
  if (request.method !== method && !(idxText !== undefined && request.method === "PUT"))
    return reply(405, { error: "method_not_allowed" });
  if (!db) return reply(503, { error: "unavailable" });
  if (lockMatch) return lock(request, db, lockMatch[1]);
  const credential = credentials(request);
  if (!credential) return reply(400, { error: "invalid_credentials" });
  const fence = [credential.owner, await hash(credential.proof), credential.generation];
  if (!await first(db, queries.owned, fence)) return fail();
  if (route === "library") {
    // Read both in an atomic batch so a concurrent release cannot turn a stale
    // read into a successful library response.
    const rows = await db.batch([db.prepare(queries.owned).bind(...fence), db.prepare(queries.library)]);
    return results(rows[0])[0] ? reply(200, { library: results(rows[1])[0] || null }) : fail();
  }
  if (route === "objects") {
    const parsed = await body(request);
    if (parsed.error) return parsed.error;
    const v = parsed.value;
    if (!exact(v, ["object_id", "kind", "key_id", "total_size", "part_count", "sha256"])
        || typeof v.object_id !== "string" || !HEX32.test(v.object_id)
        || !["snapshot", "pack"].includes(v.kind) || typeof v.key_id !== "string" || !HEX64.test(v.key_id)
        || typeof v.sha256 !== "string" || !HEX64.test(v.sha256)
        || !natural(v.total_size) || v.total_size < 1 || v.total_size > MAX_OBJECT
        || (v.kind === "pack" && v.total_size > 256 * 1024 ** 2)
        || !natural(v.part_count) || v.part_count < 1 || v.part_count > 4096
        || v.part_count !== Math.ceil(v.total_size / PART_SIZE)) return reply(400, { error: "invalid_body" });
    const row = await first(db, queries.register, [...fence, v.object_id, v.kind, v.key_id, v.part_count, v.total_size, v.sha256]);
    return row ? reply(200, { object_id: row.object_id }) : fail();
  }
  if (route === "commit") {
    const parsed = await body(request);
    if (parsed.error) return parsed.error;
    const v = parsed.value;
    if (!exact(v, ["object_id", "key_id", "expected_revision", "pack_ids"])
        || typeof v.object_id !== "string" || !HEX32.test(v.object_id)
        || typeof v.key_id !== "string" || !HEX64.test(v.key_id)
        || !natural(v.expected_revision) || v.expected_revision >= Number.MAX_SAFE_INTEGER
        || !Array.isArray(v.pack_ids) || v.pack_ids.some(x => typeof x !== "string" || !HEX32.test(x))
        || new Set(v.pack_ids).size !== v.pack_ids.length) return reply(400, { error: "invalid_body" });
    const args = [...fence, v.object_id, v.key_id, v.expected_revision, JSON.stringify(v.pack_ids)];
    const changed = await first(db, queries.commit, args);
    if (changed) return reply(200, { library: changed, already_committed: false });
    const existing = await first(db, queries.committed, args);
    return existing ? reply(200, { library: existing, already_committed: true }) : fail();
  }
  const id = match[2];
  const args = [...fence, id];
  const object = await first(db, queries.object, args);
  if (!object) return fail();
  if (match[3] === undefined) {
    if (object.state !== "sealed" && object.owner_id !== credential.owner) return fail();
    const parts = results(await db.prepare(queries.parts).bind(...args).all());
    // The second read is fenced too: no success after ownership has changed.
    if (!await first(db, queries.owned, fence)) return fail();
    return reply(200, { object, parts });
  }
  if (match[3] === "seal") {
    const parsed = await body(request);
    if (parsed.error) return parsed.error;
    const v = parsed.value;
    if (!exact(v, ["parts_digest"]) || typeof v.parts_digest !== "string" || !HEX64.test(v.parts_digest))
      return reply(400, { error: "invalid_body" });
    if (object.owner_id !== credential.owner) return fail();
    const parts = results(await db.prepare(queries.parts).bind(...args).all());
    if (parts.length !== object.part_count || parts.reduce((s, p) => s + p.size, 0) !== object.total_size
        || parts.some((p, i) => p.idx !== i || p.size !== (i === parts.length - 1 ? object.total_size - i * PART_SIZE : PART_SIZE))
        || await hash(parts.map(p => `${p.idx}:${p.sha256}\n`).join("")) !== v.parts_digest) return fail();
    const sealed = await first(db, queries.seal, [...args, v.parts_digest]);
    return sealed ? reply(200, { object_id: id, sealed: true }) : fail();
  }
  const idx = Number(idxText);
  if (String(idx) !== idxText || idx >= object.part_count) return reply(400, { error: "invalid_part" });
  if (request.method === "PUT") {
    if (object.owner_id !== credential.owner) return fail();
    const digest = request.headers.get("x-lrc-part-sha256") || "";
    if (!HEX64.test(digest)) return reply(400, { error: "invalid_part" });
    let data;
    try { data = await bytes(request); }
    catch (error) { return reply(error.message === "too_large" ? 413 : 400, { error: "invalid_body" }); }
    if (data.byteLength !== (idx === object.part_count - 1 ? object.total_size - idx * PART_SIZE : PART_SIZE)
        || await sha256(data) !== digest) return reply(400, { error: "invalid_part" });
    const existing = await first(db, queries.part, [...args, idx]);
    if (existing) return existing.sha256 === digest && existing.size === data.byteLength
      ? reply(200, { object_id: id, idx, already_uploaded: true }) : fail();
    if (object.state !== "open") return fail();
    if (!bucket) return reply(503, { error: "unavailable" });
    // No D1 row may advertise bytes until R2 has acknowledged durable storage.
    const stored = await bucket.put(`lrc/v1/objects/${id}/${idx}-${digest}`, data,
      { httpMetadata: { contentType: "application/octet-stream" } });
    if (!stored) return reply(503, { error: "unavailable" });
    const row = await first(db, queries.put_part, [...args, idx, digest, data.byteLength]);
    return row ? reply(200, { object_id: id, idx, already_uploaded: false }) : fail();
  }
  if (object.state !== "sealed") return fail();
  const partRows = results(await db.prepare(queries.parts).bind(...args).all());
  const part = partRows.find(p => p.idx === idx);
  if (!part) return fail();
  if (!bucket) return reply(503, { error: "unavailable" });
  const data = await bucket.get(`lrc/v1/objects/${id}/${idx}-${part.sha256}`);
  if (!data?.body || data.size !== part.size) return reply(503, { error: "unavailable" });
  if (!await first(db, queries.owned, fence)) { await data.body.cancel().catch(() => {}); return fail(); }
  return new Response(data.body, { status: 200, headers: {
    "content-type": "application/octet-stream", "content-length": String(part.size),
    "cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
  }});
}

export async function handleArchive(request, db, bucket, apiKeyHash) {
  try { return await core(request, db, bucket, apiKeyHash); }
  catch { return reply(503, { error: "unavailable" }); }
  finally { await discardUnreadBody(request); }
}
