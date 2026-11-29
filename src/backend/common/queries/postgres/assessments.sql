-- Postgres overrides for ../assessments.sql (DE-03: only what differs).

-- name: delete_stale_syllabus_rows
-- The keys are text, not ids, so the shared json_each (uuid values) doesn't
-- apply.
DELETE FROM assessments
WHERE course_id = :course_id AND origin = 'syllabus'
  AND grade IS NULL AND status = 'open'
  AND syllabus_key NOT IN (
      SELECT jsonb_array_elements_text(CAST(:keys AS jsonb))
  );
