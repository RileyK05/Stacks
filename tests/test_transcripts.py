"""WebVTT/SRT transcripts become timestamped, citable passages."""

from __future__ import annotations

from uuid import uuid4

import pytest
from src.backend.common import storage
from src.backend.common.schemas.base import SourceType
from src.backend.ingest.extract import EmptyExtractionError, extract
from src.backend.ingest.source_kind import infer_source_type


def _extract(content: str, mime: str):
    course_id = uuid4()
    source_id = uuid4()
    path = storage.write_stored(course_id, source_id, content.encode("utf-8"))
    try:
        return extract(course_id, source_id, mime, stored_encoding="identity")
    finally:
        path.unlink(missing_ok=True)
        path.parent.rmdir()


def test_vtt_cues_become_timestamped_passages() -> None:
    result = _extract(
        "\n".join(
            [
                "WEBVTT",
                "",
                "00:00:01.000 --> 00:00:04.500",
                "<v Instructor>Linear maps preserve addition</v>",
                "and scalar multiplication.",
                "",
                "00:01:20.000 --> 00:01:25.000",
                "A basis is a linearly independent spanning set.",
            ]
        ),
        "text/vtt",
    )
    assert "WEBVTT" not in result.text
    assert "Linear maps preserve addition and scalar multiplication." in result.text
    assert "A basis is a linearly independent spanning set." in result.text
    assert [span.label for span in result.locators] == ["0:01", "1:20"]
    first = result.locators[0]
    assert result.text[first.start : first.end] == (
        "Linear maps preserve addition and scalar multiplication."
    )
    assert result.locators[1].description == "ends 1:25"


def test_srt_parser_accepts_numeric_cue_ids_and_comma_timestamps() -> None:
    result = _extract(
        "1\n00:00:02,000 --> 00:00:05,000\nFirst point.\n\n"
        "2\n00:00:06,000 --> 00:00:09,000\nSecond &amp; final point.\n",
        "application/x-subrip",
    )
    assert "First point." in result.text
    assert "Second & final point." in result.text
    assert len(result.locators) == 1
    assert result.locators[0].label == "0:02"


def test_transcripts_without_cues_fail_loudly() -> None:
    with pytest.raises(EmptyExtractionError):
        _extract("WEBVTT\n\nnot a cue\n", "text/vtt")


def test_transcript_extensions_are_inferred_as_video() -> None:
    assert infer_source_type("lecture-4.vtt", "text/vtt") is SourceType.VIDEO
    assert (
        infer_source_type("lecture-4.srt", "application/x-subrip") is SourceType.VIDEO
    )
    assert infer_source_type("notes.md", "text/markdown") is SourceType.NOTES
