-- name: for_artifact
SELECT * FROM flashcard_reviews
WHERE course_id = :course_id AND artifact_id = :artifact_id;

-- name: for_course
SELECT * FROM flashcard_reviews
WHERE course_id = :course_id;

-- name: upsert
INSERT INTO flashcard_reviews(artifact_id, course_id, card_key, due_at,
interval_days, ease, repetitions, lapses, last_rating, last_reviewed_at)
VALUES(:artifact_id, :course_id, :card_key, :due_at, :interval_days, :ease,
:repetitions, :lapses, :last_rating, :last_reviewed_at)
ON CONFLICT(artifact_id, card_key) DO UPDATE SET
due_at = excluded.due_at,
interval_days = excluded.interval_days,
ease = excluded.ease,
repetitions = excluded.repetitions,
lapses = excluded.lapses,
last_rating = excluded.last_rating,
last_reviewed_at = excluded.last_reviewed_at;
