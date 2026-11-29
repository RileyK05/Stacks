-- Spaced-repetition state for flashcards. A row exists only after the first
-- rating; a card with no row is new. The key is the card's stable id, or a
-- fingerprint of its text for decks saved before card ids existed.
--
-- This state schedules retention. It is deliberately separate from
-- learning_observations: reviewing a card never raises a COURSE capability
-- score.
CREATE TABLE flashcard_reviews (
    artifact_id UUID NOT NULL REFERENCES artifacts(artifact_id) ON DELETE CASCADE,
    course_id UUID NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    card_key TEXT NOT NULL,
    due_at TIMESTAMP NOT NULL,
    interval_days REAL NOT NULL DEFAULT 0 CHECK (interval_days >= 0),
    ease REAL NOT NULL DEFAULT 2.5 CHECK (ease >= 1.3 AND ease <= 3.0),
    repetitions INTEGER NOT NULL DEFAULT 0 CHECK (repetitions >= 0),
    lapses INTEGER NOT NULL DEFAULT 0 CHECK (lapses >= 0),
    last_rating INTEGER CHECK (last_rating BETWEEN 0 AND 3),
    last_reviewed_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')),
    PRIMARY KEY (artifact_id, card_key)
);
CREATE INDEX idx_flashcard_reviews_due ON flashcard_reviews(course_id, due_at);
