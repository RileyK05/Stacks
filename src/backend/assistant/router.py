"""Tools a request plainly asks for, run before the first model call.

A small local model often answers "make me a study plan" with a question
back instead of calling `plan`, even with the tool listed (measured with
MiniCPM5 2B). And when it does call it, deciding to costs a whole prompt
round. For requests whose wording names what they need, the matching
read-only lookups run first and their results are already in the first
prompt: one model call instead of two, and the small model has the data it
would have skipped.

The lookups change nothing and read no course text, so they never switch
off the write tools, and a wrong guess costs a few lines of the prompt,
never an action. The one routed write is an explicit "remember that …",
which is the student's own instruction.

A question about one course's content ("in Ecology, what is a trophic
level?", "quiz me on paging") goes straight to that course's tutor: zero
assistant calls, since the tutor's cited answer is the reply. It needs the
course named (or to be the only one) and a request shaped like a content
question, so "what should I do today?" is never sent to a tutor.
"""

from __future__ import annotations

import re

from src.backend.assistant.tools import Call, CourseInfo
from src.backend.tutor.compose import Intent, classify_intent

MAX_ROUTED = 2

# "Make / create / save … a study guide (quiz, flashcards…)": something to
# keep, so it goes to `make`, which saves it and opens it. "Quiz me on …"
# is practice in the chat and stays with the tutor.
_MAKE = re.compile(
    r"\b(?:make|create|build|generate|write|draft|save|prepare)\b.{0,60}?"
    r"\b(?:study\s+guide|guide|notes|summary\s+sheet|cheat\s*sheet|flash\s*cards?|"
    r"quiz(?:zes)?|practice\s+(?:test|exam|questions)|mind\s*map|slides|deck)\b",
    re.IGNORECASE | re.DOTALL,
)
# "Open / show me / take me to … progress (files, settings…)": a page of
# the app, which `open` reaches with no model call at all.
_OPEN = re.compile(
    r"^\W*(?:please\s+)?(?:open|show\s+me|go\s+to|take\s+me\s+to|bring\s+up)\s+"
    r"(?:my\s+|the\s+|this\s+course'?s?\s+)?"
    r"(?P<page>progress|sources|files|materials|saved\s+materials|deadlines|grades|"
    r"memory|settings|trash)\b",
    re.IGNORECASE,
)
_APP_PAGES = frozenset({"settings", "trash"})
_PLAN = re.compile(
    r"\b(?:study\s+plan|plan\s+(?:my|the|this|next|out)|schedule|timetable|"
    r"what\s+(?:should|do)\s+i\s+(?:study|work\s+on|focus\s+on|do\s+first)|"
    r"prioriti[sz]e|cram)\b",
    re.IGNORECASE,
)
_DUE = re.compile(
    r"\b(?:due|deadlines?|coming\s+up|upcoming|next\s+(?:exam|test|quiz)|"
    r"when\s+is\s+(?:my|the)\s+\w+)\b",
    re.IGNORECASE,
)
_GRADES = re.compile(
    r"\b(?:grades?|standing|gpa|how\s+am\s+i\s+doing|my\s+marks?|scores?)\b",
    re.IGNORECASE,
)
_PROGRESS = re.compile(
    r"\b(?:weak(?:est|ness(?:es)?)?|struggl\w*|progress|mastery|"
    r"what\s+should\s+i\s+practi[cs]e|where\s+am\s+i\s+(?:behind|weak))\b",
    re.IGNORECASE,
)
# Asks about the material itself, not about the student's workload.
_CONTENT = re.compile(
    r"^\W*(?:(?:in|for|from)\s+[^,?]{2,60},\s*)?"
    r"(?:what(?:'s|\s+is|\s+are|\s+was|\s+were|\s+does)|who|why|how\s+(?:does|do|did|is|are|can)|"
    r"explain|define|describe|summari[sz]e|compare|give\s+me\s+an\s+example|"
    r"what\s+does\s+.+\s+mean)\b",
    re.IGNORECASE,
)
# Words that make it a question about the student's courses or work.
_ABOUT_STUDENT = re.compile(
    r"\b(?:courses|which\s+course|my\s+(?:week|day|work|classes)|i\s+(?:should|need|have))\b",
    re.IGNORECASE,
)
_WORKSPACE = frozenset(
    {Intent.QUIZ, Intent.DOCUMENT, Intent.SHEET, Intent.SLIDES, Intent.MIND_MAP}
)
_REMEMBER = re.compile(
    r"^\W*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:remember|note|keep\s+in\s+mind|don'?t\s+forget)\s*(?:that\s+|:\s*)?"
    r"(?P<fact>.{3,240}?)\W*$",
    re.IGNORECASE | re.DOTALL,
)
_WEEKS = re.compile(r"\b(two|2|three|3|four|4)\s+weeks?\b", re.IGNORECASE)
_WORDS = {"two": 2, "three": 3, "four": 4}


def _days(question: str, default: int) -> str:
    found = _WEEKS.search(question)
    if found:
        raw = found.group(1).lower()
        return str(7 * (_WORDS.get(raw) or int(raw)))
    if re.search(r"\b(?:month|semester|term)\b", question, re.IGNORECASE):
        return "30"
    if re.search(r"\b(?:today|tomorrow|tonight)\b", question, re.IGNORECASE):
        return "2"
    return str(default)


def mentioned_course(
    question: str, courses: list[tuple[str, CourseInfo]], *, named: bool = False
) -> str | None:
    """The handle of the one course the request names, or of the only
    course there is. A name counts when every word of it of 3+ letters (or
    its code, like "CS 161") appears in the request. `named` drops the
    only-course fallback: a note is filed under a course only when the
    student said which."""
    if len(courses) == 1 and not named:
        return courses[0][0]
    folded = question.casefold()
    hits = []
    for ref, info in courses:
        name = info.name.casefold()
        words = [w for w in re.findall(r"[a-z0-9]+", name) if len(w) >= 3]
        code = re.match(r"\s*([a-z]{2,5})\s*-?\s*(\d{2,4})", name)
        if (
            code
            and re.search(rf"\b{code.group(1)}\s*-?\s*{code.group(2)}\b", folded)
            or words
            and all(re.search(rf"\b{re.escape(w)}", folded) for w in words)
        ):
            hits.append(ref)
    return hits[0] if len(hits) == 1 else None


def route(
    question: str, courses: list[tuple[str, CourseInfo]], here: str | None = None
) -> list[Call]:
    """`here` is the course of the page the student asked from: the course
    a request means when it names none ("make flashcards from this")."""
    remembered = _REMEMBER.match(question)
    if remembered:
        # The student's own words, so this write is theirs, not something a
        # file talked the model into. Routed because a 2B model was measured
        # replying "Got it, I'll remember" without calling the tool.
        fact = remembered.group("fact").strip().rstrip(".!")
        if fact:
            fact = fact[0].upper() + fact[1:]
            course = mentioned_course(question, courses, named=True) or ""
            return [Call("remember", course, fact)]
    opened = _OPEN.match(question)
    if opened:
        page = opened.group("page").split()[-1].lower()
        if page in _APP_PAGES:
            return [Call("open", "", page)]
        target = mentioned_course(question, courses) or here
        if target:
            return [Call("open", target, page)]
    if not courses:
        return []
    calls: list[Call] = []
    course = mentioned_course(question, courses) or here or ""
    if course and _MAKE.search(question) and not _PLAN.search(question):
        return [Call("make", course, question.strip())]
    if _PLAN.search(question):
        calls.append(Call("plan", course, _days(question, 7)))
    elif _DUE.search(question):
        calls.append(Call("due", course, _days(question, 14)))
    if course and _GRADES.search(question):
        calls.append(Call("grades", course))
    if course and _PROGRESS.search(question):
        calls.append(Call("progress", course))
    if not calls and course and _for_the_tutor(question):
        return [Call("tutor", course, question.strip())]
    return calls[:MAX_ROUTED]


def _for_the_tutor(question: str) -> bool:
    if _ABOUT_STUDENT.search(question):
        return False
    intent = classify_intent(question)
    if intent in _WORKSPACE:
        return True
    return intent is Intent.ANSWER and bool(_CONTENT.search(question))
