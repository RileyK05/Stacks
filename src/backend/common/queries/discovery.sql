-- Read-only discovery: library overview and cross-course search.
-- Every query spans roots, so each filters by current_owner() (rule 5).

-- name: library_counts
SELECT
    (SELECT COUNT(*) FROM courses AS course
     WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()) AS courses,
    (SELECT COUNT(*) FROM sources AS source
     JOIN courses AS course ON course.course_id = source.course_id
     WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()) AS sources,
    (SELECT COUNT(*) FROM source_indexes AS index_row
     JOIN sources AS source ON source.source_id = index_row.source_id
     JOIN courses AS course ON course.course_id = source.course_id
     WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()) AS indexed_sources,
    (SELECT COUNT(*) FROM artifacts AS artifact
     JOIN courses AS course ON course.course_id = artifact.course_id
     WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()) AS artifacts,
    (SELECT COUNT(*) FROM conversations AS conversation
     JOIN courses AS course ON course.course_id = conversation.course_id
     WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()) AS chats,
    (SELECT COUNT(*) FROM assistant_threads
     WHERE owner_id = current_owner()) AS assistant_threads,
    (SELECT COUNT(*) FROM assistant_notes
     WHERE owner_id = current_owner()) AS notes,
    (SELECT COUNT(*) FROM assessments AS assessment
     JOIN courses AS course ON course.course_id = assessment.course_id
     WHERE course.deleted_at IS NULL AND course.owner_id = current_owner() AND assessment.status = 'open')
        AS assessments_open;

-- name: library_courses
-- Every live course with the counts and latest activity the library needs
-- for its cards. Timestamps from aggregate subqueries come back as text.
SELECT course.course_id, course.name, course.created_at,
       (SELECT COUNT(*) FROM sources AS source
        WHERE source.course_id = course.course_id) AS source_count,
       (SELECT COUNT(*) FROM sources AS source
        JOIN source_indexes AS index_row ON index_row.source_id = source.source_id
        WHERE source.course_id = course.course_id) AS indexed_source_count,
       (SELECT COUNT(*) FROM artifacts AS artifact
        WHERE artifact.course_id = course.course_id) AS artifact_count,
       (SELECT COUNT(*) FROM conversations AS conversation
        WHERE conversation.course_id = course.course_id) AS chat_count,
       (SELECT updated_at FROM conversations AS conversation
        WHERE conversation.course_id = course.course_id
        ORDER BY updated_at DESC LIMIT 1) AS last_chat_at,
       (SELECT updated_at FROM artifacts AS artifact
        WHERE artifact.course_id = course.course_id
        ORDER BY updated_at DESC LIMIT 1) AS last_artifact_at,
       (SELECT due_date FROM assessments AS assessment
        WHERE assessment.course_id = course.course_id
          AND assessment.status = 'open'
          AND assessment.due_date IS NOT NULL
          AND assessment.due_date >= :today
        ORDER BY due_date, due_time IS NULL, due_time LIMIT 1) AS next_due
FROM courses AS course
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
ORDER BY course.name COLLATE NOCASE, course.course_id;

-- name: recent_chats
SELECT conversation.conversation_id, conversation.title, conversation.updated_at,
       conversation.course_id, course.name AS course_name,
       (SELECT COUNT(*) FROM messages AS message
        WHERE message.conversation_id = conversation.conversation_id) AS message_count
FROM conversations AS conversation
JOIN courses AS course ON course.course_id = conversation.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
ORDER BY conversation.updated_at DESC
LIMIT :limit;

-- name: recent_artifacts
SELECT artifact.artifact_id, artifact.title, artifact.kind, artifact.updated_at,
       artifact.course_id, course.name AS course_name
FROM artifacts AS artifact
JOIN courses AS course ON course.course_id = artifact.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
ORDER BY artifact.updated_at DESC
LIMIT :limit;

-- name: recent_threads
SELECT thread.thread_id, thread.title, thread.updated_at,
       (SELECT COUNT(*) FROM assistant_messages AS message
        WHERE message.thread_id = thread.thread_id) AS message_count
FROM assistant_threads AS thread
WHERE thread.owner_id = current_owner()
ORDER BY thread.updated_at DESC
LIMIT :limit;

-- name: search_courses
SELECT course.course_id, course.name, course.created_at AS updated_at
FROM courses AS course
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND instr(lower(course.name), lower(:q)) > 0
ORDER BY course.name COLLATE NOCASE, course.course_id
LIMIT :limit;

-- name: search_sources
SELECT source.source_id, source.filename, source.source_type, source.status,
       source.created_at AS updated_at, source.course_id,
       course.name AS course_name
FROM sources AS source
JOIN courses AS course ON course.course_id = source.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND (instr(lower(source.filename), lower(:q)) > 0
       OR instr(lower(source.source_type), lower(:q)) > 0)
ORDER BY source.created_at DESC
LIMIT :limit;

-- name: search_passages
-- One hit per file: the earliest passage that contains the query, so a
-- common word in a 300-page textbook does not bury every other result.
SELECT chunk.chunk_id, chunk.source_id, chunk.text, source.filename,
       source.course_id, course.name AS course_name,
       source.created_at AS updated_at
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
JOIN courses AS course ON course.course_id = source.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND source.status = 'indexed'
  AND instr(lower(chunk.text), lower(:q)) > 0
  AND chunk.chunk_index = (
      SELECT MIN(candidate.chunk_index)
      FROM chunks AS candidate
      WHERE candidate.source_id = chunk.source_id
        AND instr(lower(candidate.text), lower(:q)) > 0
  )
ORDER BY source.created_at DESC, source.filename COLLATE NOCASE, chunk.chunk_index
LIMIT :limit;

-- name: search_chats
SELECT conversation.conversation_id, conversation.title, conversation.updated_at,
       conversation.course_id, course.name AS course_name,
       (SELECT message.text FROM messages AS message
        WHERE message.conversation_id = conversation.conversation_id
          AND instr(lower(message.text), lower(:q)) > 0
        ORDER BY message.seq
        LIMIT 1) AS matched_text
FROM conversations AS conversation
JOIN courses AS course ON course.course_id = conversation.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND (instr(lower(conversation.title), lower(:q)) > 0
       OR EXISTS (
           SELECT 1 FROM messages AS message
           WHERE message.conversation_id = conversation.conversation_id
             AND instr(lower(message.text), lower(:q)) > 0
       ))
ORDER BY conversation.updated_at DESC
LIMIT :limit;

-- name: search_artifacts
SELECT artifact.artifact_id, artifact.title, artifact.kind, artifact.content,
       artifact.updated_at, artifact.course_id, course.name AS course_name
FROM artifacts AS artifact
JOIN courses AS course ON course.course_id = artifact.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND (instr(lower(artifact.title), lower(:q)) > 0
       OR instr(lower(CAST(artifact.content AS TEXT)), lower(:q)) > 0)
ORDER BY artifact.updated_at DESC
LIMIT :limit;

-- name: search_assessments
SELECT assessment.assessment_id, assessment.title, assessment.kind,
       assessment.due_date, assessment.updated_at, assessment.course_id,
       course.name AS course_name
FROM assessments AS assessment
JOIN courses AS course ON course.course_id = assessment.course_id
WHERE course.deleted_at IS NULL AND course.owner_id = current_owner()
  AND assessment.status <> 'dismissed'
  AND instr(lower(assessment.title), lower(:q)) > 0
ORDER BY assessment.due_date IS NULL, assessment.due_date, assessment.title
LIMIT :limit;

-- name: search_assistant_threads
SELECT thread.thread_id, thread.title, thread.updated_at,
       (SELECT message.text FROM assistant_messages AS message
        WHERE message.thread_id = thread.thread_id
          AND instr(lower(message.text), lower(:q)) > 0
        ORDER BY message.seq
        LIMIT 1) AS matched_text
FROM assistant_threads AS thread
WHERE thread.owner_id = current_owner()
  AND (instr(lower(thread.title), lower(:q)) > 0
   OR EXISTS (
       SELECT 1 FROM assistant_messages AS message
       WHERE message.thread_id = thread.thread_id
         AND instr(lower(message.text), lower(:q)) > 0
   ))
ORDER BY thread.updated_at DESC
LIMIT :limit;

-- name: search_notes
SELECT note.note_id, note.text, note.created_at AS updated_at, note.course_id,
       course.name AS course_name
FROM assistant_notes AS note
LEFT JOIN courses AS course ON course.course_id = note.course_id
WHERE note.owner_id = current_owner()
  AND (note.course_id IS NULL OR course.deleted_at IS NULL)
  AND instr(lower(note.text), lower(:q)) > 0
ORDER BY note.created_at DESC
LIMIT :limit;
