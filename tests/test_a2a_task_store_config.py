from __future__ import annotations

from pathlib import Path

import pytest

from uagent.a2a.server import _build_task_store
from uagent.a2a.task_store import InMemoryTaskStore, SQLiteTaskStore


def _state_a2a_dir() -> Path:
    from uagent.utils.paths import get_state_dir

    return get_state_dir() / "a2a"


@pytest.fixture()
def default_sqlite_env(monkeypatch):
    # main() writes UAGENT_A2A_HOST / UAGENT_A2A_PORT straight into
    # os.environ, so another test may have left them behind: every test
    # here sets them explicitly.
    monkeypatch.delenv("UAGENT_TASK_STORE", raising=False)
    monkeypatch.delenv("UAGENT_TASK_STORE_PATH", raising=False)
    monkeypatch.delenv("UAGENT_A2A_PORT", raising=False)
    monkeypatch.delenv("UAGENT_A2A_HOST", raising=False)
    return monkeypatch


def test_task_store_config_defaults_to_sqlite_in_state_dir(
    default_sqlite_env,
) -> None:
    # conftest points UAGENT_STATE_DIR at a per-test temporary directory,
    # whose a2a/ subdirectory does not exist yet: the default store must
    # create it rather than fail to open the database.
    store = _build_task_store()
    assert isinstance(store, SQLiteTaskStore)
    expected = _state_a2a_dir() / "tasks.sqlite3"
    assert Path(store.path) == expected
    assert expected.exists()


@pytest.mark.parametrize("port", ["8765", "not-a-port", ""])
def test_task_store_default_port_keeps_original_file(
    default_sqlite_env, port
) -> None:
    # The default port and an unreadable port keep the original file
    # name, so data stored before per-port files existed stays in use.
    default_sqlite_env.setenv("UAGENT_A2A_PORT", port)
    store = _build_task_store()
    assert isinstance(store, SQLiteTaskStore)
    assert Path(store.path) == _state_a2a_dir() / "tasks.sqlite3"


def test_task_store_other_port_gets_its_own_file(default_sqlite_env) -> None:
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "8766")
    first = _build_task_store()
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "9000")
    second = _build_task_store()
    assert isinstance(first, SQLiteTaskStore)
    assert isinstance(second, SQLiteTaskStore)
    assert Path(first.path) == _state_a2a_dir() / "tasks-8766.sqlite3"
    assert Path(second.path) == _state_a2a_dir() / "tasks-9000.sqlite3"


def test_task_store_servers_on_two_ports_do_not_recover_each_other(
    default_sqlite_env,
) -> None:
    # The reason for per-port files: starting a server marks every
    # unfinished task in its file as failed, which must not reach a
    # task another server (on another port) is still running.
    from uagent.a2a.task_store import TaskRecord, TaskStatus

    default_sqlite_env.setenv("UAGENT_A2A_PORT", "8765")
    running = _build_task_store()
    running.create(TaskRecord(id="live-task"))
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "8766")
    starting = _build_task_store()
    assert starting.recover_incomplete() == []
    rec = running.get("live-task")
    assert rec is not None
    assert rec.status == TaskStatus.IN_PROGRESS.value


@pytest.mark.parametrize("host", ["0.0.0.0", " 0.0.0.0 ", ""])
def test_task_store_wildcard_host_keeps_port_only_names(
    default_sqlite_env, host
) -> None:
    default_sqlite_env.setenv("UAGENT_A2A_HOST", host)
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "8765")
    first = _build_task_store()
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "8766")
    second = _build_task_store()
    assert Path(first.path) == _state_a2a_dir() / "tasks.sqlite3"
    assert Path(second.path) == _state_a2a_dir() / "tasks-8766.sqlite3"


def test_task_store_same_port_different_hosts_get_separate_files(
    default_sqlite_env,
) -> None:
    # Two servers can bind the same port on different addresses
    # (127.0.0.1 and 127.0.0.2); they must not share a file, or the
    # second one's startup recovery fails the first one's running task.
    from uagent.a2a.task_store import TaskRecord, TaskStatus

    default_sqlite_env.setenv("UAGENT_A2A_PORT", "8765")
    default_sqlite_env.setenv("UAGENT_A2A_HOST", "127.0.0.1")
    running = _build_task_store()
    running.create(TaskRecord(id="live-task"))
    default_sqlite_env.setenv("UAGENT_A2A_HOST", "127.0.0.2")
    starting = _build_task_store()
    assert Path(running.path) == _state_a2a_dir() / "tasks-127.0.0.1-8765.sqlite3"
    assert Path(starting.path) == _state_a2a_dir() / "tasks-127.0.0.2-8765.sqlite3"
    assert starting.recover_incomplete() == []
    rec = running.get("live-task")
    assert rec is not None
    assert rec.status == TaskStatus.IN_PROGRESS.value


def test_task_store_host_label_is_file_safe_and_unique(default_sqlite_env) -> None:
    # IPv6 colons are not file-name safe; replacing them must not make
    # two different addresses collide.
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "9000")
    names = set()
    for host in ("::1", "[::1]", "__1", "LOCALHOST", "localhost"):
        default_sqlite_env.setenv("UAGENT_A2A_HOST", host)
        name = Path(_build_task_store().path).name
        assert ":" not in name and "[" not in name
        names.add(name)
    # "::1" and "[::1]" are the same address; so are the two spellings
    # of localhost. "__1" is a different (if odd) host name.
    assert len(names) == 3


@pytest.mark.parametrize("port", ["0", "-1"])
def test_task_store_ephemeral_port_uses_memory(default_sqlite_env, port) -> None:
    # An OS-assigned port changes on every start: no stable file to reuse.
    default_sqlite_env.setenv("UAGENT_A2A_PORT", port)
    assert isinstance(_build_task_store(), InMemoryTaskStore)
    assert not (_state_a2a_dir() / "tasks-0.sqlite3").exists()


def test_task_store_explicit_path_wins_over_port(
    default_sqlite_env, tmp_path
) -> None:
    target = tmp_path / "shared.db"
    default_sqlite_env.setenv("UAGENT_A2A_PORT", "0")
    default_sqlite_env.setenv("UAGENT_TASK_STORE_PATH", str(target))
    store = _build_task_store()
    assert isinstance(store, SQLiteTaskStore)
    assert Path(store.path) == target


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
