"""PDF layout: selectable word boxes and a cited chunk's highlight boxes."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
from src.backend.common import storage
from tests.factories import insert_chunk, insert_source, make_course


def _figure_pdf() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (80, 40), (220, 40, 40)).save(buffer, format="JPEG")
    jpeg = buffer.getvalue()
    content = b"q 240 0 0 120 120 520 cm /Im1 Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /XObject << /Im1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /XObject /Subtype /Image /Width 80 /Height 40 "
        b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
        b"/Length "
        + str(len(jpeg)).encode()
        + b" >>\nstream\n"
        + jpeg
        + b"\nendstream",
        b"<< /Length "
        + str(len(content)).encode()
        + b" >>\nstream\n"
        + content
        + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n"
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size "
        + str(len(objects) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode()
        + b"\n%%EOF\n"
    )
    return bytes(out)


def _pdf(text: str) -> bytes:
    content = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(content)).encode()
        + b" >>\nstream\n"
        + content
        + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n"
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size "
        + str(len(objects) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode()
        + b"\n%%EOF\n"
    )
    return bytes(out)


def test_pdf_layout_has_selectable_words_and_highlights(client) -> None:
    course = make_course()
    source = insert_source(
        course.course_id, filename="hello.pdf", mime_type="application/pdf"
    )
    path = storage.write_stored(course.course_id, source, _pdf("Hello Linear Maps"))
    try:
        chunk = insert_chunk(source, "Hello Linear Maps", label="page 1")
        layout = client.get(
            f"/courses/{course.course_id}/sources/{source}/pages/1/layout",
            params={"chunk_id": str(chunk)},
        )
        assert layout.status_code == 200, layout.text
        data = layout.json()
        assert data["page_count"] == 1
        assert data["text_layer"] is True
        assert "Hello Linear Maps" in data["text"]
        words = [span["text"] for span in data["spans"]]
        assert words == ["Hello", "Linear", "Maps"]
        assert data["spans"][0]["y"] < data["height"] / 2
        assert data["highlights"], "the cited words are highlighted"
        assert len(data["highlights"]) == 3
        # Highlight boxes sit on the page.
        assert all(0 <= box["x"] < data["width"] for box in data["highlights"])
        assert all(0 <= box["y"] < data["height"] for box in data["highlights"])
    finally:
        Path(path).unlink(missing_ok=True)
        Path(path).parent.rmdir()


def test_pdf_figures_are_extracted_with_their_page_box(client) -> None:
    course = make_course()
    source = insert_source(
        course.course_id, filename="figure.pdf", mime_type="application/pdf"
    )
    path = storage.write_stored(course.course_id, source, _figure_pdf())
    try:
        found = client.get(
            f"/courses/{course.course_id}/sources/{source}/pages/1/figures"
        )
        assert found.status_code == 200, found.text
        data = found.json()
        assert len(data["figures"]) == 1
        figure = data["figures"][0]
        assert figure["data_url"].startswith("data:image/png;base64,")
        assert figure["width"] == 240 and figure["height"] == 120
        assert figure["y"] == 152
        assert (figure["width_px"], figure["height_px"]) == (80, 40)
    finally:
        Path(path).unlink(missing_ok=True)
        Path(path).parent.rmdir()


def test_a_blank_pdf_has_no_text_layer(client) -> None:
    course = make_course()
    source = insert_source(
        course.course_id, filename="blank.pdf", mime_type="application/pdf"
    )
    path = storage.write_stored(course.course_id, source, _pdf(""))
    try:
        layout = client.get(
            f"/courses/{course.course_id}/sources/{source}/pages/1/layout"
        )
        assert layout.status_code == 200
        assert layout.json()["text_layer"] is False
        assert layout.json()["spans"] == []
    finally:
        Path(path).unlink(missing_ok=True)
        Path(path).parent.rmdir()
