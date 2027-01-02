# Memory and Profile

Portable `.uag` packages retain only unresolved Memory reference IDs; they do not
transfer Memory records, projections, grants, identity or ProjectContext tokens.
Import/resume uses destination authentication and policy. See
[Session Portability v1](SESSION_PORTABILITY.md).

Status: **Current runtime reference for uag v0.7.14.**

This document describes the Memory/Profile behavior users and integrators should expect today. Historical V2 design rationale lives in [the archived V2 architecture](archive/UAG_MEMORY_ARCHITECTURE_V2.md); authenticated multi-user architecture and security invariants live in `UAG_MEMORY_ARCHITECTURE_V3.md`.

For authenticated Web deployment instructions, see [Web identity and Memory](WEB_IDENTITY_MEMORY.md). For current security and rollout boundaries, see [Memory V3 security hardening](design/UAG_MEMORY_V3_SECURITY_HARDENING.md).

______________________________________________________________________

## 1. Two runtime boundaries

uag supports two related but distinct Memory modes.

| Mode | Identity boundary | Primary API / workflow | Intended use |
|---|---|---|---|
| **Local compatibility** | trusted local principal / V2 owner scope | CLI tools, local Profile, legacy `/api/memories` and `/api/profile` | CLI, GUI, trusted single-user Web |
| **Authenticated Web V3** | server-resolved `principal_id` + project/room policy | `/api/me/*`, `/api/rooms/*`, project/room membership APIs | multi-user Web deployments |

The local path remains compatible with existing installations. The authenticated Web path does not trust a browser-supplied owner and does not treat a room ID or project ID as identity.

______________________________________________________________________

## 2. Storage defaults

### Session Store

Session history uses SQLite by default for structured search, tool auditing and summaries.

```text
UAGENT_SESSION_STORE=1
UAGENT_SESSION_BACKEND=sqlite
# Unset: user state directory/sessions/sessions.sqlite3
UAGENT_SESSION_STORE_PATH=
```

The Session Store persists user/assistant/tool messages, tool-call metadata and summaries. Credentials, tokens, cookies and common API-key formats are redacted before persistence.

### Memory Store

Long-term Memory uses SQLite by default:

```text
UAGENT_MEMORY_BACKEND=sqlite
# Unset: user state directory/memory.sqlite3
UAGENT_MEMORY_DB=
```

JSONL remains a local compatibility backend, but authenticated multi-user V3 grants/audiences require SQLite. Do not use JSONL as a multi-user authorization fallback.

______________________________________________________________________

## 3. Local Long-term Memory

### Local Long-term Memory

Local Long-term Memory stores stable notes such as preferences, constraints or persistent environment facts. Typical management tools include `add_long_memory` and `get_long_memory`.

#### Agent-managed writes

The agent maintains Local Long-term Memory conversationally through four
tools: `add_long_memory`, `get_long_memory`, `update_long_memory` and
`delete_long_memory`. Notes are addressed by `memory_id` (returned by
`add_long_memory` and shown by `get_long_memory` and `:mem`). Saves go
through a checked path (`save_long_memory`): notes that look like they
contain credentials are rejected, exact duplicates are not stored twice,
and every record keeps its `source` (`tool`, `marker`, `web`, ...)
provenance. The credential screen is one shared rule, not a
memory-only list: anything the session store would mask out of a
conversation record — labelled assignments (`password:`, `token =`,
Japanese labels such as `パスワード:` and `暗証番号:`), bearer tokens,
passwords inside connection strings, bare provider key shapes — is
refused as a secret on every save path (the agent tools, the markers,
background consolidation, the Web personal-memory API, the shared
project and room shelves, and the local Web and AG-UI memory
endpoints alike), so a
credential cannot slip in by being phrased in a way only one of the
two checks recognizes. A note that merely mentions passwords or
tokens, with no value attached, still saves. Deletion is a tombstone — the record stops being used
immediately but can be restored with `:mem-restore <memory_id>` (`:mem`
lists source and id for each entry). There is no approval step.

When a fact changes, `add_long_memory` accepts a `supersedes`
argument naming the `memory_id` of the note it replaces. The new note
is saved through the same checked path and links back to the old one
(`supersedes_id`); the old record is marked `superseded` — distinct
from a tombstone, because the fact was replaced, not forgotten. A
superseded record stops being retrieved, stays listed by
`:mem-restore` (with its status) and can be restored the same way,
and background re-learning treats it like a tombstone: the retired
fact is not resurrected from old logs, while a conversational
re-statement still saves as fresh intent. Prefer superseding over
`update_long_memory` for changed facts: an in-place update erases the
old text, which would leave nothing for the forget boundary to match
against.

Retrieval is lexical, so a note written with one wording is missed
when a later conversation uses a synonym. To soften that, `add_long_memory`
accepts an optional `aliases` list: alternative phrasings of the same
fact (synonyms, abbreviations, another language) supplied by the
writer at save time. Aliases are stored on the record (capped at 8,
screened like notes) and matched alongside the note during retrieval;
the evidence shown to the model is always the note itself, never an
alias. Records without aliases behave exactly as before.

Every record also carries a last-used timestamp and a pin flag (the
foundation for the forgetting design in
`docs/unimplemented/UAG_MEMORY_FORGETTING_DESIGN.md`). The timestamp
advances when a record's evidence is actually projected to the
model — being a retrieval candidate is not a use — and editing or
restoring a record also advances it to that moment. `:mem-list`
shows it next to each entry, and also flags entries whose text looks
like it contains a secret (`may contain a secret`): records saved
before the screen was unified can still hold a credential the older,
narrower check let through, and they are not removed automatically —
the flag is how the user spots them and deletes them by hand. The pin marks a record as explicitly
important: notes saved through the `remember:` / `記憶：` markers are
pinned at save time, records saved through a marker before pins
existed are pinned once when the pin flag is first added (SQLite
backend only; JSONL records are not migrated, and they stay outside
expiry), and any
entry can be pinned or unpinned later
with `:mem-pin <index>` / `:mem-unpin <index>` (the index from
`:mem-list`). When a pinned record is replaced by a newer save that
supersedes it, the replacement inherits the pin. Pins are a user
operation only; the agent tools have no
pin argument. Last-used tracking
on projection is SQLite-backend only: with the JSONL backend,
projection never advances the timestamp (edits and restores still do).

Unpinned records that go unused for 90 days expire. The check rides
along with the background consolidation pass: a record whose
last-used timestamp is at least 90 days old is marked `expired`. It
leaves projection, search and listings at once, and each expiry is
surfaced as a one-line notice next to the save notices. Expiry is
not a tombstone: the record appears in the `:mem-restore` listing
and can be restored from there, and when the fact comes up in
conversation again it saves again instead of being refused as
forgotten — expired notes also stay out of the forget boundary, so
past-session search may still surface them (only explicitly deleted
or superseded notes are screened out). An expired record can also
be forgotten for good directly, without restoring it first: the
delete-by-id paths (`delete_long_memory`, the AG-UI DELETE route)
accept an expired record and tombstone it, and from then on it is
an explicit deletion covered by the forget boundary. Only legacy
(unscoped) records expire for now: scoped (V3 personal, project and
room) records stay out of expiry until their authors have an expiry
notice and a restore surface of their own, so a scoped record is
never retired without its author hearing about it or being able to
bring it back. (When scoped expiry lands, restoring a record will
not restore its read grants either — the author shares it again
explicitly.) The 90 days count from when expiry measurement started
for the database (recorded in the store; if a migrated database has
no start recorded, the first expiry pass records one instead of
counting from the migrated timestamps), so records that predate
last-used tracking are not expired in a batch on upgrade. If the
previous expiry check itself ran 30 days or more ago (or never
ran, counting from when measurement started) — the app unused for
months, or a stretch with projection and consolidation both
stopped or on the JSONL backend — measurement restarts at the
returning check instead of expiring everything at once: time with
no chance to be used is not counted as unused. (The restart
threshold is 30 days, not 90: with a 90-day threshold an 89-day
absence would retire almost everything while a 90-day absence
retired nothing. The 90-day expiry window itself is unchanged.)
The id an expired record is deleted by is shown in the
`:mem-restore` listing. The JSONL backend
never expires records: projection does not advance its timestamps
there, so daily used records would go stale on paper. Expiry also
pauses while projection is disabled
(`UAGENT_MEMORY_PROJECTION=0`), for the same reason, and the
measurement clock restarts so the unrecorded period is not counted
later. Opt out of expiry alone with `UAGENT_MEMORY_EXPIRY=0`.
Opt out of the duplicate cleanup alone with `UAGENT_MEMORY_DEDUP=0`.

The duplicate cleanup rides along with the same consolidation
pass. It looks for records that state the same fact in different
words — or an old wording of a fact that has since changed —
among legacy (unscoped) records in the same scope, and asks the
model to judge each candidate pair. Pairs the model calls the
same fact, or an updated wording, are merged: one record stays,
the other becomes `superseded` and its aliases move to the record
that stays, so the old phrasings keep finding it. Pairs the model
calls different facts, or cannot tell apart, are both kept, and a
pinned record is never retired in favour of an unpinned one. Each
merge is announced with one notice line, like an expiry, and a
merged record can be brought back from the `:mem-restore`
listing; a restored record is not merged again while its text is
unchanged. Scoped records are left out for now, under the same
condition as expiry. Opt out of the duplicate cleanup alone with
`UAGENT_MEMORY_DEDUP=0`.

When long-term memory does not cover something the user says was
discussed before, the `search_past_sessions` tool is the on-demand
fallback: it searches stored session logs (the same FTS/LIKE search
behind `:sessions search`) and returns short user/assistant excerpts
grouped by session. It never runs as part of the per-turn projection,
so raw logs stay out of ordinary recall. Three fences apply: the
active session and sub-agent sessions are excluded; the tool is
limited to the local identity, because one session store holds every
principal's sessions on Web hosts; and every excerpt is screened
against the forget boundary — a message that restates a tombstoned or
superseded note's text is withheld (notes that normalize to fewer
than four characters are exempt; substring matching on them would
withhold unrelated messages wholesale). The screening is string matching,
so a forgotten fact paraphrased in an old log can still surface; that
is the same limit as the boundary itself. Found excerpts are not
saved back into long-term memory.

For Japanese, Chinese, Thai and Korean, that session search also
matches extracted words: when a message is stored, the session store
indexes its nouns and verbs in base form (Janome, jieba, pythainlp
and Kiwi respectively, used only when already installed; a background
backfill covers older messages once an analyzer is available),
and queries are matched against those words as well as the raw text,
so inflected forms are found. Indexing never blocks message writes,
and `UAGENT_SESSION_TERMS=0` turns the word index off.

Messages starting with `remember:` or `記憶：` are the fallback for
models that do not call the tools reliably: the session store saves the
marked note immediately when the message is written, keyed by a
content-derived `source_id`, so history rewrites cannot duplicate it
or resurrect it after it was forgotten. A marker written again as a
new message after its note was forgotten — or replaced by a
correction — is fresh intent, not a rewrite: it saves again as a new
record (the retired record keeps the `source_id`, so replays of the
old message still stop at it). The record that replaced it stays
active; sorting out the contradiction is left to `supersedes_id`.
When a fresh marker save is refused — already saved, looking like a
secret, too long — a one-line notice says why, instead of the save
failing silently. A plain-language request at the
very start of a message counts as a marker too: an imperative
"remember" phrase followed by a separator (`、`, `,`, `:`, `：` or a
space), such as `覚えておいて、…`, `覚えて：…` or `remember that …`.
Questions do not match (`覚えてる？` has no separator, and a note ending
in `?` or `？` is not saved), and a bare `please remember:` is not a
marker. The phrases are matched in English and Japanese whatever the
UI locale. For other languages, and for requests that do not match
the marker forms, the agent is instructed in every UI language: a
one-line instruction in the system prompt (present from the first
turn, and omitted when `UAGENT_MEMORY_TOOL_SAVE=0`) says to save an
explicitly requested memory in the same turn with `add_long_memory`,
and the tool description adds the details — resolve references such
as "this" or "both" into a standalone sentence, ask the user when
the content cannot be pinned down, and never save secrets even when
asked. Records saved this way
are ordinary tool saves (not pinned); use a marker or `:mem-pin` for
a save that must never expire. The
former
`:sessions candidates` / `:sessions approve` flow no longer exists.
Marker saves under the local identity land in the legacy unscoped
store. Non-local Web turns are fenced off from that store just like
the legacy memory API; an authenticated principal in a private Web
session instead saves the marked note into their own scoped personal
memory (the scoped store forgets by hard deletion, so a marker
written again as a new message after a scoped forget saves again, as
in the scoped Web API itself; history rewrites never re-fire scoped
saves). Room turns have no personal store and save nothing.

#### Background consolidation and the forget boundary

A background pass (same shape as profile learning) re-reads the
conversation when history is compressed, extracts durable facts,
decisions and commitments the conversational saves missed, and stores
them through the same checked path with `source="consolidation"`. It
runs only under the local identity, and the notes it saved are
announced once, with their text, with the next session's memory
notices.

So that ordinary sessions — too short to ever compress — are covered
too, the same pass also runs at conversation boundaries. When a run
completes, a pass extracts from just the span since the session's
watermark, so short exchanges are picked up while they are fresh
without re-reading the whole conversation each time; and when a turn
starts after an idle gap (10 minutes by default,
`UAGENT_MEMORY_IDLE_GAP_MIN`), the previous span is closed the same
way first, which also retries spans whose completion pass never
ran. The same pass also runs when a session ends. Switching sessions
(`:load`, `:sessions load`, loading a log file) consolidates the
outgoing conversation before it is replaced, and when a session store
attaches at startup, the newest previous session in the same project
is caught up once from its stored messages (which also covers
sessions that ended with the process). Only local sessions qualify:
sessions bound to a Web principal or a room belong to that identity
and are never read into the local memory, and candidates are
filtered by the current session's stored workspace project, not by
the memory-project override that only names where notes are saved.
A startup that finds only sessions with too few turns, or sessions
already consolidated, keeps looking at older rows for the newest
one that still needs a pass, so a failed conversation is not hidden
behind newer trivial sessions forever.
A log-file session with no SQLite store is identified by the
process log session id instead. Session-end passes need at
least one user turn, and a per-session watermark in the state file
records how many messages a completed pass already covered, together
with a fingerprint of the last message. An unchanged session never
costs a second provider call — a compression-triggered pass records
the same watermark, so ending the session right after compression
does not extract the same content again — a pass that failed or was
interrupted leaves the session eligible for a later retry (including
when the extraction worked but the memory backend failed to store the
notes, or the extraction response itself was unusable), a history that shrank
through compression cannot hide new turns behind an old count, and a
session that resumes and grows past the watermark is consolidated
again. While a pass is still running, a newer snapshot offered for
the same session is kept, together with the memory project it was
offered under, and consolidated right after it finishes,
so turns added in the meantime are not lost.

Forgotten content must not come back through re-learning. Background
saves (consolidation) whose text matches a tombstone in the same
scope are refused, profile learning drops extracted preferences
and constraints that match a forgotten note, and marker replays from
history rewrites get the same content check — a re-scanned marker is
not fresh intent, and it may never have left provenance of its own on
the record (for example when it was only a duplicate of a
consolidation save). A note re-stated in conversation and saved by
the agent tools is fresh intent and is allowed. The same holds for a
marker re-stated as a new message: it saves again as a new record
even when the forgotten record carries the marker's own `source_id`;
the tombstone is left in place, so replays of the old statement and
background re-learning stay blocked. Tombstones are kept for as long as the memory store itself
is kept — the same horizon over which the session logs they guard
against remain re-readable.

Opt out per feature: `UAGENT_MEMORY_TOOL_SAVE=0` unregisters the three
write tools, `UAGENT_MEMORY_MARKER=0` disables the marker fallback,
`UAGENT_MEMORY_CONSOLIDATION=0` disables the background consolidation
pass, `UAGENT_MEMORY_EXPIRY=0` disables the 90-day expiry that rides
along with it, `UAGENT_MEMORY_DEDUP=0` disables the duplicate cleanup
that rides along with it, and `UAGENT_MEMORY=0` disables all of them. Opting out stops
future writes only; already-saved notes remain until deleted.

Local V2 scope defaults are:

```env
UAGENT_MEMORY_PROJECTION=1
UAGENT_MEMORY_STRICT_SCOPE=0
UAGENT_MEMORY_OWNER=
UAGENT_MEMORY_PROJECT=
```

`UAGENT_MEMORY_OWNER` is optional in local mode. When unset, the V2 compatibility path resolves the local owner from the current OS login. Strict Scope rejects records whose project boundary cannot be verified.

### Shared Memory compatibility store (removed)

The file-based Shared Memory store (`UAGENT_SHARED_MEMORY_FILE`, the
`add_shared_memory` / `get_shared_memory` tools and the `:shared-mem`
command handlers) has been removed. It had no checked save path, no deletion
semantics and no authorization model. Sharing between users is
covered by the scoped store instead: per-user read grants and Room
Memory (see the shared-references API below).

______________________________________________________________________

## 4. Turn-local retrieval and projection

Memory retrieval is deterministic and tokenizer-free by default. It prefers:

1. normalized exact/phrase matches;
1. word-like token matching where reliable boundaries exist;
1. script-aware character n-gram fallback where whitespace is not a dependable word boundary;
1. candidate-relative ranking to suppress weak boilerplate matches.

Regression coverage includes English and languages that benefit from script-aware fallback, including Japanese, Chinese and Thai.

Relevant Profile guidance and Memory evidence are projected into provider-facing context for one user turn. Projection content is not appended to durable user/assistant history.

The provider-facing order is conceptually:

1. Base System / Safety / Policy
1. Applicable User Guidance
1. authorized Memory Evidence
1. working conversation context
1. current user request

`UAGENT_MEMORY_PROJECTION=0` disables the turn projection compatibility path. By default the project is a ranking tag, not a boundary: records saved under another project, and records with no project metadata, still project (current-project records first), while a different owner never projects. `UAGENT_MEMORY_STRICT_SCOPE=1` opts back into the former strict behavior, excluding records whose project differs or is unknown.

______________________________________________________________________

## 5. Authenticated Web Memory V3

Set an explicit identity mode for Web deployments. OIDC is the built-in browser sign-in path:

```env
UAGENT_IDENTITY_MODE=oidc
UAGENT_OIDC_ISSUER=https://idp.example.com/...
UAGENT_OIDC_CLIENT_ID=your-client-id
UAGENT_OIDC_REDIRECT_URI=https://uag.example.com/auth/oidc/callback
UAGENT_MEMORY_BACKEND=sqlite
```

The server resolves an authenticated `principal_id`. Browser/model payloads cannot select the Memory owner.

### Personal Memory

```text
GET    /api/me/memories
POST   /api/me/memories
PUT    /api/me/memories/{memory_id}
DELETE /api/me/memories/{memory_id}
```

Personal writes derive `owner_id` and personal audience from the current principal. Updates use stable `memory_id` plus `expected_revision`.

### Direct read-only sharing

An owner can grant another principal read access to one confirmed revision:

```text
GET    /api/me/memories/{memory_id}/grants
POST   /api/me/memories/{memory_id}/grants
DELETE /api/me/memories/{memory_id}/grants/{grant_id}
```

Recipients read shared references through:

```text
GET /api/me/shared-memories
GET /api/me/shared-memories/{memory_id}
```

A grant does not confer edit/delete/reshare ownership. Updating a source Memory invalidates grants to the old revision for the new content; forgetting it removes the source and its grants.

### Room Memory

```text
GET    /api/rooms/{room_id}/memories
POST   /api/rooms/{room_id}/memories
PUT    /api/rooms/{room_id}/memories/{memory_id}
DELETE /api/rooms/{room_id}/memories/{memory_id}
```

Room Memory requires authorized project access, a persisted room-to-project binding and Room policy permission. Knowing `room_id` is not authorization.

Personal Memory is never automatically promoted into Room Memory.

______________________________________________________________________

## 6. Project and Room authorization

Authenticated multi-user Memory is bounded by project policy before record relevance is evaluated.

A fixed single-project deployment may set:

```env
UAGENT_MEMORY_PROJECT=my-project
```

An OIDC or authenticated non-OIDC multi-project session may select an already-authorized project through:

```text
POST /api/project-context
```

The selected ProjectContext is stored server-side and bound to principal, authentication configuration and expiry. The client `project_id` acts only as a selector that must match the server-bound context and current membership policy.

Project administration endpoints include:

```text
GET    /api/projects/{project_id}/members
PUT    /api/projects/{project_id}/members/{principal_id}
DELETE /api/projects/{project_id}/members/{principal_id}
PUT    /api/projects/{project_id}/rooms/{room_id}
```

Room membership endpoints include:

```text
GET    /api/rooms/{room_id}/members
PUT    /api/rooms/{room_id}/members/{principal_id}
DELETE /api/rooms/{room_id}/members/{principal_id}
```

______________________________________________________________________

## 7. User Profile

### Local Profile

The local compatibility Profile stores environment, preferences and constraints. Typical commands are `:profile`, `:profile-fromlog` and `:profile-clear`.

### Authenticated principal Profile

Authenticated Web users have principal-keyed Profile files and APIs:

```text
GET /api/me/profile
PUT /api/me/profile
```

The runtime hashes the stable principal ID into the per-user Profile path instead of using display name/email as the storage key.

Shared evidence from another principal remains attributed Memory evidence. It is not automatically promoted into the recipient's preferences or constraints.

The legacy `/api/profile` endpoint is restricted to local identity mode.

______________________________________________________________________

## 8. Snapshot invalidation and revocation

Authenticated projection snapshots bind identity and access state, including principal/project/room and Memory access generation.

Memory writes, grant changes and relevant authorization changes cause stale projection state to be rejected. The provider/tool continuation path checks whether the snapshot remains current instead of blindly reusing a snapshot created before revocation.

This does not retroactively erase information that was already shown/exported or already sent to an external provider. Revocation controls subsequent authorized use and reuse.

______________________________________________________________________

## 9. Directory groups

Verified directory group claims and Graph-resolved Entra group-overage IDs may feed Project/Room policy, but groups are authorization inputs, never Personal Memory ownership keys.

Entra OIDC group overage is resolved at login through Microsoft Graph when `UAGENT_OIDC_GRAPH_SCOPE` includes `GroupMember.Read.All` and tenant consent is granted. `UAGENT_DIRECTORY_GROUP_POLICY` maps resolved group IDs to project/room roles; it remains policy configuration, not a directory client or session-time membership refresh mechanism.

______________________________________________________________________

## 10. Legacy Web APIs

These compatibility endpoints remain available only when the request resolves to local identity:

```text
/api/memories
/api/profile
```

Authenticated multi-user Web clients should use `/api/me/*` and `/api/rooms/*`. The legacy endpoints are intentionally not an alternate way to select another user's owner.

______________________________________________________________________

## 11. Security constraints

- Never store passwords, API keys, access tokens, ID tokens or cookies in Memory/Profile.
- Never derive authenticated ownership from email, UPN, display name, room ID or browser-provided owner fields.
- Multi-user Memory requires SQLite and server-controlled identity/project/room policy.
- Direct read grants are read-only and revision-bound.
- Shared evidence must not silently become the recipient's Profile guidance.
- Identity resolution failures in non-local modes must fail closed rather than silently falling back to `local`.

______________________________________________________________________

## 12. Current limitations at main `68083fb3`

Core V3 authorization and Memory boundaries are implemented, but deployment rollout is not complete:

- OIDC sessions are process-local; restart signs users out and multi-instance/HA needs a durable session design.
- Non-OIDC users can select a membership-approved project through server-side ProjectContext. Automatic default-project derivation from a trusted deployment workspace remains deployment work.
- Entra overage resolves at login through Microsoft Graph with the configured delegated scope and consent. Session-time membership refresh/revocation and non-Entra directory APIs remain future work. Graph response bytes are bounded while streaming, redirects are disabled, and unsafe pagination or limit violations fail closed.
- Private Web rooms now have configurable idle expiry, protect active connections/runs and pending `human_ask`, and clean expired room bindings, room-scoped Memory, and associated session history. Legacy rooms receive a fresh reconnect grace period during upgrade.
- Trusted Proxy/OAuth/Windows AD/External modes require deployment-specific verified adapters/trust boundaries where applicable.
- Multi-user/shared-room default rollout should follow the V3 isolation/revocation evaluation gates.

The request-boundary Web Memory store cleanup is implemented; it is separate from private-room/session retention. See [Web identity and Memory](WEB_IDENTITY_MEMORY.md) and [Memory V3 security hardening](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) for details.
