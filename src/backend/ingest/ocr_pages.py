"""Split a multimodal OCR model's output back into per-page texts.

Shared by the ingest pipeline's OCR stage (`orchestrator.py`) and the
Office add-in's screenshot reader (`office_reader/screens.py`) so page
alignment behaves identically in both. The OCR prompt asks for a sentinel
separator between pages; when the model does not comply we cannot invent
page alignment, so the response is rejected for that batch.

v2 uses ``<<<STACKS_PAGE>>>`` on its own line. A scanned page can itself
contain a Markdown rule (``---``), which v1 used as the separator: one such
rule in a batch made the split ambiguous, and the orchestrator then re-read
every page of the batch one by one. The marker is rare enough that a real
transcript will not contain it, and the parser still accepts v1 output so
existing OCR checkpoints and cached replies remain valid.
"""

from __future__ import annotations

import re

# The v2 prompt and the prompt it replaced. The checkpoint keeps the
# prompt text in its identity, so v2 loads v1 results through the legacy
# key instead of re-OCR'ing a source that already finished.
OCR_PROMPT = "ocr_pages"
LEGACY_OCR_PROMPTS = ("ocr",)

OCR_PAGE_BOUNDARY = "\n\n---\n\n"
OCR_PAGE_MARKER = "<<<STACKS_PAGE>>>"
_PAGE_BOUNDARY = re.compile(r"(?:^|(?:\r?\n)+)[ \t]*---[ \t]*(?=\r?\n|$)")
_PAGE_MARKER = re.compile(
    r"(?:^|(?:\r?\n)+)[ \t]*" + re.escape(OCR_PAGE_MARKER) + r"[ \t]*(?=\r?\n|$)"
)


def split_ocr_pages(text: str, page_count: int) -> list[str]:
    if page_count < 1:
        raise ValueError("OCR requires at least one page")

    def clean(part: str) -> str:
        stripped = part.strip()
        return "" if stripped.casefold() == "[blank]" else stripped

    if page_count == 1:
        # One rendered page is the whole reply, separator or not: a Markdown
        # rule inside the page must not fail the page (R4-NEW-d).
        return [clean(text)]
    # A v2 reply may also contain a real Markdown rule; the unique marker
    # takes precedence when present. A v1 reply (or a cached checkpoint's
    # source prompt) has no marker and keeps the old parse.
    parts = (_PAGE_MARKER if _PAGE_MARKER.search(text) else _PAGE_BOUNDARY).split(text)
    # A leading or trailing separator adds an empty part; strip as many empty
    # ends as it takes to reach the page count, including both at once
    # (R5-NEW-g).
    while len(parts) > page_count and not parts[-1].strip():
        parts.pop()
    while len(parts) > page_count and not parts[0].strip():
        parts.pop(0)
    if len(parts) == page_count:
        return [clean(part) for part in parts]
    raise ValueError("OCR page boundaries do not match the rendered pages")
