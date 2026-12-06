import { env } from "cloudflare:workers";
import { handleLock } from "@/lib/lock/core.mjs";

export const dynamic = "force-dynamic";

// Private hosting consumes the Sites bearer. The separate app credential is
// kept server-side and checked by the same core used in the SQL race tests.
function handle(request: Request) {
  const bindings = env as unknown as { DB?: D1Database; LRC_LOCK_API_KEY?: string };
  return handleLock(request, bindings.DB, bindings.LRC_LOCK_API_KEY);
}

export const GET = handle;
export const POST = handle;
