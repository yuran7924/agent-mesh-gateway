-- Only for a new, dedicated Gateway D1 database. Do not apply to existing bots.
-- Existing DBs: apply migration-internal.sql instead.
CREATE TABLE gateway_identity (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), instance_id TEXT NOT NULL UNIQUE
);
CREATE TABLE gateway_tasks (
 id TEXT PRIMARY KEY,
 source TEXT NOT NULL DEFAULT 'telegram' CHECK(source IN ('telegram','internal')),
 request_id TEXT UNIQUE,
 update_id INTEGER UNIQUE,
 chat_id TEXT, user_id TEXT, message_id INTEGER,
 chat_type TEXT CHECK(chat_type IN ('private','group','supergroup')),
 request_text TEXT NOT NULL, parent_task_id TEXT,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),
 claim_token TEXT, lease_until INTEGER, result TEXT,
 delivery_state TEXT NOT NULL DEFAULT 'none' CHECK(delivery_state IN ('none','sending','sent','uncertain')),
 telegram_message_id INTEGER,
 created_at INTEGER NOT NULL, completed_at INTEGER,
 UNIQUE(chat_id,message_id),
 CHECK(source='internal' OR (update_id IS NOT NULL AND chat_id IS NOT NULL AND user_id IS NOT NULL AND message_id IS NOT NULL AND chat_type IS NOT NULL))
);
CREATE INDEX gateway_pending ON gateway_tasks(status,created_at,id);
CREATE INDEX gateway_reply ON gateway_tasks(chat_id,user_id,telegram_message_id);
