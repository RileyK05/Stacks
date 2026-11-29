-- name: course_assessments
-- Every assessment of a course, dated ones first in date order.
SELECT assessment_id, course_id, origin, syllabus_key, canvas_id, canvas_group,
       canvas_definition, title, kind, due_date, due_time, weight, grade,
       grade_origin, status, evidence, created_at, updated_at
FROM assessments
WHERE course_id = :course_id
ORDER BY due_date IS NULL, due_date, due_time IS NULL, due_time, created_at, title;

-- name: get_assessment
SELECT assessment_id, course_id, origin, syllabus_key, canvas_id, canvas_group,
       canvas_definition, title, kind, due_date, due_time, weight, grade,
       grade_origin, status, evidence, created_at, updated_at
FROM assessments
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: insert_assessment
INSERT INTO assessments (
    assessment_id, course_id, origin, syllabus_key, canvas_id, canvas_group,
    canvas_definition, title, kind, due_date, due_time, weight, grade,
    grade_origin, status, evidence
) VALUES (
    :assessment_id, :course_id, :origin, :syllabus_key, :canvas_id, :canvas_group,
    :canvas_definition, :title, :kind, :due_date, :due_time, :weight, :grade,
    :grade_origin, :status, :evidence
);

-- name: update_definition
-- A hand edit of what the assessment is: the row becomes the student's, and
-- a syllabus refresh no longer rewrites it.
UPDATE assessments
SET title = :title, kind = :kind, due_date = :due_date, due_time = :due_time,
    weight = :weight, origin = 'user',
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: update_progress
-- The grade, who entered it, and the done state; the origin is unchanged.
UPDATE assessments
SET grade = :grade, grade_origin = :grade_origin, status = :status,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: return_to_syllabus
-- "Use the syllabus again": the next refresh rewrites the definition.
UPDATE assessments
SET origin = 'syllabus',
    status = CASE WHEN status = 'dismissed' THEN 'open' ELSE status END,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id
  AND syllabus_key IS NOT NULL;

-- name: dismiss_assessment
-- A syllabus or Canvas row the student removed stays as a tombstone, so the
-- next refresh or sync does not add it back.
UPDATE assessments
SET status = 'dismissed', origin = 'user',
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: delete_assessment
DELETE FROM assessments
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: syllabus_rows
SELECT assessment_id, origin, syllabus_key
FROM assessments
WHERE course_id = :course_id AND syllabus_key IS NOT NULL;

-- name: rewrite_syllabus_row
UPDATE assessments
SET title = :title, kind = :kind, due_date = :due_date, due_time = :due_time,
    weight = :weight, evidence = :evidence,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND syllabus_key = :syllabus_key
  AND origin = 'syllabus';

-- name: delete_stale_syllabus_rows
-- Rows the syllabus no longer lists. Hand-edited and dismissed rows stay,
-- and so does a row with the student's grade or done state: a refresh
-- never deletes the student's own data (an import's readings can be
-- indexed before its syllabus, when the syllabus lists nothing yet).
DELETE FROM assessments
WHERE course_id = :course_id AND origin = 'syllabus'
  AND grade IS NULL AND status = 'open'
  AND syllabus_key NOT IN (SELECT value FROM json_each(:keys));

-- name: syllabus_passages
-- The indexed syllabus text with each passage's page, in reading order.
SELECT chunk.source_id, chunk.text, locator.label, source.filename,
       source.created_at AS source_created_at
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
LEFT JOIN locators AS locator ON locator.locator_id = chunk.locator_id
WHERE source.course_id = :course_id AND source.source_type = 'syllabus'
ORDER BY source.created_at, chunk.source_id, chunk.chunk_index;

-- name: upcoming
-- Open, dated assessments of every live course between two dates.
SELECT assessment.assessment_id, assessment.course_id, course.name AS course_name,
       assessment.origin, assessment.syllabus_key, assessment.canvas_id,
       assessment.canvas_group, assessment.canvas_definition, assessment.title,
       assessment.kind, assessment.due_date, assessment.due_time,
       assessment.weight, assessment.grade, assessment.grade_origin,
       assessment.status,
       assessment.evidence, assessment.created_at, assessment.updated_at
FROM assessments AS assessment
JOIN courses AS course ON course.course_id = assessment.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND assessment.status = 'open'
  AND assessment.due_date BETWEEN :start AND :end
ORDER BY assessment.due_date, assessment.due_time IS NULL, assessment.due_time,
         course.name, assessment.title;

-- name: archive_rows
-- What a course export carries: everything but untouched syllabus rows,
-- which the importing app derives again. Canvas rows travel as the
-- student's own: the importing app is not linked to Canvas. A syllabus row with a grade or a
-- done state travels so the progress is not lost.
SELECT assessment_id, origin, syllabus_key, title, kind, due_date, due_time,
       weight, grade, status, evidence
FROM assessments
WHERE course_id = :course_id
  AND (origin IN ('user', 'canvas') OR grade IS NOT NULL OR status <> 'open')
ORDER BY created_at, title;

-- name: canvas_coverage
-- The Canvas assignments a course follows, with their groups: a syllabus
-- line they cover is Canvas's to report.
SELECT title, kind, canvas_group
FROM assessments
WHERE course_id = :course_id AND canvas_id IS NOT NULL;

-- name: canvas_candidates
-- Every row of a course, for matching Canvas assignments to it.
SELECT assessment_id, origin, syllabus_key, canvas_id, kind, grade,
       grade_origin, status
FROM assessments
WHERE course_id = :course_id;

-- name: link_canvas
-- Point a row at its Canvas assignment and record what Canvas says. A
-- syllabus row becomes Canvas's; a hand-set one keeps its definition.
UPDATE assessments
SET canvas_id = :canvas_id, canvas_group = :canvas_group,
    canvas_definition = :canvas_definition,
    origin = CASE WHEN origin = 'syllabus' THEN 'canvas' ELSE origin END,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: rewrite_canvas_row
UPDATE assessments
SET title = :title, kind = :kind, due_date = :due_date, due_time = :due_time,
    weight = :weight,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id
  AND origin = 'canvas';

-- name: return_to_canvas
-- "Use Canvas again": the definition Canvas last reported, at once.
UPDATE assessments
SET origin = 'canvas', title = :title, kind = :kind, due_date = :due_date,
    due_time = :due_time, weight = :weight,
    status = CASE WHEN status = 'dismissed' THEN 'open' ELSE status END,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id
  AND canvas_id IS NOT NULL;

-- name: delete_canvas_row
DELETE FROM assessments
WHERE course_id = :course_id AND assessment_id = :assessment_id;

-- name: unlink_canvas_row
-- An assignment Canvas no longer lists, kept because it carries the
-- student's progress or edits: it becomes theirs.
UPDATE assessments
SET canvas_id = NULL, canvas_group = NULL, canvas_definition = NULL,
    origin = CASE WHEN origin = 'canvas' THEN 'user' ELSE origin END,
    updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
WHERE course_id = :course_id AND assessment_id = :assessment_id;
