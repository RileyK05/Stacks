"""Saved chats: conversations API, chat context for the model, source
selection, per-chat model, rolling summary."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from src.backend.common import conversations_repo, provider, providers
from src.backend.common.db import connection
from src.backend.common.providers import ProviderChoice, TaskClass
from src.backend.tutor import chat
from tests.conftest import configure_test_provider
from tests.factories import (
    add_chunk,
    chunk_source_locator,
    insert_chunks,
    insert_source,
)

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")

ANSWER = "Linearity preserves addition and scaling [1]."


def _course(client: TestClient) -> str:
    course_id: str = client.post("/courses", json={"name": "Linear algebra"}).json()[
        "course_id"
    ]
    add_chunk(UUID(course_id), "linearity means preserving addition and scaling.")
    return course_id


def _chat(client: TestClient, course_id: str, **body: Any) -> str:
    response = client.post(f"/courses/{course_id}/conversations", json=body)
    assert response.status_code == 201, response.text
    conversation_id: str = response.json()["conversation_id"]
    return conversation_id


def _send(
    client: TestClient, course_id: str, chat_id: str, question: str, **extra: Any
):
    response = client.post(
        f"/courses/{course_id}/conversations/{chat_id}/messages",
        json={"question": question, **extra},
    )
    return response


def test_a_chat_is_saved_and_titled_from_its_first_question(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)

    turn = _send(client, course_id, chat_id, "What is linearity?")
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["question"]["role"] == "user"
    assert body["reply"]["answer"]["text"] == ANSWER
    assert body["reply"]["answer"]["chunk_ids"]
    assert body["conversation"]["title"] == "What is linearity?"

    opened = client.get(f"/courses/{course_id}/conversations/{chat_id}").json()
    assert [m["role"] for m in opened["messages"]] == ["user", "assistant"]
    trace_id = opened["messages"][1]["answer"]["trace_id"]
    citations = client.get(f"/courses/{course_id}/traces/{trace_id}/citations")
    assert citations.status_code == 200 and len(citations.json()) == 1, (
        "an old answer still opens its sources"
    )

    listed = client.get(f"/courses/{course_id}/conversations").json()
    assert [(c["conversation_id"], c["message_count"]) for c in listed] == [
        (chat_id, 2)
    ]


def test_unlimited_chats_listed_newest_first(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)
    first = _chat(client, course_id, title="Exam prep")
    second = _chat(client, course_id)
    _send(client, course_id, first, "What is linearity?")
    listed = [
        c["conversation_id"]
        for c in client.get(f"/courses/{course_id}/conversations").json()
    ]
    assert listed == [first, second]
    titles = {
        c["conversation_id"]: c["title"]
        for c in client.get(f"/courses/{course_id}/conversations").json()
    }
    assert titles[first] == "Exam prep", "a chosen title is kept"


def test_follow_ups_see_the_conversation_but_cite_only_material(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    _send(client, course_id, chat_id, "What is linearity?")
    _send(client, course_id, chat_id, "Give an example of it")

    first, second = (str(call["prompt"]) for call in calls)
    assert "Conversation so far" not in first
    assert "Conversation so far (context only)" in second
    assert "Student: What is linearity?" in second
    # Earlier citation numbers are dropped: they pointed at another list.
    assert "Tutor: Linearity preserves addition and scaling." in second
    fence = second.index("UNTRUSTED_COURSE_MATERIAL begin")
    assert second.index("Conversation so far") > fence, (
        "the conversation is inside the fence, as data"
    )


def test_chat_answers_skip_the_answer_cache(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    _send(client, course_id, chat_id, "What is linearity?")
    again = _send(client, course_id, chat_id, "What is linearity?").json()
    assert len(calls) == 2 and again["reply"]["answer"]["cached"] is False


def test_follow_up_search_includes_the_previous_questions() -> None:
    context = chat.ChatContext(
        summary="", recent=(), previous_questions=("Why?", "What is a basis?")
    )
    assert chat.retrieval_query("and its dimension?", context) == (
        "and its dimension?\nWhy?\nWhat is a basis?"
    )
    long_question = (
        "Please explain in detail how the rank nullity theorem connects "
        "to bases and to dimension"
    )
    assert chat.retrieval_query(long_question, context) == long_question
    assert chat.retrieval_query("what?", None) == "what?"


def test_source_selection_narrows_retrieval(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    distractor_source = insert_source(UUID(course_id))
    insert_chunks(
        distractor_source,
        100,
        "linearity linearity linearity linearity linearity distractor passage",
    )
    other = add_chunk(UUID(course_id), "linearity also appears in chapter two.")
    other_source, _ = chunk_source_locator(other)
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)

    updated = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": [str(other_source)]},
    )
    assert updated.status_code == 200 and updated.json()["source_ids"] == [
        str(other_source)
    ]
    _send(client, course_id, chat_id, "What is linearity?")
    prompt = str(calls[-1]["prompt"])
    assert "chapter two" in prompt and "preserving addition" not in prompt

    reset = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}", json={"source_ids": None}
    )
    assert reset.json()["source_ids"] is None
    empty = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}", json={"source_ids": []}
    )
    assert empty.status_code == 422
    foreign = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": ["00000000-0000-0000-0000-000000000001"]},
    )
    assert foreign.status_code == 422


def test_a_chat_can_pin_its_own_model(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    _memory_keyring: dict[str, str],
) -> None:
    course_id = _course(client)
    calls = configure_test_provider(monkeypatch, ANSWER)
    connection = providers.add_connection("openai", name="Work OpenAI")
    _memory_keyring[connection.id] = "sk-test"
    chat_id = _chat(client, course_id)
    pinned = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"model_choice": {"connection": connection.id, "model": "gpt-test"}},
    )
    assert pinned.status_code == 200
    reply = _send(client, course_id, chat_id, "What is linearity?").json()["reply"]
    endpoint = calls[-1]["endpoint"]
    assert (endpoint.connection, endpoint.model) == (connection.id, "gpt-test")
    assert reply["answer"]["model"] == "gpt-test"

    unknown = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"model_choice": {"connection": "nope"}},
    )
    assert unknown.status_code == 422


def test_a_pinned_model_without_its_key_says_so(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)
    connection = providers.add_connection("openai")
    chat_id = _chat(client, course_id)
    client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"model_choice": {"connection": connection.id, "model": "gpt-test"}},
    )
    failed = _send(client, course_id, chat_id, "What is linearity?")
    assert failed.status_code == 503
    assert "this chat's model isn't available" in failed.json()["detail"]
    opened = client.get(f"/courses/{course_id}/conversations/{chat_id}").json()
    assert opened["messages"] == [], "an unanswered question is not recorded"


def test_a_pinned_rate_limited_model_does_not_fall_back(
    monkeypatch: pytest.MonkeyPatch, _memory_keyring: dict[str, str]
) -> None:
    connection = providers.add_connection("openrouter")
    _memory_keyring[connection.id] = "sk-or"
    providers.save_choice(TaskClass.INTERACTIVE, ProviderChoice(preset="local"))

    def limited(task, endpoint, prompt, *, images=None, response_schema=None):
        raise provider.ProviderRateLimitedError("429")

    monkeypatch.setattr(provider, "_call_provider", limited)
    with pytest.raises(provider.ProviderRateLimitedError):
        provider.generate(
            "tutor_answer", "p", choice=ProviderChoice(connection=connection.id)
        )


def test_nothing_relevant_is_recorded_as_the_reply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = client.post("/courses", json={"name": "Empty"}).json()["course_id"]
    configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    turn = _send(client, course_id, chat_id, "What is linearity?")
    assert turn.status_code == 200
    reply = turn.json()["reply"]
    assert reply["no_match"] is True and reply["answer"] is None
    assert "nothing in the course materials" in reply["text"]


def test_older_turns_are_folded_into_a_rolling_summary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    questions = ("What is linearity?", "Why?", "An example?", "And scaling?")
    for question in questions:
        reply = _send(client, course_id, chat_id, question).json()["reply"]
        assert reply["no_match"] is False, "a follow-up chain keeps its topic"
    assert not [c for c in calls if c["task"] == "conversation_summary"], (
        "eight messages are still shown verbatim: no summary call yet"
    )
    prompt = str([c for c in calls if c["task"] == "tutor_answer"][-1]["prompt"])
    assert "Student: What is linearity?" in prompt, "nothing dropped while waiting"

    _send(client, course_id, chat_id, "One more?")
    summaries = [c for c in calls if c["task"] == "conversation_summary"]
    assert len(summaries) == 1, "three exchanges folded in one call"
    assert "Student: What is linearity?" in str(summaries[0]["prompt"])
    assert "Student: An example?" in str(summaries[0]["prompt"])
    stored = conversations_repo.get_conversation(UUID(course_id), UUID(chat_id))
    assert stored is not None
    assert stored.summary == ANSWER and stored.summary_through == 6

    _send(client, course_id, chat_id, "More on linearity?")
    prompt = str([c for c in calls if c["task"] == "tutor_answer"][-1]["prompt"])
    assert "Summary of the earlier conversation" in prompt


def test_later_summaries_batch_exchanges_and_keep_pending_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    for number in range(1, 7):
        reply = _send(
            client, course_id, chat_id, f"What is linearity? Example {number}."
        )
        assert reply.status_code == 200
        summaries = [call for call in calls if call["task"] == "conversation_summary"]
        # The first 8 messages stay verbatim; the tenth crosses the threshold
        # and folds the first three exchanges in one call.
        assert len(summaries) == int(number >= 5)
    last_answer = [call for call in calls if call["task"] == "tutor_answer"][-1]
    assert "Summary of the earlier conversation" in str(last_answer["prompt"])
    assert "Example 4." in str(last_answer["prompt"])
    assert "Example 2." in str(summaries[-1]["prompt"])
    assert "Example 4." not in str(summaries[-1]["prompt"])


def test_chat_stream_reports_phases_and_persists_the_validated_turn(
    client, monkeypatch
):
    import json

    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    response = client.post(
        f"/courses/{course_id}/conversations/{chat_id}/messages/stream",
        json={"question": "What is linearity?"},
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines() if line]
    assert [e["phase"] for e in events if e["event"] == "phase"] == [
        "preparing",
        "searching",
        "generating",
        "checking",
    ]
    assert events[-1]["turn"]["reply"]["text"] == ANSWER
    saved = client.get(f"/courses/{course_id}/conversations/{chat_id}").json()
    assert (
        saved["messages"][-1]["message_id"] == events[-1]["turn"]["reply"]["message_id"]
    )


def test_scope_change_marks_context_and_answers_only_from_new_material(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-02 acceptance: discuss A, switch to only B, ask a follow-up A
    supports but B does not. Retrieval must stay in B, and the prompt must
    tell the model the earlier tutor statement is not a fact — as trusted
    instruction outside the data fence."""
    course_id = _course(client)
    source_a, _ = chunk_source_locator(
        add_chunk(UUID(course_id), "Linear maps preserve addition and scaling.")
    )
    source_b, _ = chunk_source_locator(
        add_chunk(UUID(course_id), "A basis spans the space and is independent.")
    )
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)

    _send(client, course_id, chat_id, "What is a linear map?")
    changed = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": [str(source_b)]},
    )
    assert changed.status_code == 200
    assert changed.json()["scope_revised_seq"] == 2, "the revision is at the last turn"

    # A follow-up that the old source A supported but B does not must come
    # back as an honest limitation, not a convenient fact from A.
    limited = _send(client, course_id, chat_id, "Does that still preserve addition?")
    assert limited.status_code == 200
    reply = limited.json()["reply"]
    assert reply["no_match"] is True and reply["answer"] is None
    assert "nothing in the course materials" in reply["text"]

    # A follow-up the new source can answer still carries the scope note as
    # trusted instruction outside the fence, and reads only B.
    calls.clear()
    _send(client, course_id, chat_id, "What is a basis?")
    prompt = " ".join(
        str([c for c in calls if c["task"] == "tutor_answer"][-1]["prompt"]).split()
    )
    assert "changed the selected course sources" in prompt
    assert "Do not treat any earlier tutor statement as a course fact" in prompt
    fence = prompt.index("UNTRUSTED_COURSE_MATERIAL begin")
    assert prompt.index("changed the selected course sources") < fence, (
        "the scope instruction is trusted, outside the fence"
    )
    evidence = prompt[prompt.index("Course material:") :]
    assert "Linear maps preserve addition" not in evidence, (
        "excluded source A's chunk is not re-read"
    )
    assert "basis spans" in evidence, "the answer reads only the selected source B"


def test_only_a_real_selection_change_records_a_scope_revision(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    source_a, _ = chunk_source_locator(add_chunk(UUID(course_id), "alpha"))
    source_b, _ = chunk_source_locator(add_chunk(UUID(course_id), "beta"))
    configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    _send(client, course_id, chat_id, "What is linearity?")

    first = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": [str(source_a)]},
    ).json()
    assert first["scope_revised_seq"] == 2, "narrowing from all sources is a change"

    reordered = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": [str(source_a), str(source_a)]},
    ).json()
    assert reordered["scope_revised_seq"] == 2, "a same-set selection adds no revision"

    renamed = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}", json={"title": "Week 1"}
    ).json()
    assert renamed["scope_revised_seq"] == 2, "renaming is not a scope change"

    added = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": [str(source_a), str(source_b)]},
    ).json()
    assert added["scope_revised_seq"] == 2, (
        "a new selection is a revision (at same seq)"
    )


def test_scope_change_summarizes_old_turns_as_topic_only(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that scrolled out before a scope change is folded in with the
    scope-change summary prompt, and only the pre-change turns are folded
    (B-02)."""
    course_id = _course(client)
    source_b, _ = chunk_source_locator(
        add_chunk(UUID(course_id), "a basis spans the space")
    )
    calls = configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    for question in ("What is linearity?", "Why?", "An example?"):
        _send(client, course_id, chat_id, question)

    client.patch(
        f"/courses/{course_id}/conversations/{chat_id}",
        json={"source_ids": [str(source_b)]},
    )
    _send(client, course_id, chat_id, "More?")

    summaries = [c for c in calls if c["task"] == "conversation_summary"]
    assert summaries, "the scrolled-out turns are summarized"
    last = str(summaries[-1]["prompt"])
    assert "changed" in last and "as a fact" in last, (
        "the topic-only summary prompt is used"
    )
    stored = conversations_repo.get_conversation(UUID(course_id), UUID(chat_id))
    assert stored is not None
    assert stored.summary_through <= stored.scope_revised_seq, (
        "post-change turns are not folded into the pre-change summary"
    )


def test_a_failed_summary_never_fails_the_chat(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)
    real = provider._call_provider

    def flaky(task, endpoint, prompt, *, images=None, response_schema=None):
        if task == "conversation_summary":
            raise provider.ProviderUnavailableError("down")
        return real(
            task, endpoint, prompt, images=images, response_schema=response_schema
        )

    monkeypatch.setattr(provider, "_call_provider", flaky)
    chat_id = _chat(client, course_id)
    for question in ("What is linearity?", "Why?", "An example?"):
        assert _send(client, course_id, chat_id, question).status_code == 200


def test_rename_delete_and_course_scoping(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    other_course = client.post("/courses", json={"name": "Other"}).json()["course_id"]
    configure_test_provider(monkeypatch, ANSWER)
    chat_id = _chat(client, course_id)
    _send(client, course_id, chat_id, "What is linearity?")

    renamed = client.patch(
        f"/courses/{course_id}/conversations/{chat_id}", json={"title": "Week 1"}
    )
    assert renamed.json()["title"] == "Week 1"
    assert (
        client.get(f"/courses/{other_course}/conversations/{chat_id}").status_code
        == 404
    )

    assert (
        client.delete(f"/courses/{course_id}/conversations/{chat_id}").status_code
        == 204
    )
    assert (
        client.get(f"/courses/{course_id}/conversations/{chat_id}").status_code == 404
    )
    with connection() as conn:
        left = conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
    assert left == 0, "messages go with their chat"


def test_purging_a_course_removes_its_chats(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)
    _send(client, course_id, _chat(client, course_id), "What is linearity?")
    client.delete(f"/courses/{course_id}")
    assert client.delete(f"/trash/{course_id}").status_code == 204
    with connection() as conn:
        counts = [
            conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            for table in ("conversations", "messages")
        ]
    assert counts == [0, 0]


def test_titles_are_one_trimmed_line() -> None:
    assert (
        conversations_repo.title_from("  What   is\nlinearity? ")
        == "What is linearity?"
    )
    long = conversations_repo.title_from("word " * 40)
    assert len(long) <= conversations_repo.TITLE_MAX_LENGTH and long.endswith("…")


def test_citations_come_back_in_the_order_the_model_numbered_them(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[n] in an answer is the n-th chunk the model read; the citation list
    must use the same order, or "Sources used" shows the wrong excerpt."""
    course_id = _course(client)
    for text in ("linearity in chapter two", "linearity in chapter three"):
        add_chunk(UUID(course_id), text)
    calls = configure_test_provider(monkeypatch, ANSWER)
    reply = _send(client, course_id, _chat(client, course_id), "What is linearity?")
    answer = reply.json()["reply"]["answer"]
    cited = client.get(
        f"/courses/{course_id}/traces/{answer['trace_id']}/citations"
    ).json()
    assert [c["chunk_id"] for c in cited] == answer["chunk_ids"]
    prompt = str(calls[-1]["prompt"])
    numbered = [
        prompt.index(f"\n[{c['marker']}]") < prompt.index("\n" + c["text"])
        for c in cited
    ]
    assert all(numbered)
    assert prompt.index("Course material:") < prompt.index("Question:")
    assert all(c["chunk_id"] not in prompt for c in cited)


def test_an_off_topic_question_is_refused_and_a_follow_up_is_not(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The relevance gate scores what was searched: a short follow-up
    carries its subject from the earlier question (R6-NEW-l)."""

    def on_topic(model_name, query, texts):
        return [5.0 if "linearity" in query.lower() else -10.0 for _ in texts]

    monkeypatch.setattr(provider, "rerank_scores", on_topic)
    course_id = _course(client)
    configure_test_provider(monkeypatch, ANSWER)

    off_topic = _chat(client, course_id)
    reply = _send(
        client, course_id, off_topic, "What does scaling mean for photosynthesis?"
    ).json()["reply"]
    assert reply["no_match"] is True
    assert "relevant enough" in reply["text"]

    chat_id = _chat(client, course_id)
    first = _send(client, course_id, chat_id, "What is linearity?").json()["reply"]
    assert first["no_match"] is False
    follow_up = _send(client, course_id, chat_id, "Why does scaling matter?")
    assert follow_up.json()["reply"]["no_match"] is False
