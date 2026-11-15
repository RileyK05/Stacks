-- Canvas LMS, read only: a course linked to a Canvas course takes its files,
-- pages, syllabus, module weeks and assignments from it on each sync. The
-- access token lives in the OS credential store, never here.

-- Which Canvas course a course follows. Unlinking deletes the row and
-- keeps everything already synced.
CREATE TABLE canvas_courses (
    course_id UUID PRIMARY KEY REFERENCES courses (course_id) ON DELETE CASCADE,
    host TEXT NOT NULL CHECK (host GLOB 'https://*' OR host GLOB 'http://localhost*'),
    canvas_course_id INTEGER NOT NULL,
    canvas_name TEXT NOT NULL,
    linked_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    last_synced_at TIMESTAMP,
    -- The last sync's counts and notes, or its error.
    last_result TEXT CHECK (last_result IS NULL OR json_valid(last_result)),
    UNIQUE (host, canvas_course_id)
);

-- Each Canvas file, page and syllabus a sync has seen, so the next one
-- downloads only what changed. `source_id` goes NULL when the student
-- deletes the source (ON DELETE SET NULL): a 'stored' row with no source is
-- a deliberate removal, and the sync does not bring the file back.
CREATE TABLE canvas_items (
    course_id UUID NOT NULL REFERENCES courses (course_id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('file', 'page', 'syllabus')),
    -- The file id, the page's url slug, or 'syllabus'.
    canvas_key TEXT NOT NULL CHECK (length(canvas_key) BETWEEN 1 AND 300),
    -- Canvas's updated_at (a content hash for the syllabus body).
    canvas_version TEXT,
    source_id UUID REFERENCES sources (source_id) ON DELETE SET NULL,
    state TEXT NOT NULL CHECK (state IN ('stored', 'skipped')),
    -- Why it was skipped: an unsupported type, too large, locked.
    note TEXT,
    PRIMARY KEY (course_id, kind, canvas_key)
);
CREATE INDEX idx_canvas_items_source ON canvas_items (source_id)
    WHERE source_id IS NOT NULL;

-- Weeks from Canvas modules ("Week 3: Parties") join the week origins.
-- Precedence (in `source_weeks`): user, canvas, filename, syllabus.
CREATE TABLE source_weeks_027 (
    source_id UUID NOT NULL REFERENCES sources (source_id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('user', 'canvas', 'syllabus')),
    week INTEGER NOT NULL CHECK (week BETWEEN 0 AND 52),
    CHECK (week > 0 OR origin = 'user'),
    PRIMARY KEY (source_id, origin, week)
);
INSERT INTO source_weeks_027 (source_id, origin, week)
SELECT source_id, origin, week FROM source_weeks;
DROP TABLE source_weeks;
ALTER TABLE source_weeks_027 RENAME TO source_weeks;

-- Assessments gain a third origin. A 'canvas' row follows its Canvas
-- assignment (`canvas_id`); a hand edit makes it 'user' as for the
-- syllabus, and `canvas_definition` (what Canvas last said) lets "use
-- Canvas again" restore it without a network call. A row can carry both a
-- syllabus key and a Canvas id: the syllabus line Canvas took over.
-- `grade_origin` says who entered the grade: Canvas updates its own grades
-- and never overwrites one the student typed.
CREATE TABLE assessments_027 (
    assessment_id UUID PRIMARY KEY,
    course_id UUID NOT NULL REFERENCES courses (course_id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('user', 'syllabus', 'canvas')),
    syllabus_key TEXT CHECK (syllabus_key IS NULL OR length(syllabus_key) BETWEEN 1 AND 200),
    canvas_id INTEGER,
    canvas_group TEXT CHECK (canvas_group IS NULL OR length(canvas_group) <= 200),
    canvas_definition TEXT CHECK (canvas_definition IS NULL OR json_valid(canvas_definition)),
    title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    kind TEXT NOT NULL CHECK (
        kind IN (
            'exam', 'quiz', 'paper', 'project', 'presentation',
            'assignment', 'participation', 'other'
        )
    ),
    due_date TEXT CHECK (
        due_date IS NULL
        OR due_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
    ),
    due_time TEXT CHECK (due_time IS NULL OR due_time GLOB '[0-2][0-9]:[0-5][0-9]'),
    weight REAL CHECK (weight IS NULL OR weight BETWEEN 0 AND 100),
    grade REAL CHECK (grade IS NULL OR grade BETWEEN 0 AND 200),
    grade_origin TEXT CHECK (grade_origin IS NULL OR grade_origin IN ('user', 'canvas')),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dismissed')),
    evidence TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(evidence)),
    created_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    updated_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    CHECK (origin <> 'syllabus' OR syllabus_key IS NOT NULL),
    CHECK (origin <> 'canvas' OR canvas_id IS NOT NULL),
    CHECK (grade IS NULL OR grade_origin IS NOT NULL),
    UNIQUE (course_id, syllabus_key),
    UNIQUE (course_id, canvas_id)
);
INSERT INTO assessments_027 (
    assessment_id, course_id, origin, syllabus_key, title, kind, due_date,
    due_time, weight, grade, grade_origin, status, evidence, created_at, updated_at
)
SELECT assessment_id, course_id, origin, syllabus_key, title, kind, due_date,
       due_time, weight, grade, CASE WHEN grade IS NOT NULL THEN 'user' END,
       status, evidence, created_at, updated_at
FROM assessments;
DROP TABLE assessments;
ALTER TABLE assessments_027 RENAME TO assessments;
CREATE INDEX idx_assessments_due ON assessments (due_date) WHERE due_date IS NOT NULL;
