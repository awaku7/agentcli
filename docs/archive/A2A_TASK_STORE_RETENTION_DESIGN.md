# A2A task store retention and cleanup — design memo (#648)

Design-first, like the AG-UI session management memo
(`docs/design/AGUI_SESSION_MANAGEMENT_DESIGN.md`).

## Decision record (2026-12-10)

The user accepted every recommendation as written: in each section
the option marked "recommended" is the decision.

- **R1**: A — whole contexts; tasks without a contextId on their own.
- **R2**: A — age by last activity, `UAGENT_TASK_STORE_RETENTION_DAYS`,
  default 30, `0` disables automatic cleanup.
- **R3**: A — never a context with an IN_PROGRESS or CANCEL_REQUESTED
  task; no checkpoint exception.
- **R4**: A — on start (after restart recovery) and every 6 hours.
- **R5**: A — `uaga --prune-tasks [--older-than-days N] [--dry-run]
  [--vacuum]`; no HTTP prune endpoint.
- **R6**: A — `DELETE /agui/sessions/{threadId}` (204 / 404 / 409).
- **R7**: A — one re-checking `DELETE` statement per sweep.
- **R8**: A — fork copies keep `created_at`, take the fork time as
  `updated_at` (changes #653).
- Disk: A — no automatic `VACUUM`; `--vacuum` on request.

**Implemented** in #655 (closes #648). The current behavior is
documented in `docs/RESTART_RECOVERY.md` (Retention) and
`src/uagent/docs/DEVELOP.md` (Task store and AG-UI rows); this memo
records the reasoning. "What exists today" and the implementation
sketch describe the code as it stood before the work began.

## Why now

- #649 made SQLite the default task store. Every A2A or AG-UI turn now
  writes one row that holds the user's input and the agent's reply,
  and nothing ever deletes it. Before #649 the default store lived in
  process memory, so a restart dropped everything; now the file grows
  without bound on every install.
- #652 / #653 added a session list, history and fork on top of the
  store. The list reads every task's light fields on each call, so it
  slows down as the table grows, and every fork adds a copy of a
  conversation.

## What exists today (verified at d83f882, main after #653)

- **No delete anywhere.** The `TaskStore` protocol, `InMemoryTaskStore`
  and `SQLiteTaskStore` have no delete operation. The SQLite table is
  `tasks(id, created_at, updated_at, status, input_message,
  output_message, error, checkpoint)`; the contextId lives inside the
  `input_message` JSON, indexed by `idx_tasks_context_created` (#652).
- **Who reads old tasks.**
  - Conversation continuation (`_context_history`) replays only the
    latest 10 SUCCEEDED tasks of a context.
  - `GET /agui/sessions/{threadId}/messages` shows a context's whole
    completed history; fork copies it.
  - `GET /tasks`, `GET /tasks/{id}` and the checkpoint routes serve
    any stored task. Remote callers (`a2a_poll`, `RemoteAgentRuntime`)
    poll a task id after sending, and `RemoteAgentRuntime` saves
    checkpoints to resume work on a task.
- **What a task can still be attached to.** A running task has a
  process-local `TaskRuntime`, an `AguiRun` buffer (in memory, per
  run) and background sub-agent jobs owned by the task id
  (`_task_job_owner`). All of these exist only while the task is
  IN_PROGRESS or CANCEL_REQUESTED, or shortly after it finishes.
- **Timestamps.** `created_at` / `updated_at` are ISO strings written
  by `_now_iso` (UTC, microseconds, `Z`). Older records may have
  second precision; the stores compare timestamps parsed, not as
  strings.
- **Fork keeps the source's timestamps** (#653, G4 timestamps A), so a
  new fork of an old conversation has an old `updated_at` on every
  copied record. See R8.
- **Files.** One SQLite file per listener (#649), in WAL mode. Two
  servers share a file only when the user sets the same
  `UAGENT_TASK_STORE_PATH` for both.
- **Existing conventions.** The CLI session store prunes manually:
  `:sessions prune --keep N`, dry-run unless `--yes`, never the active
  session, and `:sessions vacuum` separately. Age-based settings
  elsewhere use `*_RETENTION_DAYS` (e.g. `UAGENT_MATTER_LOG_RETENTION_DAYS`,
  default 30) or `*_TTL*`.

## Decisions

### R1 — Unit of deletion

- A (recommended): **whole contexts.** A context is deleted only when
  all of its tasks qualify, so every conversation is either complete
  or gone. Partial deletion would silently shorten the history a
  session shows and the prefix a fork copies, while continuation
  (last 10 turns) would keep working, which is confusing. Tasks
  without a contextId (possible for records from older clients) are
  judged on their own.
- B: individual tasks by age. Simpler SQL, but splits conversations.

### R2 — Policy and default

- A (recommended): **age by last activity.** A context qualifies when
  its newest `updated_at` is older than the cutoff.
  `UAGENT_TASK_STORE_RETENTION_DAYS` sets it, **default 30**, the
  same as `UAGENT_MATTER_LOG_RETENTION_DAYS`; `0` turns automatic
  cleanup off. Defaulting to on is safe in the sense that matters:
  until #649 every task was lost on restart, so keeping 30 days is
  strictly more retention than the old default ever gave.
- B: also a count limit (keep the newest N contexts). Useful for small
  disks, but a second knob with its own edge cases; can be added later
  without changing A.
- C: off by default, opt in. The file then grows without bound for
  everyone who does not read the docs.

### R3 — What is never deleted

- A (recommended): a context with any IN_PROGRESS or CANCEL_REQUESTED
  task is skipped entirely, whatever its age. Runtime handles, run
  buffers and sub-agent jobs exist only for such tasks, so nothing
  that is still attached to a task can lose it. No other exception:
  a checkpoint on a finished task older than the cutoff is old
  recovery data for work that is over.
- B: additionally keep tasks with a checkpoint. Checkpoints belong to
  remote callers that may never come back; keeping them forever brings
  back the unbounded growth for exactly those rows.

### R4 — When cleanup runs

- A (recommended): **on server start** (right after
  `recover_incomplete`) **and then every 6 hours** from a background
  task in the app lifespan, so a long-running server is cleaned too.
  Each run logs one structured event with the number of contexts and
  tasks deleted (`task_store.pruned`), never their content.
- B: start-up only. A server that runs for months never prunes.
- C: manual only (R5). Most users never run it.

### R5 — Manual control

- A (recommended): a one-shot server option,
  `uaga --prune-tasks [--older-than-days N] [--dry-run]`. It opens the
  store this listener would use (same host/port/path resolution),
  reports what it would delete or deletes it, and exits without
  serving. `--dry-run` lists counts and the oldest/newest last
  activity of the candidates, never message text.
- B: an HTTP endpoint. Every client past the single bearer token is the
  same principal (no tenancy, G5), so any client could wipe every
  conversation; not recommended.

### R6 — Deleting one session explicitly

- A (recommended): `DELETE /agui/sessions/{threadId}` behind the AG-UI
  gate and bearer auth, the counterpart of fork. 204 on success, 404
  for an unknown thread, 409 while the session has an active task
  (R3). This is a new capability (nothing can delete today), but it
  sits behind the same trust boundary as starting runs and reading
  history: one bearer token, one principal (G5).
- B: no per-session delete; only age-based cleanup.

### R7 — Concurrency and atomicity

- A (recommended): one `DELETE` statement per sweep in SQLite whose
  `WHERE` clause re-checks the conditions itself (last activity older
  than the cutoff, no active task in the context), using the contextId
  index. A turn that starts or finishes in the context while the sweep
  runs makes the context recent or active inside the same statement,
  so it is never deleted underneath a run, even when another process
  shares the file. The in-memory store does the same under its lock.
  Explicit deletion (R6) uses the same re-check.

  Timestamp comparison inside SQL is on strings. For records written
  by `_now_iso` that is exact; legacy second-precision records can only
  be misjudged within the same second as the cutoff, which does not
  matter at day granularity.
- B: compute candidates in Python, then delete by id. A turn added
  between the two steps could be deleted with its context.

### R8 — Fork activity (change to #653)

A fork copies the source's records with their original `created_at`
and `updated_at`. With R2, a fresh fork of a conversation older than
the cutoff is eligible for deletion at the next sweep — possibly
minutes after it was created.

- A (recommended): copies keep the source's `created_at` (history
  order and "when was this said" stay true) but take the **fork time
  as `updated_at`** (when this record was written). The fork then
  counts as fresh activity for retention, and it also appears at the
  top of the session list instead of below its source, which removes
  the side effect the G4 memo had to document. Tie order is unaffected
  (it is by `created_at`, then id).
- B: keep both timestamps and exempt forks by a marker — new state to
  maintain for one case.

### Disk space (no decision needed unless you want B)

Deleted rows leave free pages that SQLite reuses for new rows, so at
steady state the file stops growing instead of shrinking.

- A (recommended): no automatic `VACUUM` (it rewrites the whole file
  and blocks writers). `--prune-tasks` gets a `--vacuum` flag for users
  who want the space back.
- B: `auto_vacuum = INCREMENTAL` — only takes effect on databases
  created after the setting, so existing files would not benefit.

## Out of scope

- Per-user ownership or retention per user (G5: single principal).
- Archiving or exporting before deletion.
- Retention for the CLI session store, which has its own
  `:sessions prune`.

## Implementation sketch (after decisions)

- `task_store.py`: `prune_contexts(cutoff, *, dry_run) -> PruneResult`
  and `delete_context(context_id) -> Literal["deleted", "active",
  "missing"]` on the protocol and both stores, with the R7 single
  statement in SQLite.
- `server.py`: start-up sweep after `recover_incomplete`, a lifespan
  background task every 6 hours (cancelled on shutdown), the
  `--prune-tasks` one-shot option (R5), and `DELETE
  /agui/sessions/{threadId}` (R6). Fork: `updated_at` = fork time (R8).
- Docs: `docs/RESTART_RECOVERY.md` (retention section), DEVELOP.md /
  DEVELOP.ja.md, CHANGELOG en/ja; this memo moves to `docs/`.
- Tests (both stores): only contexts entirely older than the cutoff
  go; a context with one recent task stays whole; an active context
  stays at any age; tasks without a contextId; retention 0 disables;
  dry-run deletes nothing; repeated sweeps delete nothing more; a
  task added to a context during a sweep keeps the context (SQLite
  statement re-check); a fresh fork of an old conversation survives a
  sweep (R8); DELETE route 204/404/409 and gate/auth; the one-shot
  option resolves the same file as the server.
