import { sql } from "drizzle-orm";
import { check, integer, primaryKey, sqliteTable, text } from "drizzle-orm/sqlite-core";

// DRAFT: never expire or transfer a live owner's slot based on a clock.
export const runtimeSlot = sqliteTable("runtime_slot", {
  slot: text("slot").primaryKey().notNull(),
  ownerId: text("owner_id"),
  proofHash: text("proof_hash"),
  deviceLabel: text("device_label"),
  generation: integer("generation").notNull().default(0),
  acquiredAt: text("acquired_at"),
}, (table) => [check("crawler_slot", sql`${table.slot} = 'crawler'`)]);

export const archiveLibrary = sqliteTable("archive_library", {
  slot: text("slot").primaryKey().notNull(),
  keyId: text("key_id").notNull(),
  headRevision: integer("head_revision").notNull(),
  headObject: text("head_object").notNull(),
  headKind: text("head_kind").notNull(),
  headOwnerId: text("head_owner_id").notNull(),
  headGeneration: integer("head_generation").notNull(),
  updatedAt: text("updated_at").notNull(),
}, (t) => [
  check("archive_slot", sql`${t.slot} = 'crawler'`),
  check("archive_revision", sql`${t.headRevision} > 0 AND ${t.headGeneration} > 0`),
  check("archive_head_kind", sql`${t.headKind} IN ('seed','final')`),
]);

export const archiveObjects = sqliteTable("archive_objects", {
  objectId: text("object_id").primaryKey().notNull(),
  kind: text("kind").notNull(),
  keyId: text("key_id").notNull(),
  ownerId: text("owner_id").notNull(),
  partCount: integer("part_count").notNull(),
  totalSize: integer("total_size").notNull(),
  sha256: text("sha256").notNull(),
  state: text("state").notNull().default("open"),
  partsDigest: text("parts_digest"),
  createdAt: text("created_at").notNull(),
}, (t) => [
  check("archive_object_kind", sql`${t.kind} IN ('snapshot','pack')`),
  check("archive_object_state", sql`${t.state} IN ('open','sealed')`),
  check("archive_object_size", sql`${t.totalSize} BETWEEN 1 AND 34359738368 AND (${t.kind} != 'pack' OR ${t.totalSize} <= 268435456)`),
  check("archive_object_parts", sql`${t.partCount} BETWEEN 1 AND 4096 AND ${t.partCount} = ((${t.totalSize} + 8388607) / 8388608)`),
]);

export const archiveParts = sqliteTable("archive_parts", {
  objectId: text("object_id").notNull().references(() => archiveObjects.objectId),
  idx: integer("idx").notNull(),
  sha256: text("sha256").notNull(),
  size: integer("size").notNull(),
}, (t) => [
  primaryKey({ columns: [t.objectId, t.idx] }),
  check("archive_part_index", sql`${t.idx} BETWEEN 0 AND 4095`),
  check("archive_part_size", sql`${t.size} BETWEEN 1 AND 8388608`),
]);
