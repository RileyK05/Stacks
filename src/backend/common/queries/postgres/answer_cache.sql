-- Postgres overrides for ../answer_cache.sql (DE-03: only what differs).

-- name: course_fingerprint
-- Timestamps are typed, so they're cast before joining the text; Postgres
-- also wants the joined index columns named in GROUP BY (it only infers
-- functional dependency from the grouped table's own key).
    SELECT source.source_id::text || ':' || COALESCE(idx.file_hash, source.file_hash, '') || ':'
           || COALESCE(idx.revision, 'legacy') || ':'
           || COALESCE(MAX(run.completed_at)::text, '') AS part
    FROM sources AS source
    LEFT JOIN source_indexes idx ON idx.source_id = source.source_id
    LEFT JOIN ingestion_runs AS run
           ON run.source_id = source.source_id AND run.status = 'succeeded'
    WHERE source.course_id = :course_id
      AND (source.status = 'indexed' OR idx.source_id IS NOT NULL)
    GROUP BY source.source_id, idx.file_hash, idx.revision
    ORDER BY source.source_id;
