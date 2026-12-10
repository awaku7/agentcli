from __future__ import annotations

from pathlib import Path

import pytest

from uagent.a2a.server import _build_task_store
from uagent.a2a.task_store import InMemoryTaskStore, SQLiteTaskStore


def test_task_store_config_defaults_to_sqlite_in_state_dir(monkeypatch) -> None:
    # conftest points UAGENT_STATE_DIR at a per-test temporary directory,
    # whose a2a/ subdirectory does not exist yet: the default store must
    # create it rather than fail to open the database.
    monkeypatch.delenv("UAGENT_TASK_STORE", raising=False)
    monkeypatch.delenv("UAGENT_TASK_STORE_PATH", raising=False)
    store = _build_task_store()
    assert isinstance(store, SQLiteTaskStore)
    from uagent.utils.paths import get_state_dir

    expected = get_state_dir() / "a2a" / "tasks.sqlite3"
    assert Path(store.path) == expected
    assert expected.exists()


@pytest.mark.parametrize("value", ["memory", "inmemory", " Memory "])
def test_task_store_config_memory_opt_out(monkeypatch, value) -> None:
    monkeypatch.setenv("UAGENT_TASK_STORE", value)
    assert isinstance(_build_task_store(), InMemoryTaskStore)


def test_task_store_config_supports_sqlite(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_TASK_STORE", "sqlite")
    monkeypatch.setenv("UAGENT_TASK_STORE_PATH", str(tmp_path / "tasks.db"))
    store = _build_task_store()
    assert isinstance(store, SQLiteTaskStore)
    assert (tmp_path / "tasks.db").exists()


def test_task_store_config_sqlite_creates_missing_parent(
    monkeypatch, tmp_path
) -> None:
    target = tmp_path / "nested" / "dir" / "tasks.db"
    monkeypatch.setenv("UAGENT_TASK_STORE", "sqlite")
    monkeypatch.setenv("UAGENT_TASK_STORE_PATH", str(target))
    store = _build_task_store()
    assert isinstance(store, SQLiteTaskStore)
    assert target.exists()


def test_task_store_config_rejects_unknown_backend(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_TASK_STORE", "redis")
    with pytest.raises(ValueError):
        _build_task_store()
