"""Optional local Whisper transcription: configured binary/model, no network."""

from __future__ import annotations

import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from src.backend.common import storage
from src.backend.common.transcription_config import (
    TranscriptionPolicy,
    WhisperPolicy,
)
from src.backend.ingest import extract
from src.backend.ingest.extract import TranscriptionError


def test_transcription_is_disabled_until_configured() -> None:
    course_id, source_id = uuid4(), uuid4()
    path = storage.write_stored(course_id, source_id, b"RIFF fake wav")
    try:
        with pytest.raises(TranscriptionError, match="Whisper"):
            extract.extract(
                course_id,
                source_id,
                "audio/wav",
                stored_encoding="identity",
            )
    finally:
        path.unlink(missing_ok=True)
        path.parent.rmdir()


def test_configured_whisper_output_becomes_a_timestamped_transcript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    course_id, source_id = uuid4(), uuid4()
    path = storage.write_stored(course_id, source_id, b"RIFF fake wav")
    policy = TranscriptionPolicy(
        version="1",
        whisper=WhisperPolicy(
            enabled=True,
            binary="fake-whisper",
            model="fake-model",
            language="auto",
        ),
    )
    monkeypatch.setattr(
        "src.backend.common.transcription_config.load_transcription_policy",
        lambda: policy,
    )
    monkeypatch.setattr(
        "src.backend.common.transcription_config.transcription_available",
        lambda _policy=None: True,
    )

    def run(args, **kwargs):
        assert args[0] == "fake-whisper"
        output = Path(args[args.index("-of") + 1])
        output.with_suffix(".vtt").write_text(
            "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nLinear maps preserve addition.\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(extract.subprocess, "run", run)
    try:
        result = extract.extract(
            course_id,
            source_id,
            "audio/wav",
            stored_encoding="identity",
        )
    finally:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    assert "Linear maps preserve addition." in result.text
    assert result.locators[0].label == "0:01"
    assert result.locators[0].locator_type == "timestamp"
