-- A cold probe is a short diagnostic quiz built from the course: no hints,
-- confidence on every question, and a target snapshot so the result can be
-- explained without re-deriving why those questions were chosen.
CREATE TABLE probe_sessions (
    probe_id UUID PRIMARY KEY,
    course_id UUID NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    suite_id UUID NOT NULL REFERENCES practice_suites(suite_id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'ready'
        CHECK (status IN ('ready', 'completed')),
    targets JSON NOT NULL CHECK (json_valid(targets)),
    run_id UUID REFERENCES practice_runs(run_id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    completed_at TIMESTAMP
);
CREATE INDEX idx_probe_sessions_course ON probe_sessions(course_id, created_at);
-- At most one unfinished probe per course; a second start resumes it.
CREATE UNIQUE INDEX idx_probe_sessions_open
    ON probe_sessions(course_id) WHERE status = 'ready';
