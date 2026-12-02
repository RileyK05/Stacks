"""The ports the core runs on.

Core subsystems (ingest, rag, retrieval, graph, artifacts, student_model,
tutor, assistant, evals) never reach for the keychain, a SQLite
file or the data folder themselves. They ask the active edition for its
adapters:

    from src.backend import ports
    ports.blobs().read(course_id, source_id, encoding, max_decompressed_bytes=n)

The desktop edition (`editions/desktop`) is the default, so nothing has to
opt in; tests swap adapters with `use_edition`. Keeping the core behind
these ports keeps it testable and free of the desktop's specifics
(`scripts/check_core_imports.py` enforces it).
"""

from __future__ import annotations

from src.backend.ports.actor import Actor, AuthMethod, EditionName
from src.backend.ports.blobs import BlobStore
from src.backend.ports.costs import CostMeter
from src.backend.ports.database import Database
from src.backend.ports.edition import (
    Edition,
    active,
    blobs,
    costs,
    database,
    secrets,
    use_edition,
)
from src.backend.ports.jobs import JobRunner
from src.backend.ports.secrets import SecretStore

__all__ = [
    "Actor",
    "AuthMethod",
    "BlobStore",
    "CostMeter",
    "Database",
    "Edition",
    "EditionName",
    "JobRunner",
    "SecretStore",
    "active",
    "blobs",
    "costs",
    "database",
    "secrets",
    "use_edition",
]
