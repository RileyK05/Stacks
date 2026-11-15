-- name: load_pages
SELECT page_index, text FROM ocr_checkpoints
WHERE source_id = :source_id AND checkpoint_key = :checkpoint_key;

-- name: save_page
INSERT INTO ocr_checkpoints (source_id, checkpoint_key, page_index, text)
VALUES (:source_id, :checkpoint_key, :page_index, :text)
ON CONFLICT (source_id, page_index) DO UPDATE SET
    checkpoint_key = excluded.checkpoint_key, text = excluded.text;

-- name: clear_source
DELETE FROM ocr_checkpoints WHERE source_id = :source_id;
