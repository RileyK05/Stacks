"""The ports the core runs on, whichever edition hosts it.

Core subsystems (ingest, rag, retrieval, graph, artifacts, student_model,
tutor, assistant, memory, evals) never reach for the keychain, a SQLite
file or the data folder themselves. They ask the active edition for its
adapters:

    from src.backend import ports
    ports.blobs().read(course_id, source_id, encoding, max_decompressed_bytes=n)

The desktop edition (`editions/desktop`) is the default, so nothing has to
opt in. The web edition installs itself with `use_edition` at startup
(docs/plan-dual-edition.md, "Core and ports").
"""

from __future__ import annotations

from src.backend.ports.actor import Actor, AuthMethod, EditionName
from src.backend.ports.blobs import BlobStore
from src.backend.ports.costs import CostMeter
from src.backend.ports.database import Database, Dialect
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
    "Dialect",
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
