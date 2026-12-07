// DRAFT pending the selected shared-service Claude plan and security review.
// Ownership never expires. Only a matching owner can release after quiescing.
import queries from "./queries.json" with { type: "json" };

const MAX_BODY = 4096;
const MAX_DISCARD = 65536; // Rejected transport bytes, never parsed/accepted input.
const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });
export { queries, hash, authorized, reply, readBody, validBody, discardUnreadBody };

async function hash(value) {
  const result = await crypto.subtle.digest("SHA-256", encoder.encode(value));
  return Array.from(new Uint8Array(result), x => x.toString(16).padStart(2, "0")).join("");
}

async function authorized(request, expected) {
  if (typeof expected !== "string" || !/^[0-9a-f]{64}$/.test(expected)) return false;
  const header = request.headers.get("authorization") || "";
  if (!header.startsWith("Bearer ") || header.length < 39 || header.length > 263) return false;
  const a = await hash(header.slice(7));
  let difference = 0;
  for (let i = 0; i < a.length; i++) difference |= a.charCodeAt(i) ^ expected.charCodeAt(i);
  return difference === 0;
}

function reply(status, body) {
  return new Response(JSON.stringify(body), { status, headers: {
    "content-type": "application/json; charset=utf-8", "cache-control": "no-store",
    "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
  }});
}

async function readBody(request, limit = MAX_BODY) {
  if ((request.headers.get("content-type") || "").split(";", 1)[0].trim().toLowerCase() !== "application/json")
    throw new Error("invalid_body");
  const length = request.headers.get("content-length");
  if (length && (!/^\d+$/.test(length) || Number(length) > limit)) throw new Error("too_large");
  if (!request.body) throw new Error("invalid_body");
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      size += next.value.byteLength;
      if (size > limit) throw new Error("too_large");
      chunks.push(next.value);
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const part of chunks) { bytes.set(part, at); at += part.length; }
  return JSON.parse(decoder.decode(bytes));
}

function validBody(body, action) {
  if (!body || Array.isArray(body) || typeof body !== "object") return false;
  const keys = action === "claim" ? ["owner_id", "proof", "device_label"] : ["owner_id", "proof", "generation"];
  if (Object.keys(body).length !== keys.length || !keys.every(k => Object.hasOwn(body, k))) return false;
  if (typeof body.owner_id !== "string" || !/^[0-9a-f]{32}$/.test(body.owner_id)
      || typeof body.proof !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(body.proof)) return false;
  return action === "claim"
    ? typeof body.device_label === "string" && body.device_label.trim().length > 0
      && body.device_label.length <= 80 && !/[\x00-\x1f\x7f]/.test(body.device_label)
    : Number.isSafeInteger(body.generation) && body.generation > 0;
}

// db is the platform-provisioned D1 binding. A single modifying statement
// decides ownership; diagnostic reads never grant execution permission.
async function handleLockCore(request, db, apiKeyHash) {
  if (!await authorized(request, apiKeyHash)) return reply(401, { error: "unauthorized" });
  const url = new URL(request.url);
  if (request.headers.has("origin") && request.headers.get("origin") !== url.origin)
    return reply(403, { error: "origin_not_allowed" });
  const match = /^\/api\/lock\/(claim|verify|release|status)$/.exec(url.pathname);
  if (!match || url.search) return reply(404, { error: "not_found" });
  const action = match[1];
  if (request.method !== (action === "status" ? "GET" : "POST"))
    return reply(405, { error: "method_not_allowed" });
  if (!db) return reply(503, { error: "unavailable" });
  try {
    if (action === "status") {
      const row = await db.prepare(queries.status).first();
      return reply(200, { active: !!row, holder: row || null, automatic_takeover: false });
    }
    let body;
    try { body = await readBody(request); }
    catch (error) { return reply(error.message === "too_large" ? 413 : 400, { error: "invalid_body" }); }
    if (!validBody(body, action)) return reply(400, { error: "invalid_body" });
    const proofHash = await hash(body.proof);
    const params = action === "claim"
      ? [body.owner_id, proofHash, body.device_label]
      : [body.owner_id, proofHash, body.generation];
    const row = await db.prepare(queries[action]).bind(...params).first();
    if (row) return reply(200, { status: action === "release" ? "released" : "owned", ...row,
      automatic_takeover: false });
    if (action === "claim") {
      const holder = await db.prepare(queries.status).first();
      return reply(409, { error: "in_use", holder: holder || null, automatic_takeover: false });
    }
    return reply(409, { error: "not_owned" });
  } catch {
    // No SQL, request data, proof, or authentication material in the response.
    return reply(503, { error: "unavailable" });
  }
}

async function cancelBounded(stream) {
  let timer;
  try {
    await Promise.race([stream.cancel().catch(() => {}),
      new Promise(resolve => { timer = setTimeout(resolve, 250); })]);
  } finally {
    clearTimeout(timer);
  }
}

async function discardUnreadBody(request) {
  if (!request.body || request.bodyUsed) return;
  const length = request.headers.get("content-length");
  if (!length || !/^\d{1,8}$/.test(length) || Number(length) > MAX_DISCARD) {
    await cancelBounded(request.body);
    return;
  }
  // Reading a small rejected body allows HTTP/1 proxy connection reuse. Never
  // drain an unknown-size stream, more than 64 KiB, or wait for a slow sender.
  // Accepted/parsed JSON is still limited to 4 KiB by readBody().
  const reader = request.body.getReader();
  const expired = Symbol("expired");
  let timer, complete = false, size = 0;
  const deadline = new Promise(resolve => { timer = setTimeout(() => resolve(expired), 250); });
  try {
    while (true) {
      const next = await Promise.race([reader.read(), deadline]);
      if (next === expired) break;
      if (next.done) { complete = true; break; }
      if (!(next.value instanceof Uint8Array)) break;
      size += next.value.byteLength;
      if (size > MAX_DISCARD) break;
    }
  } catch {
    // Disconnect/cleanup errors cannot change an authentication rejection.
  } finally {
    clearTimeout(timer);
    if (!complete) await cancelBounded(reader);
    reader.releaseLock();
  }
}

export async function handleLock(request, db, apiKeyHash) {
  try {
    return await handleLockCore(request, db, apiKeyHash);
  } finally {
    await discardUnreadBody(request);
  }
}
