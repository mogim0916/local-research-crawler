CREATE TABLE `runtime_slot` (
	`slot` text PRIMARY KEY NOT NULL,
	`owner_id` text,
	`proof_hash` text,
	`device_label` text,
	`generation` integer DEFAULT 0 NOT NULL,
	`acquired_at` text,
	CONSTRAINT "crawler_slot" CHECK("runtime_slot"."slot" = 'crawler')
);
