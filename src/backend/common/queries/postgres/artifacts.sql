-- Postgres overrides for ../artifacts.sql (DE-03: only what differs).

-- name: from_message
-- JSON fields compare as text: these are the same expressions as the
-- baseline's partial index on adopted artifacts, so the index serves this.
SELECT artifact_id, course_id, kind, title, content, sources, origin, version,
       created_at, updated_at
FROM artifacts
WHERE course_id = :course_id
  AND (origin ->> 'adopted') IN ('1', 'true')
  AND (origin ->> 'message_id') = CAST(:message_id AS text)
  AND (origin ->> 'item_index') = CAST(:item_index AS text);
