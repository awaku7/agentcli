from __future__ import annotations

import asyncio

from uagent.a2a.task_store import (
    InMemoryTaskStore,
    SQLiteTaskStore,
    TaskRecord,
    TaskStatus,
)


def test_task_store_allows_only_documented_transitions() -> None:
    store = InMemoryTaskStore()
    store.create(TaskRecord(id="t1"))

    assert store.transition("t1", "IN_PROGRESS", "CANCEL_REQUESTED") is not None
    assert store.transition("t1", "CANCEL_REQUESTED", "CANCELLED") is not None
    assert store.transition("t1", "CANCELLED", "SUCCEEDED") is None
    assert store.get("t1").status == TaskStatus.CANCELLED.value


def test_memory_task_store_recovers_incomplete_tasks() -> None:
    store = InMemoryTaskStore()
    store.create(TaskRecord(id="interrupted"))
    store.create(TaskRecord(id="cancel-pending"))
    store.transition("cancel-pending", "IN_PROGRESS", "CANCEL_REQUESTED")
    store.create(TaskRecord(id="finished"))
    store.transition("finished", "IN_PROGRESS", "SUCCEEDED")

    recovered = store.recover_incomplete()

    assert [item.id for item in recovered] == ["interrupted", "cancel-pending"]
    for task_id in ("interrupted", "cancel-pending"):
        record = store.get(task_id)
        assert record.status == TaskStatus.FAILED.value
        assert record.error == {"code": "TASK_INTERRUPTED_BY_RESTART"}
    assert store.get("finished").status == TaskStatus.SUCCEEDED.value
    assert store.recover_incomplete() == []


def test_late_worker_completion_cannot_overwrite_cancel() -> None:
    store = InMemoryTaskStore()
    store.create(TaskRecord(id="t2"))
    store.transition("t2", "IN_PROGRESS", "CANCEL_REQUESTED")
    store.transition("t2", "CANCEL_REQUESTED", "CANCELLED")

    assert (
        store.transition("t2", "IN_PROGRESS", "FAILED", error={"code": "late"}) is None
    )
    assert store.get("t2").status == "CANCELLED"


def test_list_page_filters_orders_and_counts_before_paging(tmp_path) -> None:
    from datetime import datetime, timezone

    stores = [
        InMemoryTaskStore(),
        SQLiteTaskStore(str(tmp_path / "tasks.db")),
    ]
    for store in stores:
        store.create(
            TaskRecord(
                id="old",
                created_at="2026-01-01T00:00:00Z",
                updated_at="2020-01-01T00:00:00Z",
                status="SUCCEEDED",
                input_message={"contextId": "ctx-a"},
                output_message={"content": "old output"},
            )
        )
        store.create(
            TaskRecord(
                id="failed",
                created_at="2026-01-02T00:00:00Z",
                updated_at="2026-06-01T00:00:00Z",
                status="FAILED",
                input_message={"contextId": "ctx-b"},
            )
        )
        store.create(
            TaskRecord(
                id="boundary",
                created_at="2026-01-03T00:00:00Z",
                updated_at="2026-01-01T00:00:00Z",
                status="SUCCEEDED",
                input_message={"contextId": "ctx-b"},
            )
        )
        store.create(
            TaskRecord(
                id="working",
                created_at="2026-01-04T00:00:00Z",
                updated_at="2026-03-01T00:00:00Z",
                status="CANCEL_REQUESTED",
                input_message={"contextId": "ctx-a"},
            )
        )

        # No filters: newest status timestamp first, total is the
        # whole collection, and the page holds only its own records.
        page, total, _next = store.list_page(limit=2, offset=0)
        assert [rec.id for rec in page] == ["failed", "working"]
        assert total == 4
        page, total, _next = store.list_page(limit=2, offset=2)
        assert [rec.id for rec in page] == ["boundary", "old"]
        assert total == 4

        # Status and context filters apply before paging and counting.
        page, total, _next = store.list_page(
            limit=1, offset=0, internal_statuses=("SUCCEEDED",)
        )
        assert [rec.id for rec in page] == ["boundary"]
        assert total == 2
        page, total, _next = store.list_page(limit=10, offset=0, context_id="ctx-a")
        assert [rec.id for rec in page] == ["working", "old"]
        assert total == 2

        # The status_after boundary is inclusive.
        page, total, _next = store.list_page(
            limit=10,
            offset=0,
            status_after=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        assert [rec.id for rec in page] == ["failed", "working", "boundary"]
        assert total == 3

        # A status no stored task can be in matches nothing.
        page, total, _next = store.list_page(limit=10, offset=0, internal_statuses=())
        assert page == []
        assert total == 0


def test_list_page_cursor_survives_updates_between_pages(tmp_path) -> None:
    stores = [
        InMemoryTaskStore(),
        SQLiteTaskStore(str(tmp_path / "tasks.db")),
    ]
    for store in stores:
        for task_id, stamp in [
            ("a", "2026-03-01T00:00:00Z"),
            ("b", "2026-02-01T00:00:00Z"),
            ("c", "2026-01-01T00:00:00Z"),
        ]:
            store.create(
                TaskRecord(
                    id=task_id,
                    created_at=stamp,
                    updated_at=stamp,
                    status="SUCCEEDED",
                )
            )

        page, total, cursor = store.list_page(limit=1, offset=0)
        assert [rec.id for rec in page] == ["a"]
        assert total == 3
        assert cursor != ""

        # Updating c makes it the newest task. Following the cursor
        # must not return a again (a numeric offset does), and the
        # remaining page still holds b; c moved ahead of the cursor
        # and is picked up by the next fresh listing instead.
        store.update("c", output_message={"content": "changed"})
        page, total, cursor = store.list_page(limit=1, cursor=cursor)
        assert [rec.id for rec in page] == ["b"]
        assert total == 3
        assert cursor == ""

        page, total, cursor = store.list_page(limit=1, offset=0)
        assert [rec.id for rec in page] == ["c"]
        assert total == 3


def test_list_page_cursor_breaks_timestamp_ties_by_creation_order(
    tmp_path,
) -> None:
    stores = [
        InMemoryTaskStore(),
        SQLiteTaskStore(str(tmp_path / "tasks.db")),
    ]
    for store in stores:
        for task_id in ["t-1", "t-2", "t-3"]:
            store.create(
                TaskRecord(
                    id=task_id,
                    created_at="2026-01-01T00:00:00Z",
                    updated_at="2026-01-01T00:00:00Z",
                    status="SUCCEEDED",
                )
            )
        seen: list[str] = []
        cursor = ""
        while True:
            page, total, cursor = store.list_page(limit=1, cursor=cursor)
            seen.extend(rec.id for rec in page)
            assert total == 3
            if not cursor:
                break
        assert seen == ["t-1", "t-2", "t-3"]


def test_list_page_cursor_survives_inserts_between_pages(tmp_path) -> None:
    stores = [
        InMemoryTaskStore(),
        SQLiteTaskStore(str(tmp_path / "tasks.db")),
    ]
    for store in stores:
        stamp = "2026-01-01T00:00:00Z"
        for task_id in ["b", "c"]:
            store.create(
                TaskRecord(
                    id=task_id,
                    created_at=stamp,
                    updated_at=stamp,
                    status="SUCCEEDED",
                )
            )

        page, total, cursor = store.list_page(limit=1, offset=0)
        assert [rec.id for rec in page] == ["b"]
        assert total == 2
        assert cursor != ""

        # A task created between page requests with the same
        # timestamps and an id sorting ahead of the ones already
        # stored must not shift their positions: following the
        # cursor returns c, not b a second time. The new task
        # sorts ahead of the cursor and is picked up by the next
        # fresh listing instead.
        store.create(
            TaskRecord(
                id="a",
                created_at=stamp,
                updated_at=stamp,
                status="SUCCEEDED",
            )
        )
        page, total, cursor = store.list_page(limit=1, cursor=cursor)
        assert [rec.id for rec in page] == ["c"]
        assert total == 3
        assert cursor == ""

        page, total, cursor = store.list_page(limit=10, offset=0)
        assert [rec.id for rec in page] == ["a", "b", "c"]
        assert total == 3


def test_task_timestamps_keep_subsecond_precision() -> None:
    # Two tasks created within the same second must still order by
    # creation time: their ids are random, so a second-precision
    # timestamp would leave their order to the id tie-break.
    records = [TaskRecord(id=f"t{i}") for i in range(20)]
    stamps = [rec.created_at for rec in records]
    assert all("." in stamp for stamp in stamps)
    assert len(set(stamps)) == len(stamps)
    assert stamps == sorted(stamps)


def test_runtime_handle_is_stored_without_being_api_data() -> None:
    from uagent.a2a.task_store import TaskRuntime
    from uagent.runtime.lifecycle import AgentStatus

    store = InMemoryTaskStore()
    store.create(TaskRecord(id="t3"))
    runtime = TaskRuntime(cancel_event=asyncio.Event(), locale="ja")
    assert runtime.lifecycle.status is AgentStatus.CREATED
    assert store.register_runtime("t3", runtime)
    assert store.runtime("t3") is runtime
    assert not hasattr(store.get("t3"), "asyncio_task")


def test_recent_context_tasks_returns_latest_window_in_creation_order(
    tmp_path,
) -> None:
    stores = [
        InMemoryTaskStore(),
        SQLiteTaskStore(str(tmp_path / "tasks.db")),
    ]
    for store in stores:
        for i in range(15):
            stamp = f"2026-01-01T00:00:{i:02d}.000000Z"
            store.create(
                TaskRecord(
                    id=f"a-{i:02d}",
                    created_at=stamp,
                    updated_at=stamp,
                    status=TaskStatus.SUCCEEDED.value,
                    input_message={"contextId": "ctx-a"},
                )
            )
        # A newer failed turn and another context's task are excluded.
        store.create(
            TaskRecord(
                id="a-failed",
                created_at="2026-01-01T00:00:20.000000Z",
                updated_at="2026-01-01T00:00:20.000000Z",
                status=TaskStatus.FAILED.value,
                input_message={"contextId": "ctx-a"},
            )
        )
        store.create(
            TaskRecord(
                id="b-1",
                created_at="2026-01-01T00:00:30.000000Z",
                updated_at="2026-01-01T00:00:30.000000Z",
                status=TaskStatus.SUCCEEDED.value,
                input_message={"contextId": "ctx-b"},
            )
        )

        latest = store.recent_context_tasks(
            "ctx-a",
            internal_statuses=(TaskStatus.SUCCEEDED.value,),
            limit=10,
        )
        assert [rec.id for rec in latest] == [f"a-{i:02d}" for i in range(5, 15)]

        latest = store.recent_context_tasks(
            "ctx-a",
            internal_statuses=(TaskStatus.SUCCEEDED.value,),
            limit=3,
        )
        assert [rec.id for rec in latest] == ["a-12", "a-13", "a-14"]
        assert store.recent_context_tasks("ctx-missing") == []
        assert store.recent_context_tasks("") == []
