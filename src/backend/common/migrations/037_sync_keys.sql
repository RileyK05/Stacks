-- Sync keys and owner linking (docs/plan-dual-edition.md, phase 7).
--
-- 1. chunks are logged by chunk_id, not chunk_rowid. A rowid is assigned
--    by each database on its own, so two devices give different chunks the
--    same rowid; chunk_id is the chunk's identity everywhere.
-- 2. Linking a desktop to a web account re-owns every local row in one
--    transaction (sync/linking.py). The passage-container guard allowed only
--    the first owner stamp; it now allows any change of owner alone.

DROP TRIGGER chunks_log_insert;
DROP TRIGGER chunks_log_update;
DROP TRIGGER chunks_log_delete;

CREATE TRIGGER chunks_log_insert AFTER INSERT ON chunks
WHEN EXISTS (SELECT 1 FROM app_settings WHERE key = 'sync.linked')
BEGIN
    DELETE FROM tombstones WHERE table_name = 'chunks' AND row_key = json_array(NEW.chunk_id);
    INSERT INTO change_log (table_name, row_key, op, owner_id, device_id)
    VALUES ('chunks', json_array(NEW.chunk_id), 'insert', coalesce(NEW.owner_id, current_owner()), (SELECT json_extract(value, '$') FROM app_settings WHERE key = 'identity.device_id'));
END;
CREATE TRIGGER chunks_log_update AFTER UPDATE ON chunks
WHEN OLD.owner_id IS NOT NULL AND EXISTS (SELECT 1 FROM app_settings WHERE key = 'sync.linked')
BEGIN
    INSERT INTO change_log (table_name, row_key, op, owner_id, device_id)
    VALUES ('chunks', json_array(NEW.chunk_id), 'update', NEW.owner_id, (SELECT json_extract(value, '$') FROM app_settings WHERE key = 'identity.device_id'));
END;
CREATE TRIGGER chunks_log_delete AFTER DELETE ON chunks
WHEN EXISTS (SELECT 1 FROM app_settings WHERE key = 'sync.linked')
BEGIN
    INSERT OR REPLACE INTO tombstones (table_name, row_key, owner_id, deleted_at)
    VALUES ('chunks', json_array(OLD.chunk_id), OLD.owner_id, strftime('%Y-%m-%dT%H:%M:%f000Z', 'now'));
    INSERT INTO change_log (table_name, row_key, op, owner_id, device_id)
    VALUES ('chunks', json_array(OLD.chunk_id), 'delete', OLD.owner_id, (SELECT json_extract(value, '$') FROM app_settings WHERE key = 'identity.device_id'));
END;

DROP TRIGGER passage_container_immutable;
CREATE TRIGGER passage_container_immutable BEFORE UPDATE ON passage_containers
WHEN NOT (NEW.owner_id IS NOT NULL
  AND NEW.container_id IS OLD.container_id
  AND NEW.source_id IS OLD.source_id
  AND NEW.revision IS OLD.revision
  AND NEW.parent_id IS OLD.parent_id
  AND NEW.title IS OLD.title
  AND NEW.level IS OLD.level
  AND NEW.char_start IS OLD.char_start
  AND NEW.char_end IS OLD.char_end
  AND NEW.origin IS OLD.origin)
BEGIN SELECT RAISE(ABORT, 'replace passage containers during publication'); END;
