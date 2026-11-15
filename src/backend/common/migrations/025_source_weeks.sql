-- The weeks a source belongs to, beyond what its filename says.
-- origin 'user' is set by hand and replaces every inferred week; week 0
-- under 'user' records "this source has no week". origin 'syllabus' is
-- matched from the course outline and is recomputed whenever the course's
-- sources change. A source may belong to several weeks (one reading
-- assigned in two weeks).
CREATE TABLE source_weeks (
    source_id UUID NOT NULL REFERENCES sources (source_id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('user', 'syllabus')),
    week INTEGER NOT NULL CHECK (week BETWEEN 0 AND 52),
    CHECK (week > 0 OR origin = 'user'),
    PRIMARY KEY (source_id, origin, week)
);
