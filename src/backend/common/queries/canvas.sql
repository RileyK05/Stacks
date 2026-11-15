-- Canvas links and what each sync has seen (migration 027).

-- name: get_link
SELECT link.course_id, link.host, link.canvas_course_id, link.canvas_name,
       link.linked_at, link.last_synced_at, link.last_result
FROM canvas_courses AS link
JOIN courses AS course ON course.course_id = link.course_id
WHERE link.course_id = :course_id AND course.deleted_at IS NULL;

-- name: links
-- Every live course's link, for the Canvas course list and "sync all".
SELECT link.course_id, link.host, link.canvas_course_id, link.canvas_name,
       link.linked_at, link.last_synced_at, link.last_result
FROM canvas_courses AS link
JOIN courses AS course ON course.course_id = link.course_id
WHERE course.deleted_at IS NULL
ORDER BY course.name COLLATE NOCASE;

-- name: link_by_canvas
SELECT course_id FROM canvas_courses
WHERE host = :host AND canvas_course_id = :canvas_course_id;

-- name: insert_link
INSERT INTO canvas_courses (course_id, host, canvas_course_id, canvas_name)
VALUES (:course_id, :host, :canvas_course_id, :canvas_name);

-- name: delete_link
-- Stop following Canvas. What was synced stays; so do the assessments'
-- Canvas ids, which a later link to the same course matches again.
DELETE FROM canvas_courses WHERE course_id = :course_id;

-- name: delete_items
DELETE FROM canvas_items WHERE course_id = :course_id;

-- name: record_result
UPDATE canvas_courses
SET last_result = :result,
    last_synced_at = COALESCE(:synced_at, last_synced_at)
WHERE course_id = :course_id;

-- name: course_items
SELECT kind, canvas_key, canvas_version, source_id, state, note
FROM canvas_items
WHERE course_id = :course_id;

-- name: put_item
INSERT INTO canvas_items (
    course_id, kind, canvas_key, canvas_version, source_id, state, note
) VALUES (
    :course_id, :kind, :canvas_key, :canvas_version, :source_id, :state, :note
)
ON CONFLICT (course_id, kind, canvas_key) DO UPDATE
SET canvas_version = excluded.canvas_version,
    source_id = excluded.source_id,
    state = excluded.state,
    note = excluded.note;

-- name: items_for_source
SELECT COUNT(*) AS n FROM canvas_items
WHERE course_id = :course_id AND source_id = :source_id;
