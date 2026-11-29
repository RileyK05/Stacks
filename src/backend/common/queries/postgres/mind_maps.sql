-- Postgres overrides for ../mind_maps.sql (DE-03: only what differs).

-- name: quiz_request
SELECT artifact_id FROM artifacts
WHERE course_id = :course_id AND kind = 'quiz'
  AND (origin ->> 'map_request_id') = CAST(:request_id AS text);
