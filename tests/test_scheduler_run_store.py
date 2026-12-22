from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from uagent.scheduler import SchedulerRunStore


def test_run_store_persists_lifecycle(tmp_path):
    path = tmp_path / "runs.json"
    store = SchedulerRunStore(path)

    run = store.create("schedule-1", idempotency_key="schedule-1:2025-01-01T00:00:00Z")
    assert run.status == "queued"
    assert store.start(run.run_id).status == "running"
    finished = store.finish(run.run_id, result={"ok": True})

    assert finished.status == "success"
    assert finished.attempt == 1
    assert finished.finished_at
    assert SchedulerRunStore(path).get(run.run_id).result == {"ok": True}


def test_idempotency_key_returns_existing_run(tmp_path):
    store = SchedulerRunStore(tmp_path / "runs.json")
    first = store.create("schedule-1", idempotency_key="same")
    second = store.create("schedule-1", idempotency_key="same")

    assert second.run_id == first.run_id
    assert len(store.list()) == 1


def test_run_store_lists_newest_first_and_rejects_invalid_status(tmp_path):
    store = SchedulerRunStore(tmp_path / "runs.json")
    first = store.create("schedule-1")
    second = store.create("schedule-1")
    assert [run.run_id for run in store.list()] == [second.run_id, first.run_id]

    with pytest.raises(ValueError):
        store.finish(first.run_id, status="unknown")


def test_corrupt_store_is_quarantined_and_recovered_as_empty(tmp_path):
    path = tmp_path / "runs.json"
    path.write_text("not json", encoding="utf-8")
    assert SchedulerRunStore(path).list() == []
    (quarantined,) = tmp_path.glob("runs.json.corrupt.*")
    assert quarantined.read_text(encoding="utf-8") == "not json"


def _legacy_run(run_id: str, status: str, **fields) -> dict:
    return {
        "run_id": run_id,
        "schedule_id": "schedule-1",
        "status": status,
        "idempotency_key": f"key-{run_id}",
        "created_at": "2026-12-01T00:00:00Z",
        **fields,
    }


def _write_legacy(tmp_path: Path, *runs: dict) -> Path:
    path = tmp_path / "scheduler_runs.json"
    path.write_text(json.dumps({"version": 1, "runs": list(runs)}), encoding="utf-8")
    return path


def test_json_history_is_copied_once_and_left_in_place(tmp_path):
    done = _legacy_run("done", "success", result={"ok": 1}, metadata={"message": "m"})
    legacy = _write_legacy(tmp_path, done, _legacy_run("open", "queued"), {"bad": 1})
    before = legacy.read_bytes()

    store = SchedulerRunStore(tmp_path / "scheduler_runs.sqlite3")
    assert [run.run_id for run in store.list()] == ["open", "done"]
    assert store.get("done").result == {"ok": 1}
    assert store.get("done").metadata == {"message": "m"}
    # A timer that already fired must not fire again after the upgrade.
    assert store.create("schedule-1", idempotency_key="key-done").run_id == "done"
    assert store.claim("open").status == "running"

    # An older UAG may still be running on the JSON file.
    assert legacy.read_bytes() == before
    again = SchedulerRunStore(store.path)
    assert again.get("open").status == "running"


def test_changes_an_older_version_makes_are_picked_up(tmp_path):
    _write_legacy(tmp_path, _legacy_run("open", "queued"))
    store = SchedulerRunStore(tmp_path / "scheduler_runs.sqlite3")
    assert store.get("open").status == "queued"

    _write_legacy(tmp_path, _legacy_run("open", "running"))
    assert store.claim("open") is None

    _write_legacy(
        tmp_path, _legacy_run("open", "success"), _legacy_run("later", "queued")
    )
    assert store.get("open").status == "success"
    assert store.get("later").status == "queued"


def test_damaged_json_history_does_not_block_new_runs(tmp_path):
    legacy = tmp_path / "scheduler_runs.json"
    legacy.write_text("not json", encoding="utf-8")
    store = SchedulerRunStore(tmp_path / "scheduler_runs.sqlite3")
    run = store.create("schedule-1")
    assert [item.run_id for item in store.list()] == [run.run_id]
    assert legacy.read_text(encoding="utf-8") == "not json"


def test_unused_json_history_is_removed_after_the_retention_window(tmp_path):
    legacy = _write_legacy(tmp_path, _legacy_run("open", "queued"))
    store = SchedulerRunStore(tmp_path / "scheduler_runs.sqlite3")
    store.prune_terminal_runs(30)
    assert legacy.exists()
    # Added by an older version after the first copy.
    _write_legacy(tmp_path, _legacy_run("open", "queued"), _legacy_run("new", "queued"))
    os.utime(legacy, (1, 1))
    store.prune_terminal_runs(30)
    assert not legacy.exists()
    assert {run.run_id for run in store.list()} == {"open", "new"}


def test_damaged_json_history_is_never_removed(tmp_path):
    legacy = tmp_path / "scheduler_runs.json"
    legacy.write_text("not json", encoding="utf-8")
    os.utime(legacy, (1, 1))
    SchedulerRunStore(tmp_path / "scheduler_runs.sqlite3").prune_terminal_runs(30)
    assert legacy.exists()


@pytest.mark.parametrize("name", ["scheduler_runs.json", "custom.json"])
def test_json_history_given_as_the_path_is_converted(tmp_path, name):
    source = _write_legacy(tmp_path, _legacy_run("done", "success"))
    path = source.rename(tmp_path / name)
    store = SchedulerRunStore(path)
    assert [run.run_id for run in store.list()] == ["done"]
    assert store.create("schedule-1", idempotency_key="key-done").run_id == "done"
    assert (tmp_path / f"{name}.legacy").exists()
    assert not list(tmp_path.glob("*.corrupt.*"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_history_is_private_to_the_user(tmp_path):
    store = SchedulerRunStore(tmp_path / "runs.sqlite3")
    store.create("schedule-1")
    assert store.path.stat().st_mode & 0o077 == 0


def test_starting_and_finishing_a_run_touches_only_that_run(tmp_path):
    store = SchedulerRunStore(tmp_path / "runs.sqlite3")
    for index in range(50):
        store.create("schedule-1", idempotency_key=str(index))
    run = store.create("schedule-1")

    with store._writing() as db:
        store._save(db, store._find(db, run.run_id))
        assert db.total_changes == 1


def test_only_one_process_claims_a_run(tmp_path):
    import uagent

    store = SchedulerRunStore(tmp_path / "runs.sqlite3")
    run = store.create("schedule-1")
    script = (
        "from uagent.scheduler import SchedulerRunStore;"
        f"print(SchedulerRunStore({str(store.path)!r}).claim({run.run_id!r}) is not None)"
    )
    env = dict(
        os.environ, PYTHONPATH=str(Path(uagent.__file__).resolve().parent.parent)
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script], env=env, stdout=subprocess.PIPE, text=True
        )
        for _ in range(3)
    ]
    answers = sorted(proc.communicate(timeout=60)[0].split()[-1] for proc in procs)
    assert answers == ["False", "False", "True"]
    assert store.get(run.run_id).attempt == 1
