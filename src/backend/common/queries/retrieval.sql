-- Decision 008: hybrid retrieval. Each named block is one seam; the
-- retrieval module merges their outputs into one cited candidate set.

-- name: keyword_candidates
-- The keyword seam: porter-stemmed FTS5 match ranked by bm25. `:match`
-- is built in Python from sanitized, stopword-filtered tokens joined with
-- OR (any term overlap counts; AND would miss chunks holding only part of
-- the query). bm25() is lower-is-better, so rank is its negation to keep
-- every seam "higher is better". Filtered by course so retrieval never
-- crosses courses.
SELECT chunk.chunk_id,
       chunk.source_id,
       chunk.locator_id,
       chunk.chunk_index,
       chunk.text,
       -bm25(chunks_fts) AS rank
FROM chunks_fts
JOIN chunks AS chunk ON chunk.chunk_rowid = chunks_fts.rowid
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunks_fts MATCH :match
  AND source.course_id = :course_id
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND EXISTS (SELECT 1 FROM courses WHERE course_id = source.course_id AND deleted_at IS NULL
               AND owner_id = current_owner())
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)))
ORDER BY rank DESC, chunk.chunk_index
LIMIT :limit;

-- name: embedding_rows
SELECT chunk.chunk_id, chunk.source_id, chunk.locator_id, chunk.chunk_index,
       window.dimension, window.embedding,
       window.char_start AS window_start, window.char_end AS window_end
FROM passage_windows AS window
JOIN chunks AS chunk ON chunk.chunk_id = window.chunk_id
JOIN sources AS source ON source.source_id = chunk.source_id
JOIN courses AS course ON course.course_id = source.course_id
WHERE source.course_id = :course_id AND course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND window.model = :model
  AND (source.status = 'indexed' OR EXISTS (
      SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)))
UNION ALL
SELECT chunk.chunk_id, chunk.source_id, chunk.locator_id, chunk.chunk_index,
       emb.dimension, emb.embedding, 0, length(chunk.text)
FROM chunk_embeddings AS emb
JOIN chunks AS chunk ON chunk.chunk_id = emb.chunk_id
JOIN sources AS source ON source.source_id = chunk.source_id
JOIN courses AS course ON course.course_id = source.course_id
WHERE source.course_id = :course_id AND course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND emb.model = :model
  AND NOT EXISTS (SELECT 1 FROM passage_windows WHERE chunk_id = chunk.chunk_id)
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)));

-- name: similar_candidates
SELECT chunk.chunk_id, chunk.source_id, chunk.locator_id, chunk.chunk_index,
       chunk.text, max(edge.weight) AS rank
FROM graph_edges AS edge
JOIN chunks AS chunk ON chunk.chunk_id = CASE
    WHEN edge.chunk_a IN (SELECT value FROM json_each(:chunk_ids)) THEN edge.chunk_b
    ELSE edge.chunk_a END
JOIN sources AS source ON source.source_id = chunk.source_id
JOIN courses AS course ON course.course_id = source.course_id
WHERE edge.course_id = :course_id AND edge.model = :model
  AND EXISTS (
      SELECT 1 FROM chunk_embeddings AS vector_a
      WHERE vector_a.chunk_id = edge.chunk_a
        AND vector_a.model = :model
        AND vector_a.dimension = :dimension
        AND length(vector_a.embedding) = :dimension * 4
  )
  AND EXISTS (
      SELECT 1 FROM chunk_embeddings AS vector_b
      WHERE vector_b.chunk_id = edge.chunk_b
        AND vector_b.model = :model
        AND vector_b.dimension = :dimension
        AND length(vector_b.embedding) = :dimension * 4
  )
  AND (edge.chunk_a IN (SELECT value FROM json_each(:chunk_ids))
       OR edge.chunk_b IN (SELECT value FROM json_each(:chunk_ids)))
  AND chunk.chunk_id NOT IN (SELECT value FROM json_each(:chunk_ids))
  AND source.course_id = :course_id AND course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)))
GROUP BY chunk.chunk_id
ORDER BY rank DESC, chunk.source_id, chunk.chunk_index
LIMIT :limit;

-- name: chunk_locator_labels
SELECT DISTINCT locator.label
FROM chunk_locators AS span
JOIN locators AS locator ON locator.locator_id = span.locator_id
WHERE span.chunk_id IN (SELECT value FROM json_each(:chunk_ids));

-- name: label_candidates
-- Explicit-address pin (plan-score-retrieval.md Phase 1): the keyword seam's
-- own tokenizer drops single characters, so "Table 2.2" becomes `"reproduce"
-- OR "table"`. This seam takes a route.label_phrase phrase ('"table 2 2"')
-- instead, so the exact table passage is pinned.
SELECT chunk.chunk_id,
       chunk.source_id,
       chunk.locator_id,
       chunk.chunk_index,
       chunk.text,
       -bm25(chunks_fts) AS rank
FROM chunks_fts
JOIN chunks AS chunk ON chunk.chunk_rowid = chunks_fts.rowid
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunks_fts MATCH :match
  AND source.course_id = :course_id
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND EXISTS (SELECT 1 FROM courses WHERE course_id = source.course_id AND deleted_at IS NULL
               AND owner_id = current_owner())
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)))
ORDER BY rank DESC, chunk.chunk_index
LIMIT :limit;

-- name: course_source_filenames
-- Source id + filename for a course's live sources, so address routing can
-- name a source the student refers to ("the Resendez reading") and infer a
-- source's week from its filename.
SELECT source.source_id, source.filename
FROM sources AS source
JOIN courses AS course ON course.course_id = source.course_id
WHERE source.course_id = :course_id
  AND course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id));

-- name: chunk_id_locator_labels
-- Per-chunk labels (no DISTINCT across chunks) so the retrieval eval can
-- score reciprocal rank at a candidate's own position (B-07).
SELECT span.chunk_id, locator.label
FROM chunk_locators AS span
JOIN locators AS locator ON locator.locator_id = span.locator_id
WHERE span.chunk_id IN (SELECT value FROM json_each(:chunk_ids));

-- name: course_source_types
-- Each searchable source's type and filename, so a question that names a
-- kind of source ("the Week 4 readings") or an author ("the Fraga reading")
-- can be limited to it.
SELECT source.source_id, source.source_type, source.filename
FROM sources AS source
JOIN courses AS course ON course.course_id = source.course_id
WHERE source.course_id = :course_id
  AND course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id));

-- name: embedding_fingerprint
-- Changes whenever embedding_rows would: rows added or removed, sources
-- re-indexed, renamed or deleted, the course trashed. Reads no vectors.
SELECT
  (SELECT count(*) || ':' || coalesce(max(window.rowid), 0)
     FROM passage_windows AS window
     JOIN chunks AS chunk ON chunk.chunk_id = window.chunk_id
     JOIN sources AS source ON source.source_id = chunk.source_id
    WHERE source.course_id = :course_id AND window.model = :model) AS windows,
  (SELECT count(*) || ':' || coalesce(max(emb.rowid), 0)
     FROM chunk_embeddings AS emb
     JOIN chunks AS chunk ON chunk.chunk_id = emb.chunk_id
     JOIN sources AS source ON source.source_id = chunk.source_id
    WHERE source.course_id = :course_id AND emb.model = :model) AS legacy,
  (SELECT group_concat(source.source_id || source.status || coalesce(idx.revision, ''))
     FROM sources AS source
     LEFT JOIN source_indexes AS idx ON idx.source_id = source.source_id
    WHERE source.course_id = :course_id) AS sources,
  (SELECT coalesce(deleted_at, '') FROM courses WHERE course_id = :course_id) AS deleted;
