# Restart Recovery

The A2A server stores tasks in SQLite by default, at `<state dir>/a2a/tasks.sqlite3` (the state dir is `~/.uag` unless `UAGENT_STATE_DIR` overrides it). The directory is created on first start.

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

Every server process that uses the same file shares its tasks, and on startup each one marks every unfinished task in that file as interrupted. When you run several A2A servers on one machine at the same time, give each its own `UAGENT_TASK_STORE_PATH` (or its own `UAGENT_STATE_DIR`).

## I18N

`TASK_INTERRUPTED_BY_RESTART` and `task.recovered_after_restart` are stable machine-readable values and are not translated. User-facing clients should translate their presentation while preserving these values in API responses and logs.

## Checkpoints

Task stores also expose `save_checkpoint(task_id, checkpoint)` and `load_checkpoint(task_id)` for durable recovery metadata. Checkpoints contain structured, application-owned data; secret values must not be stored in them. Automatic resume of an interrupted LLM or Tool call is intentionally not performed yet.
