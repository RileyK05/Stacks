-- Why a wrong answer was wrong, in a small fixed vocabulary. One row per
-- observation; the distillation outlives the raw run. This is diagnostic:
-- it never changes a capability score.
CREATE TABLE learning_misconceptions (
    misconception_id UUID PRIMARY KEY,
    observation_id UUID NOT NULL
        REFERENCES learning_observations(observation_id) ON DELETE CASCADE,
    course_id UUID NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    pattern TEXT NOT NULL,
    explanation TEXT NOT NULL,
    evidence JSON NOT NULL CHECK (json_valid(evidence)),
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    UNIQUE(observation_id)
);
CREATE INDEX idx_learning_misconceptions_course
    ON learning_misconceptions(course_id, pattern, created_at);
