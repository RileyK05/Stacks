-- Confidence the student reported before submitting each answer. It is a
-- diagnostic signal (confident misses vs fragile recall), never part of the
-- capability score itself. The run keeps one entry per question; a null
-- entry means the student did not rate that question.
ALTER TABLE practice_runs ADD COLUMN confidence JSON NOT NULL DEFAULT '[]'
    CHECK (json_valid(confidence));

-- The same rating on the distilled observation, so calibration survives
-- deletion of the raw run like every other learning observation.
ALTER TABLE learning_observations ADD COLUMN confidence TEXT
    CHECK (confidence IN ('guess', 'unsure', 'confident'));
