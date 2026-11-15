-- name: course_source_weeks
-- Every source of a live course with its stored weeks (one row per stored
-- week; a source with none appears once with NULL origin and week).
-- :indexed_only limits the result to sources retrieval can search.
SELECT source.source_id, source.filename, week.origin, week.week
FROM sources AS source
JOIN courses AS course ON course.course_id = source.course_id
LEFT JOIN source_weeks AS week ON week.source_id = source.source_id
WHERE source.course_id = :course_id
  AND course.deleted_at IS NULL
  AND (NOT :indexed_only OR source.status = 'indexed' OR EXISTS (
      SELECT 1 FROM source_indexes WHERE source_id = source.source_id));

-- name: source_user_weeks
SELECT week FROM source_weeks
WHERE source_id = :source_id AND origin = 'user'
ORDER BY week;

-- name: delete_user_weeks
DELETE FROM source_weeks WHERE source_id = :source_id AND origin = 'user';

-- name: insert_week
INSERT INTO source_weeks (source_id, origin, week)
VALUES (:source_id, :origin, :week)
ON CONFLICT DO NOTHING;

-- name: delete_course_syllabus_weeks
DELETE FROM source_weeks
WHERE origin = 'syllabus'
  AND source_id IN (SELECT source_id FROM sources WHERE course_id = :course_id);

-- name: delete_course_canvas_weeks
DELETE FROM source_weeks
WHERE origin = 'canvas'
  AND source_id IN (SELECT source_id FROM sources WHERE course_id = :course_id);

-- name: syllabus_passages
-- The indexed text of a course's syllabus sources, in reading order.
SELECT chunk.source_id, chunk.text
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE source.course_id = :course_id AND source.source_type = 'syllabus'
ORDER BY source.created_at, chunk.source_id, chunk.chunk_index;
