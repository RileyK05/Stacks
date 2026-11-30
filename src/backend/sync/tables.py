"""What syncs, keyed how, and which course a row belongs to (phase 7).

The data classes are in docs/plan-dual-edition.md ("Sync"). Authored state,
write-once derived data and the Canvas mirror are logged by triggers
(migrations 036, 037); this module says how each logged table travels:

- `KEYS`: the columns that identify a row on every device. They match the
  triggers' row keys, which tests/test_sync.py checks against the schema.
- `ORDER`: parents before children, so a snapshot or a batch applies
  without breaking a foreign key.
- `PARENT`: for a table without `course_id`, the column and table that lead
  to its course. A row syncs only if its course is cloud-synced (DE-04).
- `LOCAL_COLUMNS`: values that only mean something on one device (a file
  path, a rowid). They never travel; each side keeps or sets its own.

Account-level rows with no course (the global assistant's threads and
messages, core-method observations) are logged but stay on the device in
V1: the per-course cloud toggle can't cover them.
"""

from __future__ import annotations

ORDER: tuple[str, ...] = (
    "courses",
    "sources",
    "locators",
    "passage_containers",
    "chunks",
    "chunk_locators",
    "passage_windows",
    "chunk_embeddings",
    "source_indexes",
    "ocr_checkpoints",
    "source_weeks",
    "citation_snapshots",
    "retrieval_traces",
    "conversations",
    "messages",
    "artifacts",
    "artifact_versions",
    "flashcard_reviews",
    "assessments",
    "course_memories",
    "learning_observations",
    "learning_misconceptions",
    "learning_teaching_events",
    "learning_experiments",
    "practice_suites",
    "practice_help",
    "practice_runs",
    "practice_assessments",
    "practice_feedback",
    "probe_sessions",
    "work_sessions",
    "work_turns",
    "work_documents",
    "assistant_notes",
    "canvas_courses",
    "canvas_items",
)

KEYS: dict[str, tuple[str, ...]] = {
    "courses": ("course_id",),
    "sources": ("source_id",),
    "locators": ("locator_id",),
    "passage_containers": ("container_id",),
    "chunks": ("chunk_id",),
    "chunk_locators": ("chunk_id", "locator_id"),
    "passage_windows": ("window_id",),
    "chunk_embeddings": ("chunk_id",),
    "source_indexes": ("source_id",),
    "ocr_checkpoints": ("source_id", "page_index"),
    "source_weeks": ("source_id", "origin", "week"),
    "citation_snapshots": ("chunk_id",),
    "retrieval_traces": ("trace_id",),
    "conversations": ("conversation_id",),
    "messages": ("message_id",),
    "artifacts": ("artifact_id",),
    "artifact_versions": ("artifact_id", "version"),
    "flashcard_reviews": ("artifact_id", "card_key"),
    "assessments": ("assessment_id",),
    "course_memories": ("memory_id",),
    "learning_observations": ("observation_id",),
    "learning_misconceptions": ("misconception_id",),
    "learning_teaching_events": ("event_id",),
    "learning_experiments": ("experiment_id",),
    "practice_suites": ("suite_id",),
    "practice_help": ("help_id",),
    "practice_runs": ("run_id",),
    "practice_assessments": ("suite_id", "question_index"),
    "practice_feedback": ("suite_id", "question_index", "target"),
    "probe_sessions": ("probe_id",),
    "work_sessions": ("session_id",),
    "work_turns": ("request_id",),
    "work_documents": ("session_id", "revision"),
    "assistant_notes": ("note_id",),
    "canvas_courses": ("course_id",),
    "canvas_items": ("course_id", "kind", "canvas_key"),
}

# Logged, but kept on the device in V1 (no course to scope them by).
DEVICE_ONLY_IN_V1: frozenset[str] = frozenset(
    {
        "assistant_threads",
        "assistant_messages",
        "assistant_course_chats",
        "core_method_observations",
    }
)

PARENT: dict[str, tuple[str, str]] = {
    "artifact_versions": ("artifact_id", "artifacts"),
    "messages": ("conversation_id", "conversations"),
    "work_turns": ("session_id", "work_sessions"),
    "work_documents": ("session_id", "work_sessions"),
    "practice_assessments": ("suite_id", "practice_suites"),
    "practice_feedback": ("suite_id", "practice_suites"),
    "practice_help": ("suite_id", "practice_suites"),
    "source_weeks": ("source_id", "sources"),
    "locators": ("source_id", "sources"),
    "passage_containers": ("source_id", "sources"),
    "source_indexes": ("source_id", "sources"),
    "ocr_checkpoints": ("source_id", "sources"),
    "chunks": ("source_id", "sources"),
    "chunk_locators": ("chunk_id", "chunks"),
    "passage_windows": ("chunk_id", "chunks"),
    "chunk_embeddings": ("chunk_id", "chunks"),
}

LOCAL_COLUMNS: dict[str, frozenset[str]] = {
    # Where and how this device stored the file: each side stores its own
    # copy (sync/engine.py, blobs) and records its own.
    "sources": frozenset({"uri", "stored_encoding"}),
    "chunks": frozenset({"chunk_rowid"}),
}

# Versioned records: a version is never edited, so two devices writing the
# same version number concurrently wrote two different versions. The hub
# keeps both by renumbering the later one (engine.apply_push).
VERSIONED: dict[str, str] = {"artifact_versions": "version"}

# Self-referencing tables, parents first when logged in bulk.
BACKFILL_ORDER: dict[str, str] = {"passage_containers": " ORDER BY level"}

assert set(ORDER) == set(KEYS)
assert set(PARENT) <= set(KEYS)


def synced(table: str) -> bool:
    return table in KEYS


def rank(table: str) -> int:
    return ORDER.index(table)
