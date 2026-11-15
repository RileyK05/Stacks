ALTER TABLE source_indexes ADD COLUMN embedding_fingerprint TEXT;

CREATE TABLE ocr_checkpoints (
    source_id UUID NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    checkpoint_key TEXT NOT NULL,
    page_index INTEGER NOT NULL CHECK (page_index >= 0),
    text TEXT NOT NULL,
    PRIMARY KEY (source_id, page_index)
);
