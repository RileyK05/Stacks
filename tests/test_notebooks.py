"""Jupyter notebooks and code files are first-class course text."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from src.backend.common import storage
from src.backend.common.schemas.base import SourceType
from src.backend.ingest.extract import extract
from src.backend.ingest.source_kind import infer_source_type

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def test_notebook_cells_become_addressable_passages() -> None:
    course_id, source_id = uuid4(), uuid4()
    notebook = {
        "cells": [
            {"cell_type": "markdown", "source": ["# Linearity\n", "A definition."]},
            {"cell_type": "code", "source": ["def scale(x):\n", "    return 2 * x"]},
        ]
    }
    path = storage.write_stored(
        course_id, source_id, json.dumps(notebook).encode("utf-8")
    )
    try:
        result = extract(
            course_id,
            source_id,
            "application/x-ipynb+json",
            stored_encoding="identity",
        )
    finally:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    assert "# Linearity" in result.text
    assert "def scale" in result.text
    assert [span.label for span in result.locators] == ["cell 1", "cell 2"]
    assert result.locators[1].description == "code"
    assert (
        result.text[result.locators[0].start : result.locators[0].end]
        == "# Linearity\nA definition."
    )


def test_code_extensions_are_code_sources() -> None:
    assert infer_source_type("solve.py", "text/plain") is SourceType.CODE
    assert infer_source_type("analysis.R", "text/plain") is SourceType.CODE
    assert infer_source_type("notebook.ipynb", "application/x-ipynb+json") is (
        SourceType.CODE
    )
    assert infer_source_type("notes.md", "text/markdown") is SourceType.NOTES
