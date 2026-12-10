# Restart Recovery

The A2A server stores tasks in SQLite by default, in one file per listening port under `<state dir>/a2a/` (the state dir is `~/.uag` unless `UAGENT_STATE_DIR` overrides it). The directory is created on first start.

| Port the server listens on | Default file |
| --- | --- |
| 8765 (the default port) | `tasks.sqlite3` |
| Any other port, e.g. 8766 | `tasks-8766.sqlite3` |
| 0 (OS-assigned, changes on every start) | none: tasks stay in memory |

The port is the one the server actually binds: when the requested port is in use and the server moves to the next free one, it also uses that port's file. A server restarted on the same port finds its earlier tasks again.

When the A2A server starts with a persistent SQLite TaskStore, tasks left in `IN_PROGRESS` or `CANCEL_REQUESTED` are detected and marked `FAILED` with the stable error code `TASK_INTERRUPTED_BY_RESTART`.

The original input, task history, and error code remain available through the normal task APIs. A structured `task.recovered_after_restart` event records the recovery count without exposing secrets.

This behavior is intentionally conservative: uagent does not resume an interrupted LLM or Tool call automatically. Checkpoint-based resume is a separate feature.

## Configuration

`UAGENT_TASK_STORE` selects the backend: `sqlite` (default) or `memory`. `UAGENT_TASK_STORE_PATH` overrides the SQLite file location.

```text
UAGENT_TASK_STORE=sqlite
UAGENT_TASK_STORE_PATH=/path/to/tasks.sqlite3
```

On Windows PowerShell:

```powershell
$env:UAGENT_TASK_STORE = "sqlite"
$env:UAGENT_TASK_STORE_PATH = "$HOME/.uag/a2a/tasks.sqlite3"
```

To keep tasks only in process memory (nothing written to disk; all tasks, conversation continuation and restart recovery are lost when the server stops):

```text
UAGENT_TASK_STORE=memory
```

The stored tasks include each turn's user input and agent reply. Old tasks are not pruned automatically yet.

Every server process that uses the same file shares its tasks, and on startup each one marks every unfinished task in that file as interrupted. The per-port default keeps servers running side by side on one machine apart automatically. An explicit `UAGENT_TASK_STORE_PATH` turns that off: if several servers run at the same time, give each its own path.

## I18N

`TASK_INTERRUPTED_BY_RESTART` and `task.recovered_after_restart` are stable machine-readable values and are not translated. User-facing clients should translate their presentation while preserving these values in API responses and logs.

## Checkpoints

Task stores also expose `save_checkpoint(task_id, checkpoint)` and `load_checkpoint(task_id)` for durable recovery metadata. Checkpoints contain structured, application-owned data; secret values must not be stored in them. Automatic resume of an interrupted LLM or Tool call is intentionally not performed yet.
