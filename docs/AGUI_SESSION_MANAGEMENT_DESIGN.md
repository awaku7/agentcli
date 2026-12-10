# AG-UI session management — design memo (item 10)

Requested 2026-12-10 via the UAG SDK side chat (user-approved there).
Design-first, like items 5, 8 and 9. Decisions G1–G6 below are
Muse's recommendations; G7 and the details added to G2–G4 come
from the revision below. All are now decided: see the decision
record.

Revised 2026-12-10 after a check against the code at e7c032b:
added the store and message facts the first draft missed, the
field, paging and validation details of G2–G4, the id rewriting,
timestamp and atomicity rules a fork needs, G7 (persistence and
indexing) and an explicit out-of-scope list. Then: the fork
snapshot is defined as one read of the exact records, new fork ids
are assigned so tied timestamps keep their order (review findings
on #647), and the G7 persistence choice is decided.

## Decision record (2026-12-10)

The user accepted every recommendation in this memo as written.
Where a section lists options, the one marked "recommended" is the
decision; bracketed recommendations in the "to pin down" lists are
decided the same way. In short:

- **G1**: A — `GET /agui/sessions`,
  `GET /agui/sessions/{threadId}/messages`,
  `POST /agui/sessions/{threadId}/fork`; no resume endpoint.
- **G2**: list fields as specified plus `active`; all statuses
  count for `createdAt` / `updatedAt` / `preview`; zero-turn
  contexts are listed; own context page token; scope A (all
  contexts, plain A2A included).
- **G3**: A — per-turn message pairs, SUCCEEDED only, oldest
  first; empty side as `null`; unknown threadId → 404, a context
  without SUCCEEDED turns → `turns: []`.
- **G4**: A — copy records with the listed rewrites; timestamps A
  (keep originals) with sorted fresh ids for tie order; atomicity A
  (`create_many`); one-read snapshot; validation as listed;
  SessionStart A (not consulted on a fork's first run).
- **G5**: A — existing bearer auth, server-wide, no tenancy.
- **G6**: `threadId` stays; `pageSize` / `pageToken` /
  `nextPageToken`.
- **G7**: persistence decided earlier (SQLite default, #649);
  indexing A (expression index on the contextId in
  `SQLiteTaskStore.__init__`); no contexts summary table.

**Implemented**: list and history in #652, fork in the follow-up
PR, both on top of the SQLite default (#649). The current behavior
is documented in `src/uagent/docs/DEVELOP.md` (AG-UI endpoint row);
this memo records the reasoning behind it. The sections below
("What exists today", the implementation sketch) describe the code
as it stood before the work began.

## What exists today (verified in origin/main ffc70cf54, rechecked at e7c032b)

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
- The default task store is **in-memory** (`UAGENT_TASK_STORE`
  defaults to `memory`). With it, every session, its history and
  every fork vanish on a server restart; only
  `UAGENT_TASK_STORE=sqlite` keeps them. #649 makes SQLite the
  default (G7).
- The contextId is not a column: it lives inside the
  `input_message` JSON, which also carries the task's own `taskId`
  and `messageId`. SQLite reads it with `json_extract`, and no index
  covers it. `recent_context_tasks` walks the creation index newest
  first and stops after `limit` matches, so it is cheap for a recent
  context but reads the whole table for an old or unknown one; a
  full-history read or a grouped query always scans everything
  (`list_page` already reads every row's light fields). See G2 and
  G7.
- `output_message` is the engine's reply dict and can carry extras
  besides the text, e.g. `background_jobs` /
  `background_jobs_truncated` describing jobs owned by that task.
- Plain A2A `message:send` / `message:stream` mint a fresh contextId
  whenever the client omits one, so every one-off A2A call is a
  context of its own. See G2 scope.
- A per-context task listing already exists: `GET /tasks?contextId=`
  pages raw task records with the standard `pageSize` / `pageToken`
  parameters. Its page token encodes a **task** position
  (status timestamp, creation timestamp, task id), not a context
  position.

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
newest first. Paging: `pageSize` (default 50, max 200) +
`pageToken`, the names the existing `GET /tasks` uses (see G6).

Field definitions to pin down (recommended in brackets):

- Which tasks count for `createdAt` / `updatedAt` / `preview`
  [all statuses: a session whose first turn failed still started
  then, and the last activity may be a failed or running turn].
- Whether a context with **zero** SUCCEEDED turns is listed (only
  failed, cancelled or running tasks) [yes, with `turns: 0`: it is
  resumable, and hiding it makes a running first turn invisible].
- `active` (bool): the context has an IN_PROGRESS or
  CANCEL_REQUESTED task [add it: without it a client cannot tell a
  session it may fork or resume safely from one mid-turn].

Cursor: the existing page token encodes a task position and cannot
be reused. `list_contexts` needs its own opaque token over the
context sort key (`updatedAt`, `threadId`). Because the sort key is
last activity, a session that gets a new turn while a client pages
moves to the front: it is skipped on later pages, never returned
twice. State this as accepted behavior (the same trade-off the
task listing documents) rather than promise a snapshot.

Scope sub-decision: the store cannot tell AG-UI contexts from
plain-A2A contexts (AG-UI runs create ordinary task records).

- A (recommended): list **all** contexts — one shared conversation
  space, no new marker plumbing. Consequence: every plain A2A call
  sent without a contextId appears as a one-turn session (see
  "What exists today"), so on a server also used by A2A clients
  the list fills with them.
- B: AG-UI only — needs a marker stored on AG-UI task records and
  filtering in the new store query. Records created before the
  marker exists are not AG-UI-marked and drop out of the list.

Needs one new store method (`list_contexts`) on the protocol and
both implementations: one grouped query (contextId, min/max
timestamps, succeeded count, first input message), not a scan of
`list()` in the endpoint. Note that this query is **not** bounded
by the page size: grouping by context and ordering by last
activity reads every task row on every call (in SQLite as well as
in memory), the same cost `list_page` already has. An index on the
contextId helps the per-context queries (G3, G4) but not this one;
only a maintained per-context summary would. See G7.

### G3 — History content and paging

A (recommended): message pairs — the same projection
`_context_history` builds (`{role, content}` from stored input /
output messages), but complete instead of the last-10 window,
grouped per turn with the task id and the task's timestamps:

```
{threadId, turns: [{taskId, createdAt, updatedAt,
                    user: "...", assistant: "..."}], nextPageToken}
```

Only SUCCEEDED tasks appear (the same rule as continuation, so
what the SDK shows is exactly what a resume would replay, plus
older turns beyond the 10-turn window). Paging by turns:
`pageSize` (default 50 turns, max 200) + `pageToken`, oldest
first. The token encodes the turn's (`createdAt`, `taskId`), the
key `recent_context_tasks` already orders by.

Details to pin down (recommended in brackets):

- A SUCCEEDED turn whose user or assistant text is empty:
  `_context_history` drops each empty side separately, so the
  turn object needs a rule [keep the turn, send the empty side as
  `null`; the turn still counts in `turns` and in `throughTurn`].
- Unknown `threadId` [404 when the store holds no task at all for
  it; a context that has tasks but no SUCCEEDED turn returns
  `turns: []`]. Contexts are not registered anywhere, so "exists"
  can only mean "has at least one task".
- Relation to `GET /tasks?contextId=`: that route stays the raw,
  A2A-shaped view (all statuses, task records); this one is the
  conversation view. Say so in DEVELOP.md so the two are not
  mistaken for duplicates.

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

What "copy" must rewrite (missing from the first draft):

- `input_message.contextId` → the new threadId. **Required**: the
  store finds a task's context only through this field, so a copy
  that keeps it stays in the **source** session (doubling its
  turns) and the fork is empty.
- `input_message.taskId` → the new task id, and a fresh
  `messageId`, so the copy does not claim the source task's ids.
- `output_message`: the same id fields if present; drop
  `background_jobs` / `background_jobs_truncated`, which describe
  jobs owned by the source task and cannot be looked up from the
  copy.
- `error` cleared (only SUCCEEDED tasks are copied anyway).

Timestamps: history and continuation order turns by `created_at`
(then id).

- A (recommended): keep each source turn's original `created_at` /
  `updated_at`, **and assign the new task ids in an order that
  preserves ties** (below). The fork's history then shows when each
  turn really happened; the fork's `createdAt`
  in the list then predates the fork call, which is accurate for a
  copy of an older conversation. Side effect: since the list sorts
  by last activity, a fresh fork sits at its last copied turn's
  time, below the source, until its first new run — the client
  holds the returned threadId, so it does not need to find it in
  the list.
- B: stamp copies with the fork time, in order. Needs strictly
  increasing timestamps per copy (`_now_iso` has microsecond
  precision, so a tight loop can still collide and fall back to
  random-id order) — fragile.

Tie order (needed by A): both stores order turns by `created_at`
and break ties by **task id** (SQLite `ORDER BY created_at, id`;
`_latest_by_creation` sorts by parsed timestamp, then id). Ties
are real: records written before timestamps kept microseconds
share second-precision values, and `_latest_by_creation` exists to
read those. Keeping the timestamps but drawing a fresh random id
per copy re-sorts every tied group by the new ids — two tied
turns replayed as `first, second` in the source can replay as
`second, first` in the fork, feeding the model a reordered
conversation on resume (review finding on #647, reproduced with
`InMemoryTaskStore`).

Rule: take the captured source turns in the stores' own order
(`created_at`, then source id), draw one fresh `uuid4` per turn,
**sort the new ids**, and assign them to the turns in that order.
New ids then increase along the source order, so every tied group
keeps its order under the same comparison (lower-case hex uuids
compare the same as strings in SQLite and in Python), with no
change to the id format, the timestamps or the stores.

(Rejected alternatives: nudging tied copies' timestamps by a
microsecond — falsifies the recorded time and can collide with the
next real timestamp; a separate sequence column — a schema change
for every store.)

Atomicity: `store.create` writes one record per call and there is
no batch method. A failure mid-copy leaves a partial fork that is
already listable and resumable under the new threadId.

- A (recommended): add `create_many(records)` to the protocol —
  one transaction in SQLite, one lock hold in memory — so a fork
  is all or nothing.
- B: copy one by one and accept partial forks (the new threadId is
  only returned on success, but the records stay).

Snapshot: the source can gain a turn while the fork reads it, and
turns do not complete in creation order. `/agui/run` rejects only a
duplicate `runId`, not a second concurrent run on the same
`threadId`, so an older task A can still be running while a newer
task B has already SUCCEEDED. Fixing only the **count** first is
therefore not a snapshot: with A running and B done the count is 1;
if A then succeeds before the records are read, "the first SUCCEEDED
turn by creation order" is A, not B, and `throughTurn` selects a
different prefix than the one that existed when the call began.

The fork must capture the exact source records in **one read**:
a single store call that returns the SUCCEEDED tasks of the context
in creation order inside one SQLite read transaction (one
`SELECT`, or `BEGIN` … `COMMIT` around several) or under one hold
of the in-memory lock. `throughTurn` is applied to that captured
list, and only those records are rewritten and written by
`create_many`. Nothing re-queries the source after the capture.
The source must not be paged across separate calls for a fork; if a
very long context needs a cap, the cap is a 400, not a second read.

Accepted consequence, stated in the API docs: with concurrent runs
on one thread, "turn N" is defined by creation order among the turns
that had SUCCEEDED at capture time. A turn that was still running
then and completes later sorts **before** newer completed turns in
the source's history afterwards, so the same `throughTurn` can
select a different prefix on a later call. A client that needs a
stable prefix should fork only when the source has no active run
(the `active` flag in G2).

Validation (all 400 `INVALID_ARGUMENT` unless noted):
`throughTurn` not a positive integer; `throughTurn` greater than
the source's completed turns [400 rather than clamping, so a
client never gets a shorter fork than it asked for silently];
unknown source threadId → 404; a source with tasks but zero
SUCCEEDED turns [400: there is nothing to fork; the client can
just start a new thread].

SessionStart on a fork's first run:

- A (recommended): the fork's history is non-empty, so by the
  existing rule SessionStart is **not** consulted — a fork is a
  continuation, not a first run. Consistent, no special case.
  (Edge: "non-empty" is the rebuilt history, so a fork whose
  copied turns all have empty text would still consult it — the
  same as any such context today.)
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

Paging parameters follow the existing A2A listing: `pageSize` /
`pageToken` in, `nextPageToken` out (empty string on the last
page), not a second `limit` / `cursor` vocabulary on the same
server. Bad tokens → 400 `INVALID_ARGUMENT`, as `GET /tasks` does.

### G7 — Storage: persistence and indexing

Persistence — **decided (2026-12-10)**: SQLite becomes the default
task store for every A2A server, not only with the AG-UI gate on
(#649). `UAGENT_TASK_STORE=memory` remains as an opt-out; with it,
sessions and forks are lost on restart, which the AG-UI docs should
state. Retention and cleanup of the now-persistent store are a
separate item (#648); session deletion stays out of scope here
until that lands.

(Options considered: A — keep the in-memory default and document
the SQLite requirement; B — SQLite by default only when the AG-UI
gate is on. Both were dropped in favor of a server-wide default.)

SQLite indexing for the per-context queries (history, fork, and
the existing `recent_context_tasks`):

- A (recommended): add an expression index
  `ON tasks(json_extract(input_message, '$.contextId'), created_at, id)`
  in `SQLiteTaskStore.__init__` (`CREATE INDEX IF NOT EXISTS`, so
  existing databases gain it on start). Queries must use the exact
  same expression for SQLite to pick it up.
- B: a real `context_id` column with a backfill migration — cleaner
  but a schema change for every existing database.
- C: nothing now; accept full scans until stores get large.

The list (G2) stays a full read either way; a maintained
`contexts` summary table (upserted on every create / update) would
bound it, at the cost of a second write path. Not recommended for
the first version.

## Out of scope (say so explicitly)

- Deleting, renaming or titling a session, and any retention or
  pruning of old contexts — the store has no delete today; tracked
  in #648.
- Per-user ownership (G5).
- Replaying a past run's events or tool calls (not stored).
- The SDK side: the client methods that call these endpoints live
  in the UAG SDK, not in this repository; this memo only fixes the
  server contract they target.

## Implementation sketch (after decisions)

- `task_store.py`: on the protocol + both implementations:
  `list_contexts(page_size, page_token)` (SQLite: one GROUP BY
  query; in-memory: one pass over entries; both read every row,
  see G2), a per-context page query for history and fork (ordered
  by `created_at`, `id`, SUCCEEDED only, with its own token), and
  `create_many` (G4). The G7 index in `SQLiteTaskStore.__init__`.
  Context and turn tokens are new token kinds beside the task
  token, each rejected by the others' decoders.
- `server.py`: the three routes beside the other `/agui` routes,
  same gate check (`UAGENT_A2A_AGUI_ENABLED`) and bearer auth;
  malformed paging/fork bodies → 400 like the other parsers. The
  store calls are synchronous: run them with `asyncio.to_thread`,
  as `_execute_task` does for `_context_history`.
  Fork = capture the source's SUCCEEDED records in one read (G4
  snapshot), apply `throughTurn` to that list, assign sorted fresh
  ids in source order (G4 tie order), rewrite ids / contextId /
  extras (G4), then one `create_many`.
- No event-schema change (these are plain JSON endpoints, not SSE
  events). DEVELOP.md / DEVELOP.ja.md AG-UI sections updated,
  including the in-memory caveat (G7) and the relation to
  `GET /tasks?contextId=` (G3).
- Tests: store-level (grouping, paging, both implementations,
  `create_many` all-or-nothing, the index exists on a fresh and on
  an existing database), endpoint-level (list shape incl. a
  zero-turn and an `active` session, history projection matches
  `_context_history`, empty-text turn, paging tokens and bad
  tokens → 400, fork copies + resume-on-fork replays the copied
  turns, **the source's history and turn count are unchanged after
  a fork**, copied records carry the new contextId / taskId and no
  `background_jobs`, turn order and timestamps preserved,
  **source turns sharing a `created_at` (including
  second-precision legacy records) replay in the same order from
  the fork, on both stores**,
  `throughTurn` validation, fork of unknown threadId → 404, fork
  of a zero-turn source → 400, gate off → 404).
