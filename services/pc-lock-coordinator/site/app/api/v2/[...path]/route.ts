import { env } from "cloudflare:workers";
import { handleArchive } from "@/lib/lock/archive.mjs";

export const dynamic = "force-dynamic";

function handle(request: Request) {
  const bindings = env as unknown as { DB?: D1Database; BUCKET?: R2Bucket; LRC_LOCK_API_KEY_SHA256?: string };
  return handleArchive(request, bindings.DB, bindings.BUCKET, bindings.LRC_LOCK_API_KEY_SHA256);
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
