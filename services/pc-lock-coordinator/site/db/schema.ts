import { sql } from "drizzle-orm";
import { check, integer, sqliteTable, text } from "drizzle-orm/sqlite-core";

// DRAFT: never expire or transfer a live owner's slot based on a clock.
export const runtimeSlot = sqliteTable("runtime_slot", {
  slot: text("slot").primaryKey().notNull(),
  ownerId: text("owner_id"),
  proofHash: text("proof_hash"),
  deviceLabel: text("device_label"),
  generation: integer("generation").notNull().default(0),
  acquiredAt: text("acquired_at"),
}, (table) => [check("crawler_slot", sql`${table.slot} = 'crawler'`)]);
