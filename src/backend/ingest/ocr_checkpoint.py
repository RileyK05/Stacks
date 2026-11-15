"""Durable OCR results for an interrupted or partial source ingestion."""

from __future__ import annotations

import hashlib
import json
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

    @classmethod
    def create(
        cls,
        source_id: UUID,
        file_hash: str,
        prompt: str,
        endpoint: ResolvedProvider,
        scale: float,
        max_pixels: int,
    ) -> OcrCheckpoint:
        identity = json.dumps(
            [
                "pdfium-png-v1",
                file_hash,
                prompt,
                scale,
                max_pixels,
                endpoint.name,
                endpoint.base_url,
                endpoint.model,
            ]
        )
        return cls(source_id, hashlib.sha256(identity.encode()).hexdigest(), endpoint)

    def load(self, conn: Connection, indexes: list[int]) -> dict[int, str]:
        requested = set(indexes)
        return {
            row["page_index"]: row["text"]
            for row in conn.execute(
                get("ocr_checkpoints", "load_pages"),
                {"source_id": self.source_id, "checkpoint_key": self.key},
            )
            if row["page_index"] in requested
        }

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
