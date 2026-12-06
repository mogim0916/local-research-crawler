declare namespace Cloudflare {
  interface Env {
    DB?: D1Database;
    LRC_LOCK_API_KEY?: string;
    BUCKET?: R2Bucket;
  }
}
