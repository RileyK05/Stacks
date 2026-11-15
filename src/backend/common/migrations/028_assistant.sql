-- The study assistant (src/backend/agent): chats that are not tied to one
-- course, what it remembers about the student, and the course chat it hands
-- course questions to.
--
-- `model_choice` pins a thread to one endpoint + model, as for course chats.
-- `summary` folds the turns up to `summary_through` (a message seq) so a
-- small model reads a digest plus the recent turns, never the whole thread.
CREATE TABLE assistant_threads (
    thread_id        UUID PRIMARY KEY,
    title            TEXT NOT NULL DEFAULT '',
    model_choice     JSON CHECK (model_choice IS NULL OR json_valid(model_choice)),
    summary          TEXT NOT NULL DEFAULT '',
    summary_through  INTEGER NOT NULL DEFAULT 0,
    created_at       TIMESTAMP NOT NULL
                     DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    updated_at       TIMESTAMP NOT NULL
                     DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now'))
);
CREATE INDEX idx_assistant_threads_updated ON assistant_threads (updated_at);

-- `payload` carries what the reply shows beside its text: the tools it
-- used, the passages it read, and a course tutor's answer when it handed
-- the question over.
CREATE TABLE assistant_messages (
    message_id  UUID PRIMARY KEY,
    thread_id   UUID NOT NULL
                REFERENCES assistant_threads (thread_id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text        TEXT NOT NULL,
    payload     JSON NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
    created_at  TIMESTAMP NOT NULL
                DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    UNIQUE (thread_id, seq)
);

-- What the assistant keeps about the student across chats: goals,
-- preferences, how they like to study. Short by construction; the student
-- sees, edits and deletes every note. A note about one course goes with it.
CREATE TABLE assistant_notes (
    note_id     UUID PRIMARY KEY,
    text        TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 240),
    course_id   UUID REFERENCES courses (course_id) ON DELETE CASCADE,
    origin      TEXT NOT NULL CHECK (origin IN ('assistant', 'student')),
    created_at  TIMESTAMP NOT NULL
                DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now'))
);

-- The course chat a thread hands course questions to, one per course, so a
-- follow-up keeps that tutor's context and its quizzes and study guides
-- open in the course workspace like any other chat.
CREATE TABLE assistant_course_chats (
    thread_id        UUID NOT NULL
                     REFERENCES assistant_threads (thread_id) ON DELETE CASCADE,
    course_id        UUID NOT NULL REFERENCES courses (course_id) ON DELETE CASCADE,
    conversation_id  UUID NOT NULL
                     REFERENCES conversations (conversation_id) ON DELETE CASCADE,
    PRIMARY KEY (thread_id, course_id)
);
