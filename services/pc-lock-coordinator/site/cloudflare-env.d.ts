declare namespace Cloudflare {
  interface Env {
    DB?: D1Database;
    LRC_LOCK_API_KEY_SHA256?: string;
    BUCKET?: R2Bucket;
  }
}
