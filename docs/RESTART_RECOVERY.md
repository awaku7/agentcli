# Restart Recovery

The A2A server stores tasks in SQLite by default, in one file per listener (bind address and port) under `<state dir>/a2a/` (the state dir is `~/.uag` unless `UAGENT_STATE_DIR` overrides it). The directory is created on first start.

| The server listens on | Default file |
| --- | --- |
| `0.0.0.0` (the default address), port 8765 (the default port) | `tasks.sqlite3` |
| `0.0.0.0`, any other port, e.g. 8766 | `tasks-8766.sqlite3` |
| Any other address, e.g. `127.0.0.1` port 8765 | `tasks-127.0.0.1-8765.sqlite3` |
| Port 0 (OS-assigned, changes on every start), any address | none: tasks stay in memory |

The address and port are the ones the server actually binds: when the requested port is in use and the server moves to the next free one, it also uses that port's file. Two servers on the same port but different addresses (e.g. `127.0.0.1` and `127.0.0.2`) get different files. A server restarted on the same address and port finds its earlier tasks again. The address is compared as written (lower-cased, IPv6 brackets removed), so `localhost` and `127.0.0.1` are different files; characters that are not file-name safe, such as IPv6 colons, are replaced and a short hash of the address is appended.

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

The stored tasks include each turn's user input and agent reply. Old conversations are deleted automatically; see Retention.

Every server process that uses the same file shares its tasks, and on startup each one marks every unfinished task in that file as interrupted. The per-listener default keeps servers running side by side on one machine apart automatically. An explicit `UAGENT_TASK_STORE_PATH` turns that off: if several servers run at the same time, give each its own path.

## Retention

Stored conversations are deleted after a period without activity, so the file does not grow forever.

- **What goes:** whole conversations (A2A contexts), never part of one. A conversation qualifies when its most recent activity is older than the retention period and none of its tasks is still running or being cancelled. A task without a conversation is judged on its own.
- **How long:** `UAGENT_TASK_STORE_RETENTION_DAYS`, default `30`. `0` turns automatic deletion off. A value that is not a non-negative integer falls back to 30.
- **When:** each time the server starts (right after restart recovery) and every 6 hours while it runs. Each sweep logs a `task_store.pruned` event with counts only, never message text.
- **Safe with concurrent writers:** the check and the deletion happen in one transaction, so a turn that starts or finishes in a conversation during a sweep keeps that conversation, even when another process uses the same file.
- **Forks** count as new activity: a fork's records take the fork time as their last activity, so forking an old conversation does not get the fork deleted at the next sweep.

Manual cleanup runs once and exits without serving. It uses the task store of the listener given by `--host` / `--port` (or `UAGENT_TASK_STORE_PATH`), exactly as given:

```text
uaga --prune-tasks --dry-run                 # report what would be deleted
uaga --prune-tasks                           # delete (retention period)
uaga --prune-tasks --older-than-days 7       # delete with another period
uaga --prune-tasks --vacuum                  # delete, then compact the file
```

Deleted rows leave free space that SQLite reuses for new rows, so the file stops growing; it only shrinks with `--vacuum`, which rewrites the file and blocks writers while it runs.

With the AG-UI endpoint enabled, `DELETE /agui/sessions/{threadId}` deletes one conversation at once (409 while it has a running task).

Deleted tasks are gone for every API: `GET /tasks/{id}` and its checkpoint return 404 afterwards.

## I18N

`TASK_INTERRUPTED_BY_RESTART` and `task.recovered_after_restart` are stable machine-readable values and are not translated. User-facing clients should translate their presentation while preserving these values in API responses and logs.

## Checkpoints

Task stores also expose `save_checkpoint(task_id, checkpoint)` and `load_checkpoint(task_id)` for durable recovery metadata. Checkpoints contain structured, application-owned data; secret values must not be stored in them. Automatic resume of an interrupted LLM or Tool call is intentionally not performed yet.
