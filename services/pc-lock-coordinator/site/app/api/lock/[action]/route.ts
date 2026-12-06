import { env } from "cloudflare:workers";
import { handleLock } from "@/lib/lock/core.mjs";

export const dynamic = "force-dynamic";

// Private hosting consumes the Sites bearer. Only the separate app credential's
// digest is stored here; the tested core hashes the presented raw credential.
function handle(request: Request) {
  const bindings = env as unknown as { DB?: D1Database; LRC_LOCK_API_KEY_SHA256?: string };
  return handleLock(request, bindings.DB, bindings.LRC_LOCK_API_KEY_SHA256);
}

export const GET = handle;
export const POST = handle;
