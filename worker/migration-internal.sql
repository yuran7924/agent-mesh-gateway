-- Migration for an existing RC2 Gateway D1 (adds internal orchestration).
-- Run once per bot DB. Back up first. Existing rows become source='telegram'.
CREATE TABLE gateway_tasks_new (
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
INSERT INTO gateway_tasks_new(id,source,update_id,chat_id,user_id,message_id,chat_type,request_text,parent_task_id,status,claim_token,lease_until,result,delivery_state,telegram_message_id,created_at,completed_at)
 SELECT id,'telegram',update_id,chat_id,user_id,message_id,chat_type,request_text,parent_task_id,status,claim_token,lease_until,result,delivery_state,telegram_message_id,created_at,completed_at FROM gateway_tasks;
DROP TABLE gateway_tasks;
ALTER TABLE gateway_tasks_new RENAME TO gateway_tasks;
CREATE INDEX gateway_pending ON gateway_tasks(status,created_at,id);
CREATE INDEX gateway_reply ON gateway_tasks(chat_id,user_id,telegram_message_id);
