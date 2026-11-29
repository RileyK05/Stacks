-- The study assistant (migration 028).

-- name: list_threads
SELECT thread.thread_id, thread.title, thread.model_choice,
       thread.created_at, thread.updated_at,
       COUNT(message.message_id) AS message_count
FROM assistant_threads AS thread
LEFT JOIN assistant_messages AS message ON message.thread_id = thread.thread_id
WHERE thread.owner_id = current_owner()
GROUP BY thread.thread_id
ORDER BY thread.updated_at DESC;

-- name: get_thread
SELECT thread.thread_id, thread.title, thread.model_choice, thread.summary,
       thread.summary_through, thread.created_at, thread.updated_at,
       (SELECT COUNT(*) FROM assistant_messages AS message
        WHERE message.thread_id = thread.thread_id) AS message_count
FROM assistant_threads AS thread
WHERE thread.thread_id = :thread_id AND thread.owner_id = current_owner();

-- name: create_thread
INSERT INTO assistant_threads (thread_id, title) VALUES (:thread_id, :title);

-- name: update_thread
UPDATE assistant_threads
SET title = :title, model_choice = :model_choice, updated_at = now_utc()
WHERE thread_id = :thread_id AND owner_id = current_owner();

-- name: delete_thread
DELETE FROM assistant_threads WHERE thread_id = :thread_id AND owner_id = current_owner();

-- name: touch_thread
UPDATE assistant_threads SET updated_at = now_utc() WHERE thread_id = :thread_id AND owner_id = current_owner();

-- name: set_title_if_empty
UPDATE assistant_threads SET title = :title
WHERE thread_id = :thread_id AND title = '' AND owner_id = current_owner();

-- name: set_summary
UPDATE assistant_threads
SET summary = :summary, summary_through = :summary_through
WHERE thread_id = :thread_id AND summary_through < :summary_through AND owner_id = current_owner();

-- name: messages
SELECT message_id, thread_id, seq, role, text, payload, created_at
FROM assistant_messages
WHERE thread_id = :thread_id
ORDER BY seq;

-- name: next_seq
SELECT COALESCE(MAX(seq), 0) + 1 AS seq
FROM assistant_messages WHERE thread_id = :thread_id;

-- name: add_message
INSERT INTO assistant_messages (message_id, thread_id, seq, role, text, payload)
VALUES (:message_id, :thread_id, :seq, :role, :text, :payload)
RETURNING message_id, thread_id, seq, role, text, payload, created_at;

-- name: notes
SELECT note.note_id, note.text, note.course_id, course.name AS course_name,
       note.origin, note.created_at
FROM assistant_notes AS note
LEFT JOIN courses AS course ON course.course_id = note.course_id
WHERE note.owner_id = current_owner()
  AND (note.course_id IS NULL OR course.deleted_at IS NULL)
ORDER BY note.created_at, note.note_id;

-- name: add_note
INSERT INTO assistant_notes (note_id, text, course_id, origin)
VALUES (:note_id, :text, :course_id, :origin);

-- name: update_note
UPDATE assistant_notes SET text = :text WHERE note_id = :note_id AND owner_id = current_owner();

-- name: delete_note
DELETE FROM assistant_notes WHERE note_id = :note_id AND owner_id = current_owner();

-- name: count_notes
SELECT COUNT(*) AS count FROM assistant_notes WHERE owner_id = current_owner();

-- name: course_chat
SELECT link.conversation_id
FROM assistant_course_chats AS link
JOIN conversations AS conversation
  ON conversation.conversation_id = link.conversation_id
WHERE link.thread_id = :thread_id AND link.course_id = :course_id
  AND link.owner_id = current_owner();

-- name: link_course_chat
INSERT INTO assistant_course_chats (thread_id, course_id, conversation_id)
VALUES (:thread_id, :course_id, :conversation_id)
ON CONFLICT (thread_id, course_id)
DO UPDATE SET conversation_id = excluded.conversation_id;

-- name: read_passage
-- The assistant's tools name ids the model chose, so each read checks the
-- row's owner itself rather than trusting an upstream lookup (rule 10).
SELECT chunk.text, source.filename
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunk.chunk_id = :chunk_id AND source.course_id = :course_id
  AND source.owner_id = current_owner();

-- name: source_opening
SELECT chunk.text
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunk.source_id = :source_id AND source.course_id = :course_id
  AND source.owner_id = current_owner()
ORDER BY chunk.chunk_index
LIMIT 4;

-- name: course_overview
SELECT summary, key_concepts FROM course_memories
WHERE course_id = :course_id AND owner_id = current_owner();

-- name: here_passage
-- The passage open on the student's page, checked against its source and
-- course so a stale or edited address names nothing.
SELECT chunk.text, chunk.chunk_index, source.filename
FROM chunks AS chunk
JOIN sources AS source ON source.source_id = chunk.source_id
WHERE chunk.chunk_id = :chunk_id AND chunk.source_id = :source_id
  AND source.course_id = :course_id AND source.owner_id = current_owner();

-- name: get_message
SELECT message_id, thread_id, seq, role, text, payload, created_at
FROM assistant_messages
WHERE thread_id = :thread_id AND message_id = :message_id
  AND owner_id = current_owner();

-- name: set_payload
UPDATE assistant_messages SET payload = :payload
WHERE message_id = :message_id AND owner_id = current_owner();
