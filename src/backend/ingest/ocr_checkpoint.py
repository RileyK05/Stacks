"""Durable OCR results for an interrupted or partial source ingestion."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from src.backend.common.db import Connection
from src.backend.common.providers import ResolvedProvider
from src.backend.common.queries import get


@dataclass(frozen=True)
class OcrCheckpoint:
    source_id: UUID
    key: str
    endpoint: ResolvedProvider = field(repr=False)
    # Prompt identities a page may already have been read under. The OCR
    # prompt gained a unique page marker (v2); pages saved under v1 remain
    # good transcriptions, so a reindex loads them instead of paying for
    # the same images again.
    legacy_keys: tuple[str, ...] = ()

    @classmethod
    def create(
        cls,
        source_id: UUID,
        file_hash: str,
        prompt: str,
        endpoint: ResolvedProvider,
        scale: float,
        max_pixels: int,
        *,
        legacy_prompts: Sequence[str] = (),
    ) -> OcrCheckpoint:
        def identity(value: str) -> str:
            return hashlib.sha256(
                json.dumps(
                    [
                        "pdfium-png-v1",
                        file_hash,
                        value,
                        scale,
                        max_pixels,
                        endpoint.name,
                        endpoint.base_url,
                        endpoint.model,
                    ]
                ).encode()
            ).hexdigest()

        current = identity(prompt)
        legacy = tuple(
            key
            for key in dict.fromkeys(identity(item) for item in legacy_prompts)
            if key != current
        )
        return cls(source_id, current, endpoint, legacy)

    def load(self, conn: Connection, indexes: list[int]) -> dict[int, str]:
        """Newest prompt identity first; an older transcription is reused
        only for pages the new one has not produced yet."""
        requested = set(indexes)
        recognized: dict[int, str] = {}
        for checkpoint_key in (self.key, *self.legacy_keys):
            rows = conn.execute(
                get("ocr_checkpoints", "load_pages"),
                {"source_id": self.source_id, "checkpoint_key": checkpoint_key},
            )
            for row in rows:
                if row["page_index"] in requested:
                    recognized.setdefault(row["page_index"], row["text"])
        return recognized

    def save(self, conn: Connection, pages: dict[int, str]) -> None:
        records = [
            {
                "source_id": self.source_id,
                "checkpoint_key": self.key,
                "page_index": index,
                "text": text,
            }
            for index, text in pages.items()
            if text.strip()
        ]
        if records:
            conn.executemany(get("ocr_checkpoints", "save_page"), records)
            conn.commit()
