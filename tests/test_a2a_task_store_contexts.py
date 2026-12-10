"""Context (conversation) views of the A2A task store.

AG-UI session management lists contexts and pages one context's
completed turns. Both stores must agree, so every behavior is checked
against the in-memory and the SQLite implementation.
"""

from __future__ import annotations

import sqlite3

import pytest

from uagent.a2a.task_store import (
    InMemoryTaskStore,
    SQLiteTaskStore,
    TaskRecord,
    TaskStatus,
)

SUCCEEDED = TaskStatus.SUCCEEDED.value
FAILED = TaskStatus.FAILED.value
IN_PROGRESS = TaskStatus.IN_PROGRESS.value
CANCEL_REQUESTED = TaskStatus.CANCEL_REQUESTED.value


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryTaskStore()
    return SQLiteTaskStore(str(tmp_path / "tasks.sqlite3"))


def _task(
    task_id: str,
    context_id: str | None,
    *,
    created: str,
    updated: str | None = None,
    status: str = SUCCEEDED,
    text: str = "",
    reply: str = "",
) -> TaskRecord:
    input_message: dict = {"role": "ROLE_USER", "parts": [{"text": text or task_id}]}
    if context_id is not None:
        input_message["contextId"] = context_id
    return TaskRecord(
        id=task_id,
        created_at=created,
        updated_at=updated or created,
        status=status,
        input_message=input_message,
        output_message=(
            {"role": "ROLE_AGENT", "parts": [{"text": reply or f"re:{task_id}"}]}
            if status == SUCCEEDED
            else None
        ),
    )


def _ts(second: int, micro: int | None = None) -> str:
    if micro is None:
        return f"2026-01-01T00:00:{second:02d}Z"
    return f"2026-01-01T00:00:{second:02d}.{micro:06d}Z"


def _all_contexts(store, page_size: int) -> list[str]:
    seen: list[str] = []
    token = ""
    while True:
        page, token = store.list_contexts(page_size=page_size, page_token=token)
        seen.extend(summary.context_id for summary in page)
        if not token:
            return seen


# --- list_contexts ---------------------------------------------------


def test_list_contexts_summarizes_each_context(store) -> None:
    store.create(_task("a1", "A", created=_ts(1), status=FAILED, text="first"))
    store.create(_task("a2", "A", created=_ts(2)))
    store.create(_task("a3", "A", created=_ts(3), updated=_ts(9), status=IN_PROGRESS))
    store.create(_task("b1", "B", created=_ts(4)))
    store.create(_task("b2", "B", created=_ts(5)))

    page, token = store.list_contexts(page_size=10)

    assert token == ""
    by_id = {summary.context_id: summary for summary in page}
    a = by_id["A"]
    # Every status counts for the time span and the preview; only
    # SUCCEEDED counts as a turn; a running task marks it active.
    assert (a.created_at, a.updated_at) == (_ts(1), _ts(9))
    assert a.turns == 1
    assert a.active is True
    assert a.first_task_id == "a1"
    assert a.first_input_message["parts"][0]["text"] == "first"
    b = by_id["B"]
    assert (b.created_at, b.updated_at, b.turns, b.active) == (_ts(4), _ts(5), 2, False)
    # Newest activity first.
    assert [summary.context_id for summary in page] == ["A", "B"]


def test_list_contexts_lists_zero_turn_and_cancelling_contexts(store) -> None:
    store.create(_task("f", "F", created=_ts(1), status=FAILED))
    store.create(_task("c", "C", created=_ts(2), status=CANCEL_REQUESTED))

    page, _ = store.list_contexts(page_size=10)

    by_id = {summary.context_id: summary for summary in page}
    assert by_id["F"].turns == 0 and by_id["F"].active is False
    assert by_id["C"].turns == 0 and by_id["C"].active is True


def test_list_contexts_skips_tasks_without_context(store) -> None:
    store.create(_task("none", None, created=_ts(1)))
    store.create(_task("x", "X", created=_ts(2)))

    page, _ = store.list_contexts(page_size=10)

    assert [summary.context_id for summary in page] == ["X"]


def test_list_contexts_orders_legacy_second_precision_timestamps(store) -> None:
    # "…:05Z" sorts after "…:05.500000Z" as a string but is earlier in
    # time; the order must follow time.
    store.create(_task("old", "OLD", created=_ts(5)))
    store.create(_task("new", "NEW", created=_ts(5, 500000)))

    page, _ = store.list_contexts(page_size=10)

    assert [summary.context_id for summary in page] == ["NEW", "OLD"]


def test_list_contexts_pages_without_gaps_or_duplicates(store) -> None:
    for i in range(7):
        store.create(_task(f"t{i}", f"C{i}", created=_ts(i + 1)))

    assert _all_contexts(store, page_size=3) == [f"C{i}" for i in range(6, -1, -1)]


def test_list_contexts_breaks_activity_ties_by_context_id(store) -> None:
    for name in ("m", "z", "a"):
        store.create(_task(f"t-{name}", name, created=_ts(1)))

    assert _all_contexts(store, page_size=1) == ["z", "m", "a"]


def test_list_contexts_context_that_moves_ahead_is_not_repeated(store) -> None:
    for i in range(4):
        store.create(_task(f"t{i}", f"C{i}", created=_ts(i + 1)))
    first, token = store.list_contexts(page_size=2)
    assert [s.context_id for s in first] == ["C3", "C2"]

    # C3 (already returned) gets a new turn while the client pages.
    store.create(_task("t3b", "C3", created=_ts(30)))
    rest = []
    while token:
        page, token = store.list_contexts(page_size=2, page_token=token)
        rest.extend(s.context_id for s in page)

    assert rest == ["C1", "C0"]


@pytest.mark.parametrize("bad", ["garbage", "", "e30"])
def test_list_contexts_rejects_foreign_tokens(store, bad) -> None:
    store.create(_task("t1", "C1", created=_ts(1)))
    store.create(_task("t2", "C1", created=_ts(2)))
    store.create(_task("t3", "C2", created=_ts(3)))
    _, turn_token = store.context_turns_page("C1", page_size=1)
    _, _, task_token = store.list_page(limit=1)
    assert turn_token and task_token

    for token in (turn_token, task_token, bad):
        if not token:
            continue
        with pytest.raises(ValueError):
            store.list_contexts(page_size=1, page_token=token)


# --- context_turns_page ----------------------------------------------


def test_context_turns_page_unknown_context_is_none(store) -> None:
    store.create(_task("t1", "C1", created=_ts(1)))

    assert store.context_turns_page("nope") is None
    assert store.context_turns_page("") is None


def test_context_turns_page_context_without_success_is_empty(store) -> None:
    store.create(_task("f", "F", created=_ts(1), status=FAILED))
    store.create(_task("r", "F", created=_ts(2), status=IN_PROGRESS))

    assert store.context_turns_page("F") == ([], "")


def test_context_turns_page_returns_succeeded_turns_oldest_first(store) -> None:
    store.create(_task("t3", "C", created=_ts(3)))
    store.create(_task("t1", "C", created=_ts(1)))
    store.create(_task("bad", "C", created=_ts(2), status=FAILED))
    store.create(_task("other", "D", created=_ts(2)))

    turns, token = store.context_turns_page("C", page_size=10)

    assert [rec.id for rec in turns] == ["t1", "t3"]
    assert token == ""
    assert turns[0].output_message["parts"][0]["text"] == "re:t1"


def test_context_turns_page_tied_timestamps_follow_task_id(store) -> None:
    # The same order conversation continuation replays them in.
    store.create(_task("bbb", "C", created=_ts(1)))
    store.create(_task("aaa", "C", created=_ts(1)))

    turns, _ = store.context_turns_page("C", page_size=10)

    assert [rec.id for rec in turns] == ["aaa", "bbb"]
    assert [rec.id for rec in store.recent_context_tasks("C", limit=10)] == [
        "aaa",
        "bbb",
    ]


def test_context_turns_page_pages_in_order(store) -> None:
    for i in range(5):
        store.create(_task(f"t{i}", "C", created=_ts(i + 1)))
    seen: list[str] = []
    token = ""
    while True:
        turns, token = store.context_turns_page("C", page_size=2, page_token=token)
        seen.extend(rec.id for rec in turns)
        if not token:
            break

    assert seen == [f"t{i}" for i in range(5)]


def test_context_turns_page_rejects_foreign_tokens(store) -> None:
    for i in range(3):
        store.create(_task(f"t{i}", f"C{i}", created=_ts(i + 1)))
    _, context_token = store.list_contexts(page_size=1)
    assert context_token

    for token in (context_token, "garbage"):
        with pytest.raises(ValueError):
            store.context_turns_page("C0", page_size=1, page_token=token)
        # A bad token is rejected even for an unknown thread.
        with pytest.raises(ValueError):
            store.context_turns_page("nope", page_size=1, page_token=token)


# --- SQLite index ----------------------------------------------------


def _index_names(path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }


def test_sqlite_context_index_is_created_on_a_fresh_database(tmp_path) -> None:
    path = str(tmp_path / "fresh.sqlite3")
    SQLiteTaskStore(path)

    assert "idx_tasks_context_created" in _index_names(path)


def test_sqlite_context_index_is_added_to_an_existing_database(tmp_path) -> None:
    path = str(tmp_path / "old.sqlite3")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, status TEXT NOT NULL, input_message TEXT, "
            "output_message TEXT, error TEXT)"
        )
        conn.execute(
            "INSERT INTO tasks VALUES ('old', ?, ?, 'SUCCEEDED', "
            '\'{"contextId": "C", "parts": [{"text": "hi"}]}\', NULL, NULL)',
            (_ts(1), _ts(1)),
        )
    assert "idx_tasks_context_created" not in _index_names(path)

    store = SQLiteTaskStore(path)

    assert "idx_tasks_context_created" in _index_names(path)
    turns, _ = store.context_turns_page("C")
    assert [rec.id for rec in turns] == ["old"]


def test_sqlite_per_context_queries_use_the_context_index(tmp_path) -> None:
    path = str(tmp_path / "plan.sqlite3")
    SQLiteTaskStore(path)
    with sqlite3.connect(path) as conn:
        plan = " ".join(
            str(row[3])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM tasks "
                "WHERE json_extract(input_message, '$.contextId') = ?",
                ("C",),
            )
        )

    assert "idx_tasks_context_created" in plan


# --- context_succeeded_snapshot --------------------------------------


def test_snapshot_unknown_context_is_none(store) -> None:
    store.create(_task("t", "C", created=_ts(1)))

    assert store.context_succeeded_snapshot("nope") is None
    assert store.context_succeeded_snapshot("") is None


def test_snapshot_context_without_success_is_empty(store) -> None:
    store.create(_task("f", "C", created=_ts(1), status=FAILED))

    assert store.context_succeeded_snapshot("C") == []


def test_snapshot_returns_succeeded_turns_in_replay_order(store) -> None:
    store.create(_task("late", "C", created=_ts(5, 500000)))
    store.create(_task("bbb", "C", created=_ts(5)))  # legacy precision, tied
    store.create(_task("aaa", "C", created=_ts(5)))
    store.create(_task("bad", "C", created=_ts(4), status=FAILED))
    store.create(_task("run", "C", created=_ts(6), status=IN_PROGRESS))
    store.create(_task("other", "D", created=_ts(1)))

    snapshot = store.context_succeeded_snapshot("C")

    assert [rec.id for rec in snapshot] == ["aaa", "bbb", "late"]
    # The same order conversation continuation replays.
    assert [rec.id for rec in snapshot] == [
        rec.id
        for rec in store.recent_context_tasks(
            "C", internal_statuses=(SUCCEEDED,), limit=10
        )
    ]
    assert snapshot[0].output_message["parts"][0]["text"] == "re:aaa"


# --- create_many -------------------------------------------------------


def test_create_many_writes_every_record(store) -> None:
    store.create_many(
        [_task("n1", "N", created=_ts(1)), _task("n2", "N", created=_ts(2))]
    )

    turns, _ = store.context_turns_page("N")
    assert [rec.id for rec in turns] == ["n1", "n2"]
    assert store.get("n2").input_message["contextId"] == "N"


def test_create_many_with_an_existing_id_writes_nothing(store) -> None:
    store.create(_task("taken", "OLD", created=_ts(1)))

    with pytest.raises(ValueError):
        store.create_many(
            [
                _task("fresh", "N", created=_ts(2)),
                _task("taken", "N", created=_ts(3)),
            ]
        )

    assert store.get("fresh") is None
    assert store.get("taken").input_message["contextId"] == "OLD"
    assert store.context_turns_page("N") is None


def test_create_many_with_a_repeated_id_writes_nothing(store) -> None:
    with pytest.raises(ValueError):
        store.create_many(
            [_task("dup", "N", created=_ts(1)), _task("dup", "N", created=_ts(2))]
        )

    assert store.get("dup") is None


def test_create_many_empty_is_a_no_op(store) -> None:
    store.create_many([])

    assert store.count() == 0
