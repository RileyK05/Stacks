-- Canvas announcements become sources too; the incremental item ledger
-- needs to accept the new kind. SQLite cannot alter a CHECK constraint in
-- place, so rebuild the small table and keep every remembered item.
CREATE TABLE canvas_items_035 (
    course_id UUID NOT NULL REFERENCES courses (course_id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('file', 'page', 'syllabus', 'announcement')),
    canvas_key TEXT NOT NULL CHECK (length(canvas_key) BETWEEN 1 AND 300),
    canvas_version TEXT,
    source_id UUID REFERENCES sources (source_id) ON DELETE SET NULL,
    state TEXT NOT NULL CHECK (state IN ('stored', 'skipped')),
    note TEXT,
    PRIMARY KEY (course_id, kind, canvas_key)
);
INSERT INTO canvas_items_035(
    course_id, kind, canvas_key, canvas_version, source_id, state, note)
SELECT course_id, kind, canvas_key, canvas_version, source_id, state, note
FROM canvas_items;
DROP TABLE canvas_items;
ALTER TABLE canvas_items_035 RENAME TO canvas_items;
CREATE INDEX idx_canvas_items_source ON canvas_items (source_id)
    WHERE source_id IS NOT NULL;
