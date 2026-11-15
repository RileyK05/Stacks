"""Word, PowerPoint and Excel files as course sources (ingest/office.py):
uploaded like any file, indexed with citable locators, and readable in the
source viewer as the text ingestion saw."""

import io
import zipfile
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from src.backend.common import storage
from src.backend.common.db import connection
from src.backend.ingest import worker
from src.backend.ingest.office import OfficeFileError, docx_text, pptx_pages, xlsx_pages

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _docx() -> bytes:
    from docx import Document

    document = Document()
    document.add_heading("Cell biology", level=1)
    document.add_paragraph("Mitochondria make ATP.")
    document.add_heading("Organelles", level=2)
    document.add_paragraph("Ribosomes build proteins.", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Term"
    table.cell(0, 1).text = "Meaning"
    table.cell(1, 0).text = "ATP"
    table.cell(1, 1).text = "energy currency"
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _pptx() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    first = deck.slides.add_slide(deck.slide_layouts[1])
    first.shapes.title.text = "Photosynthesis"
    first.placeholders[1].text_frame.text = "Light reactions happen in thylakoids"
    first.notes_slide.notes_text_frame.text = "Mention chlorophyll"
    deck.slides.add_slide(deck.slide_layouts[6])  # blank: keeps its number
    third = deck.slides.add_slide(deck.slide_layouts[1])
    third.shapes.title.text = "Calvin cycle"
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Grades"
    sheet.append(["Student", "Score"])
    sheet.append(["Ada", 97.0])
    sheet.append([None, None])
    sheet.append(["Grace", 88.5])
    book.create_sheet("Empty")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_docx_headings_tables_and_lists_become_markdown() -> None:
    text = docx_text(_docx())
    assert "# Cell biology" in text and "## Organelles" in text
    assert "- Ribosomes build proteins." in text
    assert "Term | Meaning\nATP | energy currency" in text


def test_pptx_slides_keep_their_numbers_and_notes() -> None:
    pages = pptx_pages(_pptx())
    assert [label for label, _ in pages] == ["slide 1", "slide 2", "slide 3"]
    assert pages[0][1].splitlines()[0] == "Photosynthesis"
    assert "thylakoids" in pages[0][1] and "Notes: Mention chlorophyll" in pages[0][1]
    assert pages[1][1] == "" and pages[2][1] == "Calvin cycle"


def test_xlsx_sheets_become_pages_of_rows() -> None:
    pages = dict(xlsx_pages(_xlsx()))
    assert pages["sheet Grades"] == "Grades\nStudent | Score\nAda | 97\nGrace | 88.5"


def test_xlsx_keeps_formulas_and_distinguishes_missing_cached_results() -> None:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["Inputs", "With result", "No result"])
    sheet.append([2, "=A2*2", "=A2*3"])
    sheet.append([3, "=A3*2", None])
    original = io.BytesIO()
    book.save(original)
    edited = io.BytesIO()
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(edited, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "xl/worksheets/sheet1.xml":
                data = data.replace(b"<f>A2*2</f><v></v>", b"<f>A2*2</f><v>4</v>")
                data = data.replace(b"<f>A3*2</f><v></v>", b"<f>A3*2</f><v>6</v>")
            dst.writestr(name, data)
    assert xlsx_pages(edited)[0][1].endswith(
        "2 | 4 (formula =A2*2) | [formula =A2*3, no cached value]\n"
        "3 | 6 (formula =A3*2)"
    )


def test_a_non_office_zip_is_a_readable_error() -> None:
    with pytest.raises(OfficeFileError):
        docx_text(b"definitely not a zip")


def _upload(client: TestClient, course_id: str, name: str, body: bytes, mime: str):
    return client.post(
        f"/courses/{course_id}/sources",
        data={"source_type": "notes"},
        files={"file": (name, body, mime)},
    )


@pytest.mark.parametrize(
    ("name", "body", "mime", "locator_type", "label"),
    [
        ("notes.docx", _docx, DOCX, "section", "§ Cell biology"),
        ("lecture.pptx", _pptx, PPTX, "slide", "slide 1"),
        ("grades.xlsx", _xlsx, XLSX, "sheet", "sheet Grades"),
    ],
)
def test_office_files_upload_index_and_open_in_the_viewer(
    client: TestClient, name: str, body, mime: str, locator_type: str, label: str
) -> None:
    course_id = client.post("/courses", json={"name": "Office"}).json()["course_id"]
    # The OS often reports an Office file as a generic type; the extension wins.
    uploaded = _upload(client, course_id, name, body(), "text/plain")
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["mime_type"] == mime
    source_id = uploaded.json()["source_id"]

    assert worker.process_batch(limit=5) == (1, 1)
    listed = client.get(f"/courses/{course_id}/sources").json()
    assert listed[0]["status"] == "indexed", listed[0]["error_message"]

    with connection() as conn:
        locator = conn.execute(
            "SELECT locator_type, label FROM locators WHERE source_id = ?"
            " ORDER BY start LIMIT 1",
            (UUID(source_id),),
        ).fetchone()
        chunk = conn.execute(
            "SELECT chunk_id, text FROM chunks WHERE source_id = ? LIMIT 1",
            (UUID(source_id),),
        ).fetchone()
    assert (locator["locator_type"], locator["label"]) == (locator_type, label)

    viewer = client.get(f"/courses/{course_id}/sources/{source_id}/content")
    assert viewer.status_code == 200
    assert viewer.headers["content-type"].startswith("text/plain")
    assert chunk["text"][:40] in viewer.text, "a cited passage is findable in the view"


def test_reindex_repairs_old_generic_mime_without_changing_the_original(
    client: TestClient,
):
    course_id = client.post("/courses", json={"name": "Legacy Office"}).json()[
        "course_id"
    ]
    original = _docx()
    uploaded = _upload(client, course_id, "notes.docx", original, DOCX).json()
    source_id = uploaded["source_id"]
    assert worker.process_batch(limit=5) == (1, 1)
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET mime_type='text/plain' WHERE source_id=?", (source_id,)
        )
        conn.commit()

    base = f"/courses/{course_id}/sources"
    assert client.post(f"{base}/{source_id}/reindex").status_code == 200
    assert worker.process_batch(limit=5) == (1, 1)
    assert client.get(base).json()[0]["mime_type"] == DOCX
    assert "Mitochondria make ATP." in client.get(f"{base}/{source_id}/content").text
    assert (
        storage.read_stored(
            UUID(course_id),
            UUID(source_id),
            uploaded["stored_encoding"],
            max_decompressed_bytes=len(original),
        )
        == original
    )


def test_a_corrupt_office_file_fails_with_a_reason(client: TestClient) -> None:
    course_id = client.post("/courses", json={"name": "Office"}).json()["course_id"]
    broken = _upload(client, course_id, "broken.docx", b"not a zip", DOCX)
    assert broken.status_code == 201
    assert worker.process_batch(limit=5) == (1, 0)
    row = client.get(f"/courses/{course_id}/sources").json()[0]
    assert row["status"] == "failed"
    assert "Word file" in row["error_message"] or "Office file" in row["error_message"]
