-- Postgres overrides for ../sources.sql (DE-03: only what differs).

-- name: prune_source_from_chats
-- Same rules as SQLite: removing the source may empty an explicit selection
-- (never widened to "all"), and it records a scope revision. Both SET
-- clauses read the row's old source_ids, as they do in SQLite.
UPDATE conversations
SET source_ids = CASE
        WHEN (SELECT count(*) FROM jsonb_array_elements_text(conversations.source_ids) AS e(id)
              WHERE e.id <> CAST(:source_id AS text)) = 0
        THEN '[]'::jsonb
        ELSE (SELECT jsonb_agg(e.id ORDER BY e.position)
              FROM jsonb_array_elements_text(conversations.source_ids)
                   WITH ORDINALITY AS e(id, position)
              WHERE e.id <> CAST(:source_id AS text))
    END,
    scope_revised_seq = (SELECT COALESCE(MAX(seq), 0) FROM messages
                         WHERE conversation_id = conversations.conversation_id),
    scope_revised_ids = CASE
        WHEN (SELECT count(*) FROM jsonb_array_elements_text(conversations.source_ids) AS e(id)
              WHERE e.id <> CAST(:source_id AS text)) = 0
        THEN '[]'::jsonb
        ELSE (SELECT jsonb_agg(e.id ORDER BY e.position)
              FROM jsonb_array_elements_text(conversations.source_ids)
                   WITH ORDINALITY AS e(id, position)
              WHERE e.id <> CAST(:source_id AS text))
    END
WHERE course_id = :course_id
  AND source_ids IS NOT NULL
  AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(conversations.source_ids) AS e(id)
              WHERE e.id = CAST(:source_id AS text));

-- name: snapshot_citations_before_reindex
INSERT INTO citation_snapshots
    (chunk_id, course_id, source_id, chunk_index, text, locator_type,
     label, description)
SELECT chunk.chunk_id, source.course_id, chunk.source_id, chunk.chunk_index,
       chunk.text, locator.locator_type, locator.label, locator.description
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
JOIN locators AS locator ON locator.locator_id = chunk.locator_id
WHERE chunk.source_id = :source_id AND source.course_id = :course_id
  AND chunk.chunk_id IN (
      SELECT value FROM retrieval_traces AS trace,
          json_each(trace.retrieved_chunk_ids -> 'chunk_ids')
      WHERE trace.course_id = :course_id
      UNION
      SELECT value FROM artifacts AS artifact, json_each(artifact.sources)
      WHERE artifact.course_id = :course_id
      UNION
      SELECT value FROM artifact_versions AS version
      JOIN artifacts AS artifact ON artifact.artifact_id = version.artifact_id,
          json_each(version.sources)
      WHERE artifact.course_id = :course_id
  )
ON CONFLICT DO NOTHING;
