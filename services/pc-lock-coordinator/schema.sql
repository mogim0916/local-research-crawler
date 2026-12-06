CREATE TABLE runtime_slot (
  slot TEXT PRIMARY KEY NOT NULL CHECK (slot='crawler'),
  owner_id TEXT,
  proof_hash TEXT,
  device_label TEXT,
  generation INTEGER NOT NULL DEFAULT 0,
  acquired_at TEXT
);
