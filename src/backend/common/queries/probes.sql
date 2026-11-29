-- name: create
INSERT INTO probe_sessions(probe_id, course_id, suite_id, targets)
VALUES(:probe_id, :course_id, :suite_id, :targets);

-- name: get
SELECT * FROM probe_sessions
WHERE course_id = :course_id AND probe_id = :probe_id;

-- name: latest
SELECT * FROM probe_sessions
WHERE course_id = :course_id
ORDER BY created_at DESC, probe_id
LIMIT 1;

-- name: open
SELECT * FROM probe_sessions
WHERE course_id = :course_id AND status = 'ready'
ORDER BY created_at DESC, probe_id
LIMIT 1;

-- name: complete
UPDATE probe_sessions
SET status = 'completed', run_id = :run_id, completed_at = now_utc()
WHERE course_id = :course_id AND probe_id = :probe_id AND status = 'ready';
