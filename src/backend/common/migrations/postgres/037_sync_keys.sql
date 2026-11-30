-- Twin of ../../037_sync_keys.sql (phase 7).
--
-- 1. chunks are logged by chunk_id (a rowid is per database).
-- 2. Owner linking only happens on the desktop, so the passage-container
--    guard needs no change here.
-- 3. The server is the sync hub. A push applies another device's changes,
--    so the change log records that device and the change's own clock, not
--    the server and the time of the push: `stacks.device` and `stacks.clock`
--    are set for the push's transaction (sync/engine.py). Everything else
--    records as before.

DROP TRIGGER chunks_log ON chunks;
CREATE TRIGGER chunks_log AFTER INSERT OR UPDATE OR DELETE ON chunks
FOR EACH ROW EXECUTE FUNCTION stacks_log_change('chunk_id');

CREATE OR REPLACE FUNCTION stacks_log_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    rec      jsonb;
    row_ref  jsonb := '[]'::jsonb;
    col      text;
    dev      text;
    clock    timestamptz;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'sync.linked') THEN
        RETURN NULL;
    END IF;
    rec := to_jsonb(CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END);
    FOREACH col IN ARRAY TG_ARGV LOOP
        row_ref := row_ref || jsonb_build_array(rec -> col);
    END LOOP;
    dev := nullif(current_setting('stacks.device', true), '');
    IF dev IS NULL THEN
        SELECT value #>> '{}' INTO dev FROM app_settings WHERE key = 'identity.device_id';
    END IF;
    clock := coalesce(nullif(current_setting('stacks.clock', true), '')::timestamptz, now());
    IF TG_OP = 'DELETE' THEN
        INSERT INTO tombstones (table_name, row_key, owner_id, deleted_at)
        VALUES (TG_TABLE_NAME, row_ref, (rec ->> 'owner_id')::uuid, clock)
        ON CONFLICT (table_name, row_key) DO UPDATE
        SET owner_id = excluded.owner_id, deleted_at = excluded.deleted_at;
    ELSIF TG_OP = 'INSERT' THEN
        DELETE FROM tombstones WHERE table_name = TG_TABLE_NAME AND row_key = row_ref;
    END IF;
    INSERT INTO change_log (table_name, row_key, op, owner_id, device_id, changed_at)
    VALUES (TG_TABLE_NAME, row_ref, lower(TG_OP), (rec ->> 'owner_id')::uuid,
            coalesce(dev, 'server'), clock);
    RETURN NULL;
END $$;
