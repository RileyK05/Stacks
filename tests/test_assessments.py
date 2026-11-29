"""Assessments: read from the syllabus, kept in step with it, edited, graded.

The syllabus below is invented. It reproduces the shapes a real one took (a
grade breakdown with dates in parentheses, all-caps exam lines in the
outline, a final on its own line with a time and a room, a letter-grade
scale) and the lines that must not become assessments (prose that mentions a
percentage, "No Class" days, a review session), without copying any
course's material into this public repository.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from src.backend.common import assessments, course_archive, syllabus_assessments
from src.backend.common.db import connection
from src.backend.common.schemas.assessments import AssessmentUpdate
from src.backend.common.syllabus_assessments import Passage, Term, derive, key_of
from tests.factories import insert_chunk, insert_source, make_course

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")

GRADING = """\
Course Policies - Fall 2026
Participation counts for 15% of your final grade, so come to class.
Late papers lose 10% per day.
Your final grade will be calculated as follows:
Class Participation 15% (2 per week)
Response Papers (20%)
Midterm Exam ........ 25% (Oct 14)
Final Exam | 40%
Grading scale:
93 - 100% A | 73 - 76% C
90 - 92% A- | 70 - 72% C-
"""
OUTLINE = """\
Week 3 (Sep 14) - Foundations
• September 16: First response paper due (on the readings)
Week 7 (Oct 12) - Reform
• Monday, October 12: Exam review session
• October 14: MIDTERM EXAM (In Person, during our regular class)
• No Class on October 19 (Fall Break)
Week 12 (Nov 16) - Futures
• Group presentation due Nov. 18 by 5pm
Final Exam: December 15 at 9:00AM in Hall 104
"""


def _passages() -> list[Passage]:
    source = uuid4()
    return [Passage(source, "page 3", GRADING), Passage(source, "page 7", OUTLINE)]


def _derived() -> dict[str, syllabus_assessments.DerivedAssessment]:
    term = syllabus_assessments.infer_term([GRADING], [], date(2026, 8, 20))
    return {item.title: item for item in derive(_passages(), term)}


def test_the_syllabus_lists_each_assessment_with_its_weight_and_date() -> None:
    found = _derived()
    summary = {
        title: (item.kind, item.weight, item.due_date, item.due_time)
        for title, item in found.items()
    }
    assert summary == {
        "Class Participation": ("participation", 15.0, None, None),
        "Response Papers": ("paper", 20.0, None, None),
        "Midterm Exam": ("exam", 25.0, date(2026, 10, 14), None),
        "Final Exam": ("exam", 40.0, date(2026, 12, 15), "09:00"),
        "First response paper": ("paper", None, date(2026, 9, 16), None),
        "Group presentation": ("presentation", None, date(2026, 11, 18), "17:00"),
    }
    # Each fact keeps the lines it was read from, with their pages.
    assert [e.label for e in found["Midterm Exam"].evidence] == ["page 3", "page 7"]
    assert found["Final Exam"].evidence[-1].text.startswith("Final Exam: December 15")


def test_a_grading_scale_prose_and_class_days_are_not_assessments() -> None:
    titles = set(_derived())
    assert not any("review" in title.casefold() for title in titles)
    assert not any(
        "class" in title.casefold() and "Participation" not in title for title in titles
    )
    assert not any(title[0].isdigit() for title in titles)


def test_one_weighted_line_is_not_a_grade_breakdown() -> None:
    term = Term(2026, "fall")
    alone = [Passage(uuid4(), "page 1", "Extra Credit 5%\nSee the outline.")]
    assert derive(alone, term) == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("First Examination", "FIRST EXAMINATION"),
        ("Exam 1", "First Exam"),
        ("Exam II", "Second Examination"),
        ("Midterms", "Midterm"),
    ],
)
def test_titles_that_name_the_same_assessment_share_a_key(
    first: str, second: str
) -> None:
    assert key_of(first) == key_of(second)


def test_the_term_decides_the_year_of_a_date() -> None:
    infer = syllabus_assessments.infer_term
    assert infer(["Spring 2027 syllabus"], [], date(2026, 12, 1)) == Term(
        2027, "spring"
    )
    assert infer([""], ["Syllabus_F26_v2.pdf"], date(2026, 1, 1)) == Term(2026, "fall")
    assert infer([""], ["POLS347_notes.pdf"], date(2026, 9, 2)) == Term(2026, None, 9)
    # A fall course's January final belongs to the next year.
    late = [Passage(uuid4(), "page 1", "Final Exam: January 9")]
    (final,) = derive(late, Term(2026, "fall"))
    assert final.due_date == date(2027, 1, 9)


def _syllabus_course(text: str = GRADING + OUTLINE) -> tuple[UUID, UUID]:
    course = make_course("Graded Course")
    syllabus = insert_source(course.course_id, filename="Syllabus_F26.pdf")
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET source_type = 'syllabus' WHERE source_id = ?",
            (syllabus,),
        )
        conn.commit()
    insert_chunk(syllabus, text, label="page 3")
    return course.course_id, syllabus


def _by_title(course_id: UUID) -> dict[str, assessments.Assessment]:
    with connection() as conn:
        return {a.title: a for a in assessments.list_assessments(conn, course_id)}


def _refresh(course_id: UUID) -> int:
    with connection() as conn:
        count = assessments.refresh_syllabus_assessments(conn, course_id)
        conn.commit()
    return count


def _set_text(source_id: UUID, text: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE chunks SET text = ? WHERE source_id = ?", (text, source_id)
        )
        conn.commit()


def test_a_refresh_follows_the_syllabus_but_keeps_hand_edits_and_grades() -> None:
    course_id, syllabus = _syllabus_course()
    assert _refresh(course_id) == 6
    rows = _by_title(course_id)
    assert rows["Midterm Exam"].origin == "syllabus"
    assert rows["Midterm Exam"].evidence[0].label == "page 3"

    with connection() as conn:
        # A grade is progress: the row still follows the syllabus.
        assessments.update_assessment(
            conn,
            course_id,
            rows["Midterm Exam"].assessment_id,
            AssessmentUpdate(grade=88),
        )
        # A new weight is a definition: the row becomes hand-set.
        assessments.update_assessment(
            conn,
            course_id,
            rows["Final Exam"].assessment_id,
            AssessmentUpdate(weight=35),
        )
        # A dismissed syllabus row is a tombstone.
        assessments.remove_assessment(
            conn, course_id, rows["Group presentation"].assessment_id
        )
        conn.commit()

    rescheduled = (
        (GRADING + OUTLINE)
        .replace("Oct 14", "Oct 21")
        .replace("October 14", "October 21")
        .replace("Final Exam | 40%", "Final Exam | 45%")
    )
    rescheduled = rescheduled.replace("• Group presentation due Nov. 18 by 5pm\n", "")
    _set_text(syllabus, rescheduled)
    _refresh(course_id)
    rows = _by_title(course_id)
    midterm = rows["Midterm Exam"]
    assert (midterm.due_date, midterm.grade, midterm.origin) == (
        date(2026, 10, 21),
        88,
        "syllabus",
    )
    assert (rows["Final Exam"].weight, rows["Final Exam"].origin) == (35, "user")
    assert rows["Group presentation"].status == "dismissed"


def test_a_refresh_removes_untouched_rows_but_never_the_students_progress() -> None:
    course_id, syllabus = _syllabus_course()
    _refresh(course_id)
    rows = _by_title(course_id)
    with connection() as conn:
        assessments.update_assessment(
            conn,
            course_id,
            rows["Response Papers"].assessment_id,
            AssessmentUpdate(status="done"),
        )
        conn.commit()
    # The syllabus is not indexed yet (an import's readings came first).
    _set_text(syllabus, "")
    _refresh(course_id)
    assert set(_by_title(course_id)) == {"Response Papers"}


def test_use_the_syllabus_again_restores_an_edited_or_dismissed_row() -> None:
    course_id, _syllabus = _syllabus_course()
    _refresh(course_id)
    final = _by_title(course_id)["Final Exam"]
    with connection() as conn:
        assessments.update_assessment(
            conn, course_id, final.assessment_id, AssessmentUpdate(title="Last one")
        )
        assessments.remove_assessment(conn, course_id, final.assessment_id)
        restored = assessments.use_syllabus_again(conn, course_id, final.assessment_id)
        conn.commit()
    assert restored is not None
    assert (restored.title, restored.weight, restored.status, restored.origin) == (
        "Final Exam",
        40,
        "open",
        "syllabus",
    )


def test_standing_averages_only_graded_weighted_work() -> None:
    def item(weight: float | None, grade: float | None, status: str = "open"):
        return assessments.Assessment.model_validate(
            {
                "assessment_id": uuid4(),
                "course_id": uuid4(),
                "origin": "user",
                "from_syllabus": False,
                "from_canvas": False,
                "title": "x",
                "kind": "exam",
                "due_date": None,
                "due_time": None,
                "weight": weight,
                "grade": grade,
                "status": status,
                "evidence": [],
                "updated_at": "2026-11-14T00:00:00Z",
            }
        )

    result = assessments.standing(
        [
            item(20, 90),
            item(20, 70),
            item(40, None),
            item(10, 50, "dismissed"),
            item(None, 100),
        ]
    )
    assert (result.total_weight, result.graded_weight, result.earned) == (80, 40, 32)
    assert result.current_percent == 80.0
    assert assessments.standing([item(20, None)]).current_percent is None


def test_assessments_are_added_edited_removed_and_listed_through_the_api(
    client: TestClient,
) -> None:
    course_id = client.post("/courses", json={"name": "API grades"}).json()["course_id"]
    other = client.post("/courses", json={"name": "Elsewhere"}).json()["course_id"]
    base = f"/courses/{course_id}/assessments"
    created = client.post(
        base,
        json={
            "title": "Lab report",
            "kind": "assignment",
            "due_date": "2026-11-20",
            "due_time": "23:59",
            "weight": 10,
        },
    )
    assert created.status_code == 201, created.text
    item = created.json()
    assert (item["origin"], item["from_syllabus"], item["evidence"]) == (
        "user",
        False,
        [],
    )

    url = f"{base}/{item['assessment_id']}"
    patched = client.patch(url, json={"grade": 95, "due_time": None})
    assert patched.status_code == 200
    assert (patched.json()["grade"], patched.json()["due_time"]) == (95, None)
    listed = client.get(base).json()
    assert listed["standing"]["current_percent"] == 95
    assert [a["title"] for a in listed["assessments"]] == ["Lab report"]

    assert client.patch(url, json={"due_time": "25:00"}).status_code == 422
    assert client.patch(url, json={"title": None}).status_code == 422
    assert client.patch(url, json={"weight": 150}).status_code == 422
    elsewhere = f"/courses/{other}/assessments/{item['assessment_id']}"
    assert client.patch(elsewhere, json={"grade": 1}).status_code == 404
    assert client.post(f"{url}/use-syllabus").status_code == 409

    assert client.delete(url).status_code == 204
    assert client.get(base).json()["assessments"] == []
    assert client.delete(url).status_code == 404


def test_upcoming_lists_open_dated_work_across_live_courses(client: TestClient) -> None:
    today = date(2026, 11, 14)

    def add(course_id: str, title: str, offset: int, **extra: object) -> str:
        due = (today + timedelta(days=offset)).isoformat()
        response = client.post(
            f"/courses/{course_id}/assessments",
            json={"title": title, "due_date": due, **extra},
        )
        assert response.status_code == 201, response.text
        return str(response.json()["assessment_id"])

    first = client.post("/courses", json={"name": "Alpha"}).json()["course_id"]
    second = client.post("/courses", json={"name": "Beta"}).json()["course_id"]
    gone = client.post("/courses", json={"name": "Gone"}).json()["course_id"]
    add(first, "Soon", 2)
    add(second, "Today", 0)
    add(first, "Later", 30)
    add(first, "Finished", 1, status="done")
    add(gone, "Trashed", 1)
    assert client.delete(f"/courses/{gone}").status_code in (200, 204)

    upcoming = client.get(
        "/assessments/upcoming", params={"days": 14, "start": today.isoformat()}
    ).json()
    assert [(row["title"], row["course_name"]) for row in upcoming] == [
        ("Today", "Beta"),
        ("Soon", "Alpha"),
    ]


def test_assessments_and_progress_travel_in_a_course_export(
    client: TestClient, tmp_path: Path
) -> None:
    course_id = client.post("/courses", json={"name": "Portable"}).json()["course_id"]
    syllabus = client.post(
        f"/courses/{course_id}/sources",
        data={"source_type": "syllabus"},
        files={"file": ("syllabus.txt", (GRADING + OUTLINE).encode(), "text/plain")},
    )
    assert syllabus.status_code == 201, syllabus.text
    from src.backend.ingest import worker

    assert worker.process_batch(limit=5) == (1, 1)
    base = f"/courses/{course_id}/assessments"
    rows = {a["title"]: a for a in client.get(base).json()["assessments"]}
    assert (
        rows["Midterm Exam"]["evidence"][0]["source_id"] == syllabus.json()["source_id"]
    )
    midterm = rows["Midterm Exam"]["assessment_id"]
    assert client.patch(f"{base}/{midterm}", json={"grade": 91}).status_code == 200
    client.post(base, json={"title": "Office visit", "kind": "other"})

    exported = course_archive.export_course(UUID(course_id), tmp_path)
    imported = course_archive.import_course(exported.path)
    worker.process_batch(limit=5)
    new_base = f"/courses/{imported.course.course_id}/assessments"
    moved = {a["title"]: a for a in client.get(new_base).json()["assessments"]}
    assert set(moved) == set(rows) | {"Office visit"}
    assert moved["Midterm Exam"]["grade"] == 91
    assert moved["Midterm Exam"]["origin"] == "syllabus"
    new_source = moved["Midterm Exam"]["evidence"][0]["source_id"]
    assert new_source != syllabus.json()["source_id"]
