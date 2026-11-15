-- What a course is graded on: exams, papers, quizzes, participation.
--
-- origin 'syllabus' rows are derived from the course's syllabus text and are
-- rewritten whenever it is re-read; `syllabus_key` (the normalized title)
-- is their identity across rewrites. Editing a definition field (title,
-- kind, date, time, weight) makes a row 'user': a refresh then leaves it
-- alone, and the kept key stops the refresh from adding it again. Progress
-- (grade, done) is the student's own and never changes the origin.
-- A dismissed syllabus row is kept as status 'dismissed' for the same
-- reason. `evidence` is a JSON list of {source_id, label, text}: where in
-- the material each derived fact was read.
CREATE TABLE assessments (
    assessment_id UUID PRIMARY KEY,
    course_id UUID NOT NULL REFERENCES courses (course_id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('user', 'syllabus')),
    syllabus_key TEXT CHECK (syllabus_key IS NULL OR length(syllabus_key) BETWEEN 1 AND 200),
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
    -- Percent earned; above 100 allows extra credit.
    grade REAL CHECK (grade IS NULL OR grade BETWEEN 0 AND 200),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dismissed')),
    evidence TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(evidence)),
    created_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    updated_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    CHECK (origin = 'user' OR syllabus_key IS NOT NULL),
    UNIQUE (course_id, syllabus_key)
);
CREATE INDEX idx_assessments_due ON assessments (due_date) WHERE due_date IS NOT NULL;
