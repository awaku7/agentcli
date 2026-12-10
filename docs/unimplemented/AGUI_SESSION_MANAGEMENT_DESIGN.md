# AG-UI session management — design memo (item 10)

Requested 2026-12-10 via the UAG SDK side chat (user-approved there).
Design-first, like items 5, 8 and 9. Decisions G1–G6 below are
Muse's recommendations, pending the user's call.

## What exists today (verified in origin/main ffc70cf54)

- An AG-UI "session" already exists: it is the A2A **context**.
  `POST /agui/run` takes `threadId` (== A2A `contextId`); the SDK's
  `session_id` already maps to it. Every run creates a `TaskRecord`
  in the A2A task store whose input message carries that contextId.
- **Resume already works**: the engine receives `history` from
  `_context_history(context_id)` — the last 10 SUCCEEDED tasks of
  the context, rebuilt as `{role: user|assistant, content}` pairs
  from the stored input/output messages. Failed/cancelled turns
  contribute nothing.
- The task store is a protocol with two implementations
  (`InMemoryTaskStore`, `SQLiteTaskStore`). It offers `list_page`
  (cursor paging, optional context filter) and
  `recent_context_tasks` (one bounded query). There is **no**
  "list distinct contexts" query yet.
- `TaskRecord`: id, created_at, updated_at, status,
  input_message, output_message, error, checkpoint.
- Run **events are not stored** (AguiRun buffers live in memory per
  run), so a history endpoint can only return messages, not an
  event replay. `attach()` stays run-scoped, unchanged.
- Auth on every AG-UI route is the single A2A bearer token
  (`require_bearer_auth`). There is no per-user tenancy on this
  server: everyone past the bearer gate is the same principal.
- SessionStart context hooks fire only when the run's history is
  empty (item 8 part 1) — this interacts with fork, see G4.

## Decisions

### G1 — Endpoint shape

A (recommended): REST-style, under the existing gate and prefix.

- `GET /agui/sessions` — list sessions (G2).
- `GET /agui/sessions/{threadId}/messages` — history (G3).
- `POST /agui/sessions/{threadId}/fork` — fork (G4); body may
  carry `throughTurn` (optional); returns the new `threadId`.
- Resume needs **no** endpoint: running with the same `threadId`
  is already the resume form; the list just makes it discoverable.

B: JSON-RPC-ish actions on one path — off-pattern for this
surface; not recommended.

### G2 — What the list returns

Per session: `threadId`, `createdAt` (first task), `updatedAt`
(last task), `turns` (count of SUCCEEDED tasks), `preview`
(first user text, capped at 200 chars). Sorted by last activity,
newest first. Paging: `limit` (default 50, max 200) + the store's
existing cursor form.

Scope sub-decision: the store cannot tell AG-UI contexts from
plain-A2A contexts (AG-UI runs create ordinary task records).

- A (recommended): list **all** contexts — one shared conversation
  space, no new marker plumbing.
- B: AG-UI only — needs a marker stored on AG-UI task records and
  filtering in the new store query.

Needs one new store method (`list_contexts`) on the protocol and
both implementations: a bounded grouped query (contextId, min/max
timestamps, succeeded count, first input message), not a scan of
`list()` in the endpoint.

### G3 — History content and paging

A (recommended): message pairs — the same projection
`_context_history` builds (`{role, content}` from stored input /
output messages), but complete instead of the last-10 window,
grouped per turn with the task id and the task's timestamps:

```
{threadId, turns: [{taskId, createdAt, updatedAt,
                    user: "...", assistant: "..."}], nextCursor}
```

Only SUCCEEDED tasks appear (the same rule as continuation, so
what the SDK shows is exactly what a resume would replay, plus
older turns beyond the 10-turn window). Paging by turns: `limit`
(default 50 turns, max 200) + cursor, oldest first.

B: raw task records / event log — events are not stored, and raw
records leak A2A internals; not recommended.

Note the honest limit: history shows user/assistant **text** only.
Tool calls and intermediate steps of past turns are not in the
task records and cannot be reconstructed.

### G4 — Fork semantics

A (recommended): **copy records**. Fork creates new `TaskRecord`s
under a fresh contextId, copying the input/output messages of the
source context's SUCCEEDED tasks (new task ids, status SUCCEEDED,
checkpoint cleared). Continuation, history and listing then work
for the fork with zero engine changes. `throughTurn` (optional,
1-based count of completed turns) limits how much is copied;
omitted = all completed turns. An in-progress turn is never
copied (only completed tasks exist as records to copy). The
response returns the new `threadId` (server-minted uuid, like
runId/taskId today).

B: seed-reference (store a pointer the engine consults) — new
plumbing in `_context_history` and the store; against the
reuse-first directive; not recommended.

SessionStart on a fork's first run:

- A (recommended): the fork's history is non-empty, so by the
  existing rule SessionStart is **not** consulted — a fork is a
  continuation, not a first run. Consistent, no special case.
- B: treat a fork's first run as a first run and consult
  SessionStart — needs a "fresh thread" marker the engine checks;
  extra state for a subtle gain.

### G5 — Owner scope

A (recommended, and really just a statement of fact): sessions
live behind the existing bearer auth, server-wide. There is no
per-user split to add — the A2A server is single-tenant today and
every AG-UI route already shares that boundary. The design adds
no tenancy; if per-user tokens ever arrive, contexts would need
an owner column then, as a separate item.

### G6 — Naming

`threadId` stays the wire name for a session (AG-UI's own term;
the SDK maps its `session_id` onto it). No new identifier is
introduced.

## Implementation sketch (after decisions)

- `task_store.py`: `list_contexts(limit, cursor)` on the protocol
  + both implementations (SQLite: one GROUP BY query; in-memory:
  one pass over entries, bounded by limit).
- `server.py`: the three routes beside the other `/agui` routes,
  same gate check (`UAGENT_A2A_AGUI_ENABLED`) and bearer auth;
  malformed paging/fork bodies → 400 like the other parsers.
  Fork = read `recent_context_tasks`-style listing of the source
  context (all SUCCEEDED, paged internally), then `store.create`
  per copied record.
- No event-schema change (these are plain JSON endpoints, not SSE
  events). DEVELOP.md / DEVELOP.ja.md AG-UI sections updated.
- Tests: store-level (grouping, paging, both implementations),
  endpoint-level (list shape, history projection matches
  `_context_history`, fork copies + resume-on-fork replays the
  copied turns, fork of unknown threadId → 404, gate off → 404).
