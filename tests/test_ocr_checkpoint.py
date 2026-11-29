"""OCR checkpoints survive a prompt-version change without a re-read."""

from src.backend.common.db import connection
from src.backend.common.providers import ResolvedProvider
from src.backend.ingest.ocr_checkpoint import OcrCheckpoint
from tests.factories import insert_source, make_course

ENDPOINT = ResolvedProvider(
    name="local",
    base_url="http://127.0.0.1:11434",
    model="vision",
    api_key=None,
    is_local=True,
)


def test_v2_checkpoint_loads_pages_saved_under_the_v1_prompt() -> None:
    course = make_course()
    source = insert_source(course.course_id)
    old = OcrCheckpoint.create(
        source, "file-hash", "old prompt", ENDPOINT, 2.0, 8_000_000
    )
    new = OcrCheckpoint.create(
        source,
        "file-hash",
        "new prompt",
        ENDPOINT,
        2.0,
        8_000_000,
        legacy_prompts=["old prompt"],
    )
    with connection() as conn:
        old.save(conn, {0: "page one", 1: " "})
        assert new.load(conn, [0, 1]) == {0: "page one"}, "blank pages stay unread"
        assert new.load(conn, [0]) == {0: "page one"}


def test_current_checkpoint_wins_over_a_legacy_page() -> None:
    course = make_course()
    source = insert_source(course.course_id)
    old = OcrCheckpoint.create(
        source, "file-hash", "old prompt", ENDPOINT, 2.0, 8_000_000
    )
    new = OcrCheckpoint.create(
        source,
        "file-hash",
        "new prompt",
        ENDPOINT,
        2.0,
        8_000_000,
        legacy_prompts=["old prompt"],
    )
    with connection() as conn:
        old.save(conn, {0: "v1 text"})
        new.save(conn, {0: "v2 text"})
        assert new.load(conn, [0]) == {0: "v2 text"}


def test_a_changed_render_or_model_does_not_load_legacy_pages() -> None:
    course = make_course()
    source = insert_source(course.course_id)
    old = OcrCheckpoint.create(
        source, "file-hash", "old prompt", ENDPOINT, 2.0, 8_000_000
    )
    changed = OcrCheckpoint.create(
        source,
        "file-hash",
        "new prompt",
        ENDPOINT,
        1.5,
        8_000_000,
        legacy_prompts=["old prompt"],
    )
    with connection() as conn:
        old.save(conn, {0: "page one"})
        assert changed.load(conn, [0]) == {}
