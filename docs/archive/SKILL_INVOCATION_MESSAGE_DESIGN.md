# Explicit skill invocation as a user message — design memo

Design-first, like `docs/archive/XAI_SERVER_COMPACTION_DESIGN.md`. Issue #665.

**Implemented** (closes #665). Current behavior: `src/uagent/docs/DEVELOP.md`
3.7. Differences from the sketch below, decided while implementing:

- The record key is `_uagent_skill` (not `uag_skill`): `_uagent_*` keys are
  already stripped before every provider call by
  `project_messages_for_provider`, so no new stripping point was needed.
  `normalize_message_from_log` keeps it on reload.
- `finish_skill` runs inside a tool call, where no message may be inserted
  before the tool result; it states in its result that the skill is
  finished instead of appending a note (S5). `:skills clear` appends the
  note.
- Provider-bound copies carry no record, so the Claude/xAI compaction
  paths recognize an active skill message by its text, which skill
  history keeps per active record (S4).
- `:skills apm use` was left out at first and then aligned in a follow-up: it
  follows `UAGENT_SKILL_INJECTION` the same way.

## Decision record

Settled when the memo was requested (2026-12-11):

- An explicit `:skills` invocation puts the skill body into the
  conversation **as a user message at the current position** by default.
- Today's behavior (a `[SKILL]` system message inserted at the end of
  the leading system block) stays available, but only **as an opt-in**.

The remaining decisions were settled the same day: every option marked
"recommended" below is the decision (S1–S7 = A).

## Problem

`:skills` (CLI/GUI/Web; `util_cmd_session._handle_cmd_skills`) applies a
selected skill by inserting a `role: system` message
(`[SKILL] name=… path=… allowed-tools=… hooks_sha256=… seq=…` + the
SKILL.md body + execution instructions) with
`_insert_cwd_system_message`, i.e. **at the end of the leading system
block, before the whole conversation so far**, and then runs the LLM
(`CommandResult(run_llm=True)`).

That has three costs:

- **Prompt cache.** The request prefix changes, so the next round
  re-sends the whole history without cache discount (Grok: the system
  messages are both `instructions` and leading messages; OpenAI/Azure:
  UAG also clears `previous_response_id`; Claude: all system messages
  are folded into the `system` parameter, so any system change already
  invalidates the cache).
- **Authority and provenance.** The user asked for the skill in this
  turn, but the model sees it as a top-level system instruction that
  outranks the rest of the session for as long as it stays active.
- **Shape of the turn.** The command is a user request ("run this
  skill"), yet the round it starts has no user message for it.

The common pattern in other agents is to put an explicitly invoked
skill (or slash command) into the conversation as the user's message
for that turn. A skill the model loads itself (`skills_load` called by
the LLM) is already a tool result at the tail and is out of scope.

## What depends on `[SKILL]` being a leading system message

- **Local auto-shrink keeps only the leading system messages**
  (`core_impl/history.py`: `shrink_messages`,
  `compress_history_with_llm`). The skill survives shrinking *because*
  it sits in that block; anywhere else it would be summarized.
- **Server compaction** (Claude on-demand, xAI on-demand; #661) never
  compacts the leading system messages for the same reason. A user
  message would be folded into the opaque compaction item.
- **Active-skill bookkeeping reads system messages with the `[SKILL]`
  prefix** (`util_message.py`, `util_cmd_session.py`,
  `tools/skill_history.py`, 10 call sites): `:skills active`,
  `:skills clear` (`_clear_skill_messages`), the duplicate check
  (`_has_active_skill_path`), and
  `reconcile_active_skills_from_messages`, which rebuilds pins and hooks
  in Web worker processes from the history (digest and `seq` checks).
- **Reloading a log keeps `[SKILL]`/`[HOOK]` system messages**
  (`core_impl/history.py` `load_conversation_from_log`,
  `core_impl/logs.py` cleanup) and puts them right after the current
  system prompt.
- `runtime/memory_history_boundary.py` treats `[SKILL] ` as a durable
  runtime prefix (kept out of derived-memory filtering).

Any change has to keep these working for both the new form and the
opt-in system form, and for histories written before the change.

## Decisions

### S1 — Content and shape of the user message

- **A (recommended)**: one user message appended at the end of the
  history, carrying a short framing line ("The user invoked the skill
  `<name>` (`<path>`). Follow it for this request.") followed by the
  SKILL.md body and the existing execution instructions (including the
  `finish_skill` hint). The machine-readable header is not in the text
  (see S2).
- B: keep the `[SKILL] name=…` header line in the user text as well.
  Simple to parse, but the model reads bookkeeping fields.

### S2 — Where the activation record lives

The record (name, path, allowed-tools, hooks digest, seq) must travel
with the history (Web workers rebuild from it) and survive log reload.

- **A (recommended)**: a metadata field on the user message, e.g.
  `"uag_skill": {"name", "path", "allowed_tools", "hooks_sha256",
  "seq", "active": true}`, never sent to providers (stripped by the
  shared request builders) and kept by log normalization. Reconcile,
  `:skills active/clear` and the duplicate check read it.
- B: a short `[SKILL] …` system marker in the leading block next to
  the user-message body. Keeps today's readers, but every activation
  still changes the system prefix, which is what this change avoids.
- C: the session store only. Does not reach histories that are not
  backed by a session store (CLI without one, imported logs).

### S3 — Local auto-shrink

- **A (recommended)**: messages with an active `uag_skill` record are
  kept verbatim by `shrink_messages` / `compress_history_with_llm` and
  the structured projection, in their original order after the summary
  (the same treatment the leading system block gets today). A finished
  skill's message is summarized like any other.
- B: let them be summarized. The skill's instructions would be lost
  after the first shrink.

### S4 — Server compaction (Claude / xAI)

- **A (recommended)**: when a compaction item covers an active skill
  message, re-send that message verbatim right after the item on each
  request that uses the item (the compaction input still contains it,
  so the item's summary stays consistent). Cost: the skill body is sent
  uncompacted while the skill is active, which is what it costs today.
- B: accept that the body is compacted with the rest. Cheaper, but the
  instructions become a provider-written summary.

### S5 — Finishing and clearing

Deleting a past user message rewrites the history: it breaks the
prompt cache and invalidates any compaction item (prefix mismatch).

- **A (recommended)**: `finish_skill` and `:skills clear` set
  `uag_skill.active = false` (pins and hooks released as today) and
  append one short user-turn note ("The skill `<name>` is finished;
  stop following it.") instead of deleting. The body stays in the
  history and is summarized normally by later shrinking.
- B: delete the message as today.

### S6 — The opt-in system mode

- **A (recommended)**: `UAGENT_SKILL_INJECTION=system` (default `user`)
  selects today's behavior for every entry point (CLI/GUI/Web/A2A share
  the handler). In `system` mode nothing changes from today.
- B: A plus a one-off form (`:skills --system <n>`).
- C: a CLI option (`--skill-injection`) per entry point. AGENTS.md
  prefers CLI options, but this is a session-wide mode like the other
  `UAGENT_*` switches and has to behave the same in Web/A2A workers.

### S7 — Existing histories and mode switches

- **A (recommended)**: readers accept both forms forever. A `[SKILL]`
  system message (old history, or `system` mode) and a user message
  with `uag_skill` are both active-skill records; `:skills clear`
  handles each in its own way (system form: delete as today). Switching
  the mode mid-session affects only new activations.
- B: migrate old histories on load. Rewrites history for no gain.

## Out of scope

- `skills_load` called by the LLM itself (already a tool result).
- Object skills (`skill_object_*`).
- Arguments to `:skills <n>` (extra request text after the number). Later added for the name forms only (#734): `:skills <name> <request>` and `:<name> <request>` append the request as a separate user message after the activation; `:skills <n>` still takes no request.
- The `skills_read_file` guidance and partial reads noted in the same
  review (separate change).

## Implementation sketch (after decisions)

1. `util_message`: build the user-form message and its `uag_skill`
   record; keep `_format_skill_system_content` for `system` mode.
2. `util_cmd_session._handle_cmd_skills`: choose the form by
   `UAGENT_SKILL_INJECTION`; user form appends instead of
   `_insert_cwd_system_message` and no longer clears the Responses
   continuation or the Gemini cache (the prefix is unchanged).
3. Request builders: strip `uag_skill` before any provider call; log
   normalization keeps it.
4. `skill_history`: reconcile / active / clear / duplicate check read
   both forms; finish and clear mark the user form inactive and append
   the note (S5).
5. Shrink (S3) and server compaction (S4) keep active skill messages.
6. Tests: both modes through `:skills`; Web reconcile from a user-form
   history; log reload; shrink keeps an active skill and summarizes a
   finished one; xAI/Claude compaction re-sends it; old system-form
   histories still activate and clear; provider payloads never contain
   `uag_skill`.
7. Docs: DEVELOP.md / DEVELOP.ja.md, the skills docs, CHANGELOG.
