CREATE TABLE `runtime_slot` (
	`slot` text PRIMARY KEY NOT NULL,
	`owner_id` text,
	`proof_hash` text,
	`device_label` text,
	`generation` integer DEFAULT 0 NOT NULL,
	`acquired_at` text,
	CONSTRAINT "crawler_slot" CHECK("runtime_slot"."slot" = 'crawler')
);

CREATE TABLE `archive_library` (
	`slot` text PRIMARY KEY NOT NULL,
	`key_id` text NOT NULL,
	`head_revision` integer NOT NULL,
	`head_object` text NOT NULL,
	`head_kind` text NOT NULL,
	`head_owner_id` text NOT NULL,
	`head_generation` integer NOT NULL,
	`updated_at` text NOT NULL,
	CONSTRAINT "archive_slot" CHECK("archive_library"."slot" = 'crawler'),
	CONSTRAINT "archive_revision" CHECK("archive_library"."head_revision" > 0 AND "archive_library"."head_generation" > 0),
	CONSTRAINT "archive_head_kind" CHECK("archive_library"."head_kind" IN ('seed','final'))
);
--> statement-breakpoint
CREATE TABLE `archive_objects` (
	`object_id` text PRIMARY KEY NOT NULL,
	`kind` text NOT NULL,
	`key_id` text NOT NULL,
	`owner_id` text NOT NULL,
	`part_count` integer NOT NULL,
	`total_size` integer NOT NULL,
	`sha256` text NOT NULL,
	`state` text DEFAULT 'open' NOT NULL,
	`parts_digest` text,
	`created_at` text NOT NULL,
	CONSTRAINT "archive_object_kind" CHECK("archive_objects"."kind" IN ('snapshot','pack')),
	CONSTRAINT "archive_object_state" CHECK("archive_objects"."state" IN ('open','sealed')),
	CONSTRAINT "archive_object_size" CHECK("archive_objects"."total_size" BETWEEN 1 AND 34359738368 AND ("archive_objects"."kind" != 'pack' OR "archive_objects"."total_size" <= 268435456)),
	CONSTRAINT "archive_object_parts" CHECK("archive_objects"."part_count" BETWEEN 1 AND 4096 AND "archive_objects"."part_count" = (("archive_objects"."total_size" + 8388607) / 8388608))
);
--> statement-breakpoint
CREATE TABLE `archive_parts` (
	`object_id` text NOT NULL,
	`idx` integer NOT NULL,
	`sha256` text NOT NULL,
	`size` integer NOT NULL,
	PRIMARY KEY(`object_id`, `idx`),
	FOREIGN KEY (`object_id`) REFERENCES `archive_objects`(`object_id`) ON UPDATE no action ON DELETE no action,
	CONSTRAINT "archive_part_index" CHECK("archive_parts"."idx" BETWEEN 0 AND 4095),
	CONSTRAINT "archive_part_size" CHECK("archive_parts"."size" BETWEEN 1 AND 8388608)
);
