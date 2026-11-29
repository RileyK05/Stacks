-- Source passages and bounded, inferred cosine-similarity edges.

-- name: course_chunk_vectors
-- Every indexed chunk vector for a course under one embedding model.
-- Scoring happens in numpy (a course's vectors fit in memory).
SELECT chunk.chunk_id,
       emb.dimension,
       emb.embedding
FROM chunk_embeddings AS emb
JOIN chunks AS chunk ON chunk.chunk_id = emb.chunk_id
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE source.course_id = :course_id
  AND (source.status = 'indexed' OR EXISTS (SELECT 1 FROM source_indexes WHERE source_id = source.source_id))
  AND EXISTS (SELECT 1 FROM courses WHERE course_id = source.course_id AND deleted_at IS NULL
               AND owner_id = current_owner())
  AND emb.model = :model
ORDER BY chunk.chunk_id;

-- name: insert_graph_edge
INSERT INTO graph_edges
    (edge_id, course_id, model, chunk_a, chunk_b, weight, algorithm_version)
VALUES (:edge_id, :course_id, :model, :chunk_a, :chunk_b, :weight, :algorithm_version);

-- name: chunk_ids_by_source
SELECT chunk_id FROM chunks WHERE source_id = :source_id;

-- name: delete_edges_for_chunks
-- Rebuild edges touching a bounded set of chunks.
DELETE FROM graph_edges
WHERE course_id = :course_id
  AND model = :model
  AND (
      chunk_a IN (SELECT value FROM json_each(:chunk_ids))
      OR chunk_b IN (SELECT value FROM json_each(:chunk_ids))
  );

-- name: delete_course_edges
DELETE FROM graph_edges
WHERE course_id = :course_id
  AND model = :model;

-- name: course_graph_edges
-- With :source_ids, only edges between passages of those sources: the
-- caller drops the rest anyway, and a source page on a large course would
-- otherwise read every edge in the course.
SELECT chunk_a, chunk_b, weight
FROM graph_edges
WHERE course_id = :course_id
  AND model = :model
  AND (:source_ids IS NULL OR (
      chunk_a IN (SELECT chunk_id FROM chunks
                  WHERE source_id IN (SELECT value FROM json_each(:source_ids)))
      AND chunk_b IN (SELECT chunk_id FROM chunks
                      WHERE source_id IN (SELECT value FROM json_each(:source_ids)))))
  AND EXISTS (
      SELECT 1 FROM chunk_embeddings AS vector_a
      WHERE vector_a.chunk_id = graph_edges.chunk_a
        AND vector_a.model = :model
        AND vector_a.dimension = :dimension
        AND length(vector_a.embedding) = :dimension * 4
  )
  AND EXISTS (
      SELECT 1 FROM chunk_embeddings AS vector_b
      WHERE vector_b.chunk_id = graph_edges.chunk_b
        AND vector_b.model = :model
        AND vector_b.dimension = :dimension
        AND length(vector_b.embedding) = :dimension * 4
  );

