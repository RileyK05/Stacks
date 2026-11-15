"""Source weeks: stored, inferred from the syllabus outline, and routed.

The outline below is invented. It reproduces the shapes a real syllabus
outline took (near-identical surnames, one author read in two parts, one
excerpt series across three weeks, a file assigned in two weeks, a
textbook read nearly every week, glued bullets, non-reading lines) without
copying any course's material into this public repository.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from src.backend.common import course_archive, source_weeks, syllabus_outline
from src.backend.common.db import connection
from src.backend.retrieval import route
from tests.factories import insert_chunk, insert_source, make_course

OUTLINE = """\
Grading and policies. Week 1 attendance is not graded.
Course Outline & Required Readings
Week 1 (Aug 26) - Foundations
• Moreno and Paz, Ch. 1-3.
Week 2 (Aug 31) - Origins
• Ortiz, Ana. (2022) A Long Road. New York: Penguin. Ch. 1.
• No Class on September 2 (Annual Meeting)
Week 3 (Sep 9) - Conflict
•Valle-Jiménez, Omar. (2025) Remembering. Chapel Hill: UNC Press. pp. 19-33.
• Quintero, Luz. (1995) Walls. Berkeley: UC Press. pp. 13-38.
Week 4 (Sep 14 & 16) - Movements
• Ortis, Ben. (1967) "A Poem." Reprinted in an anthology.
• Beltrano, Cris. (2010) The Trouble. New York: Oxford.
Ch 1.
• Rivas, Eva, Juan Soto, and Mia Paz. (2025) Change. Cambridge: Polity. pp. 16-19.
Week 5 (Sep 21 & 23) - Identity
• Rivas, Eva, Juan Soto, and Mia Paz. (2025) Change. Cambridge: Polity. pp. 20-23.
• Moreno and Paz, Ch. 4-5.
• Mora, Gil (2014) Making Categories. Chicago: UCP. pp. 1-16.
6

Syllabus footer, Instructor: Prof. Example
Week 6 (Sep 28) - Migration
• Moreno and Paz, Ch. 9, pp. 191-194
• Quintero, Luz. (1995) Walls. Berkeley: UC Press. pp. 39-68.
• DeLuca, Sam and Tom de la Vega. (2015) Immigration. Boulder: Westview. pp. 75-96.
• September 30: FIRST EXAMINATION (In Person)
Week 7 (Oct 5 & 7) - Policy
• DeLuca, Sam and Tom de la Vega. (2015) Immigration. Boulder: Westview. pp. 203-223.
• Moreno and Paz, Ch. 9, pp. 184-191, 194-218.
• Rivas, Eva, Juan Soto, and Mia Paz. (2025) Change. Cambridge: Polity. pp. 23-35.
Week 8 - No Class on Oct 12 & 14
Week 9 (Oct 19 & 21) - Participation
• Moreno and Paz, Ch. 6 and pp. 129-143.
Week 13 (Nov 16) - Gender
• Beltrano, Cris. (2010) The Trouble. New York: Oxford. p. 47-55.
"""

EXPECTED = {
    "Ortiz_2022_Ch1.pdf": (2,),
    "Ortis_1967.pdf": (4,),
    "ValleJimenez_2025.pdf": (3,),
    "Quintero_1995_p13-38.pdf": (3,),
    "Quintero_1995_p39-68.pdf": (6,),
    "Beltrano_2010_Ch1.pdf": (4,),
    "RivasEtAl_2025_p16-19.pdf": (4,),
    "RivasEtAl_2025_p20-23.pdf": (5,),
    "RivasEtAl_2025_p23-35.pdf": (7,),
    "DeLucaDeLaVega_2015_p75-96_203-223.pdf": (6, 7),
    "Mora_2014_p1-16.pdf": (5,),
    "MorenoPaz_2021_Ch2.pdf": (1,),
}
UNPLACED = [
    # The whole textbook is read in five weeks: too vague to place.
    "MorenoPaz_2021.pdf",
    # "Mora" is not "Morales"; a different year is a different work.
    "Morales_2014.pdf",
    "Ortiz_2019.pdf",
    # Slides carry no author; their filename week is handled elsewhere.
    "Week5_Sep21.pdf",
]


def test_the_outline_places_each_reading_in_its_weeks() -> None:
    entries = syllabus_outline.parse_outline(OUTLINE)
    names = {uuid4(): name for name in [*EXPECTED, *UNPLACED]}
    matched = syllabus_outline.match_sources(entries, names)
    placed = {names[source_id]: weeks for source_id, weeks in matched.items()}
    assert placed == EXPECTED


def test_non_reading_lines_are_not_entries() -> None:
    surnames = {entry.surname for entry in syllabus_outline.parse_outline(OUTLINE)}
    assert surnames == {
        "Moreno",
        "Ortiz",
        "Valle-Jiménez",
        "Quintero",
        "Ortis",
        "Beltrano",
        "Rivas",
        "Mora",
        "DeLuca",
    }


def test_text_before_the_first_week_heading_is_not_an_outline() -> None:
    assert syllabus_outline.parse_outline("Ortiz, Ana. (2022) A Long Road.") == []


def test_hand_set_weeks_beat_the_filename_and_the_filename_beats_the_syllabus() -> None:
    resolve = source_weeks.resolve
    assert resolve("Week3_slides.pdf", {"syllabus": {6}}) == source_weeks.SourceWeeks(
        (3,), "filename"
    )
    assert resolve("reading.pdf", {"syllabus": {7, 6}}) == source_weeks.SourceWeeks(
        (6, 7), "syllabus"
    )
    assert resolve(
        "Week3_slides.pdf", {"user": {4}, "syllabus": {6}}
    ) == source_weeks.SourceWeeks((4,), "user")
    # A hand-set "no week" (stored as 0) is an answer, not a fallback.
    assert resolve("Week3_slides.pdf", {"user": {0}}) == source_weeks.SourceWeeks(
        (), "user"
    )
    assert resolve("reading.pdf", {}) == source_weeks.NO_WEEKS


def _set_syllabus(source_id: UUID) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET source_type = 'syllabus' WHERE source_id = ?",
            (source_id,),
        )
        conn.commit()


def test_a_week_filter_finds_a_weeks_readings_not_only_its_slides() -> None:
    """The reading's filename names no week, so a filename-only filter
    matched the week's slides and dropped its readings."""
    course = make_course("Outline Course")
    syllabus = insert_source(course.course_id, filename="Syllabus_F26.pdf")
    _set_syllabus(syllabus)
    insert_chunk(syllabus, OUTLINE)
    slides = insert_source(course.course_id, filename="Week2_Aug31.pdf")
    reading = insert_source(course.course_id, filename="Ortiz_2022_Ch1.pdf")
    other = insert_source(course.course_id, filename="Quintero_1995_p13-38.pdf")
    with connection() as conn:
        before = route.week_sources(conn, course.course_id, (2,))
        assert source_weeks.refresh_syllabus_weeks(conn, course.course_id) == 2
        conn.commit()
        after = route.week_sources(conn, course.course_id, (2,))
        placed = source_weeks.course_weeks(conn, course.course_id)
    assert before == (slides,)
    assert set(after or ()) == {slides, reading}
    assert placed[other] == source_weeks.SourceWeeks((3,), "syllabus")
    assert placed[syllabus] == source_weeks.NO_WEEKS


def test_a_refresh_replaces_stale_syllabus_weeks() -> None:
    course = make_course("Changed Outline")
    syllabus = insert_source(course.course_id, filename="syllabus.pdf")
    _set_syllabus(syllabus)
    insert_chunk(syllabus, OUTLINE)
    reading = insert_source(course.course_id, filename="Ortiz_2022_Ch1.pdf")
    with connection() as conn:
        source_weeks.refresh_syllabus_weeks(conn, course.course_id)
        conn.execute("DELETE FROM chunks WHERE source_id = ?", (syllabus,))
        source_weeks.refresh_syllabus_weeks(conn, course.course_id)
        conn.commit()
        placed = source_weeks.course_weeks(conn, course.course_id)
    assert placed[reading] == source_weeks.NO_WEEKS


def test_the_table_rejects_a_syllabus_row_without_a_week() -> None:
    course = make_course("Checks")
    source = insert_source(course.course_id)
    with connection() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO source_weeks (source_id, origin, week) VALUES (?, ?, 0)",
            (source, "syllabus"),
        )


def _upload(client: TestClient, course_id: str, name: str) -> str:
    response = client.post(
        f"/courses/{course_id}/sources",
        data={"source_type": "notes"},
        files={"file": (name, f"{name} body text".encode(), "text/plain")},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["source_id"])


def _listed(client: TestClient, course_id: str, source_id: str) -> dict[str, object]:
    rows = client.get(f"/courses/{course_id}/sources").json()
    return next(row for row in rows if row["source_id"] == source_id)


def test_weeks_are_set_cleared_and_validated_through_the_api(
    client: TestClient,
) -> None:
    course_id = client.post("/courses", json={"name": "API weeks"}).json()["course_id"]
    other = client.post("/courses", json={"name": "Other"}).json()["course_id"]
    source_id = _upload(client, course_id, "Week3_notes.txt")
    url = f"/courses/{course_id}/sources/{source_id}/weeks"
    listed = _listed(client, course_id, source_id)
    assert (listed["weeks"], listed["week_origin"]) == ([3], "filename")

    updated = client.put(url, json={"weeks": [7, 6, 7]})
    assert updated.status_code == 200
    assert (updated.json()["weeks"], updated.json()["week_origin"]) == ([6, 7], "user")
    listed = _listed(client, course_id, source_id)
    assert (listed["weeks"], listed["week_origin"]) == ([6, 7], "user")

    none = client.put(url, json={"weeks": []}).json()
    assert (none["weeks"], none["week_origin"]) == ([], "user")
    reset = client.put(url, json={"weeks": None}).json()
    assert (reset["weeks"], reset["week_origin"]) == ([3], "filename")

    assert client.put(url, json={"weeks": [0]}).status_code == 422
    assert client.put(url, json={"weeks": [53]}).status_code == 422
    assert client.put(url, json={}).status_code == 422
    elsewhere = f"/courses/{other}/sources/{source_id}/weeks"
    assert client.put(elsewhere, json={"weeks": [1]}).status_code == 404


def test_hand_set_weeks_travel_in_a_course_export(
    client: TestClient, tmp_path: Path
) -> None:
    course_id = client.post("/courses", json={"name": "Portable"}).json()["course_id"]
    placed = _upload(client, course_id, "reading.txt")
    unplaced = _upload(client, course_id, "Week2_slides.txt")
    url = f"/courses/{course_id}/sources/{placed}/weeks"
    assert client.put(url, json={"weeks": [4, 5]}).status_code == 200

    exported = course_archive.export_course(UUID(course_id), tmp_path)
    imported = course_archive.import_course(exported.path)
    rows = {
        row["filename"]: (row["weeks"], row["week_origin"])
        for row in client.get(f"/courses/{imported.course.course_id}/sources").json()
    }
    assert rows == {
        "reading.txt": ([4, 5], "user"),
        "Week2_slides.txt": ([2], "filename"),
    }
    assert unplaced


def test_indexing_a_syllabus_places_the_courses_readings(client: TestClient) -> None:
    from src.backend.ingest import worker

    course_id = client.post("/courses", json={"name": "Indexed"}).json()["course_id"]
    syllabus = client.post(
        f"/courses/{course_id}/sources",
        data={"source_type": "syllabus"},
        files={"file": ("syllabus.txt", OUTLINE.encode(), "text/plain")},
    )
    assert syllabus.status_code == 201, syllabus.text
    reading = _upload(client, course_id, "Quintero_1995_p39-68.txt")
    assert worker.process_batch(limit=10) == (2, 2)
    listed = _listed(client, course_id, reading)
    assert (listed["weeks"], listed["week_origin"]) == ([6], "syllabus")
