from __future__ import annotations

from pydantic import BaseModel, Field
from src.backend.common.config import PROJECT_ROOT
from src.backend.common.toml_cache import load_toml


class WhisperPolicy(BaseModel):
    enabled: bool = False
    binary: str = ""
    model: str = ""
    ffmpeg: str = ""
    language: str = Field(default="auto", max_length=16)
    threads: int = Field(default=0, ge=0, le=128)


class TranscriptionPolicy(BaseModel):
    version: str
    whisper: WhisperPolicy


def load_transcription_policy() -> TranscriptionPolicy:
    raw = load_toml(PROJECT_ROOT / "configs/transcription.toml")
    return TranscriptionPolicy(
        version=raw["version"]["transcription_config_version"],
        whisper=raw["whisper"],
    )


def transcription_available(policy: TranscriptionPolicy | None = None) -> bool:
    policy = policy or load_transcription_policy()
    whisper = policy.whisper
    return bool(whisper.enabled and whisper.binary and whisper.model)
