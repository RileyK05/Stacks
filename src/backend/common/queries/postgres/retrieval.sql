-- Postgres overrides for ../retrieval.sql (DE-03: only what differs).
--
-- Full-text search: chunks.text_search is a generated tsvector with a GIN
-- index (the baseline's stand-in for FTS5). The match strings Python builds
-- for FTS5 ('"tok" OR "tok"', a quoted phrase for labels) are exactly
-- websearch_to_tsquery's syntax, so no Python changes. ts_rank is higher is
-- better, like -bm25; the funnel normalizes every seam before comparing.

-- name: keyword_candidates
SELECT chunk.chunk_id,
       chunk.source_id,
       chunk.locator_id,
       chunk.chunk_index,
       chunk.text,
       ts_rank(chunk.text_search, query) AS rank
FROM chunks AS chunk
CROSS JOIN websearch_to_tsquery('english', :match) AS query
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunk.text_search @@ query
  AND source.course_id = :course_id
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND EXISTS (SELECT 1 FROM courses WHERE course_id = source.course_id AND deleted_at IS NULL
               AND owner_id = current_owner())
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)))
ORDER BY rank DESC, chunk.chunk_index
LIMIT :limit;

-- name: label_candidates
SELECT chunk.chunk_id,
       chunk.source_id,
       chunk.locator_id,
       chunk.chunk_index,
       chunk.text,
       ts_rank(chunk.text_search, query) AS rank
FROM chunks AS chunk
CROSS JOIN websearch_to_tsquery('english', :match) AS query
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunk.text_search @@ query
  AND source.course_id = :course_id
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND EXISTS (SELECT 1 FROM courses WHERE course_id = source.course_id AND deleted_at IS NULL
               AND owner_id = current_owner())
  AND (:source_ids IS NULL OR source.source_id IN (SELECT value FROM json_each(:source_ids)))
ORDER BY rank DESC, chunk.chunk_index
LIMIT :limit;

-- name: embedding_fingerprint
-- No rowid in Postgres: a row's identity hash summed over the set changes
-- whenever a row is added, removed or replaced, which is all this needs.
SELECT
  (SELECT count(*) || ':' || coalesce(sum(hashtextextended(window.window_id::text, 0)), 0)
     FROM passage_windows AS window
     JOIN chunks AS chunk ON chunk.chunk_id = window.chunk_id
     JOIN sources AS source ON source.source_id = chunk.source_id
    WHERE source.course_id = :course_id AND window.model = :model) AS windows,
  (SELECT count(*) || ':' || coalesce(sum(hashtextextended(emb.chunk_id::text || emb.created_at::text, 0)), 0)
     FROM chunk_embeddings AS emb
     JOIN chunks AS chunk ON chunk.chunk_id = emb.chunk_id
     JOIN sources AS source ON source.source_id = chunk.source_id
    WHERE source.course_id = :course_id AND emb.model = :model) AS legacy,
  (SELECT string_agg(source.source_id::text || source.status || coalesce(idx.revision, ''), ','
                     ORDER BY source.source_id)
     FROM sources AS source
     LEFT JOIN source_indexes AS idx ON idx.source_id = source.source_id
    WHERE source.course_id = :course_id) AS sources,
  (SELECT coalesce(deleted_at::text, '') FROM courses WHERE course_id = :course_id) AS deleted;
