# xAI (Grok) server compaction — design memo (#639, part 2)

Design-first, like the task store retention memo
(`docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`). Part 1 of #639 (#659)
moved the "does this model support server compaction" decision for the
Claude and OpenAI/Azure Responses paths to llmcapa. This memo covers
the remaining part: using xAI's compaction on the Grok path.

## Decision record (2026-12-10)

The user accepted every recommendation as written: in each section
the option marked "recommended" is the decision.

- **X1**: A — `xai_sdk` `compact_context` on the existing gRPC client.
- **X2**: A — new user turn, history ≥ `UAGENT_XAI_COMPACTION_MIN_TOKENS`
  (50000), and idle ≥ `UAGENT_XAI_COMPACTION_IDLE_MIN` (10) minutes or
  about to cross the model's long-context threshold.
- **X3**: A — local auto-shrink stays as the safety net.
- **X4**: A — one compaction state table with a provider column.
- **X5**: A — drop the item when the model changes.
- **X6**: A — `UAGENT_XAI_SERVER_COMPACTION`,
  `UAGENT_XAI_COMPACTION_IDLE_MIN`, `UAGENT_XAI_COMPACTION_MIN_TOKENS`.
- **X7**: A — llmcapa only (`"on_demand"` in the model's forms).

**Implemented** in #661 (closes #639). The current behavior is
documented in `src/uagent/docs/DEVELOP.md` ("xAI (Grok) server
compaction"); this memo records the reasoning. "What exists today" and
the implementation sketch describe the code as it stood before the work
began.

Changes made during review of #661 (they refine X3 and the fallbacks):

- **Retries after a rejected item.** When a request that uses an item
  fails, the item is dropped and the rest of that user turn sends the
  full history without compacting again, so a retry cannot recreate the
  rejected item. The next user turn may compact anew.
- **Fallback path.** With the provider registry off
  (`llm_grok_round.py`), such a failure is retried once with the full
  history before the normal error handling; the registry path already
  falls back through the same retry.
- **Local auto-shrink judges the compacted request** (X3). Both the
  plain and the structured auto-shrink decide by what the request really
  sends (the history minus the prefix a usable item replaces). Only when
  that is still over the limit is the full history shrunk, as before.

## What xAI offers (checked 2026-12-10)

- **On-demand only.** xAI documents a compaction call
  (`POST /v1/responses/compact`, and the same operation over gRPC) but
  no automatic, threshold-based option like OpenAI's
  `context_management.compact_threshold`. When to compact is the
  client's decision.
- **The SDK already has it.** `xai_sdk` added context compaction in
  1.13/1.15 (sources differ); UAG requires `xai-sdk>=1.21.0`, so every
  supported install has it:
  - `client.chat.compact_context(model=..., messages=...)` returns a
    `CompactContextResponse` (`id`, `dropped_message_count`, `usage`).
  - `chat.append(compact)` clears the chat's messages and seeds them
    with the compaction item; `chat.compact()` does both in place.
  - A `compaction()` message helper builds the item as a
    `ROLE_USER` message carrying `encrypted_content`.
  So the Grok path does **not** need a second, REST transport next to
  the gRPC one.
- **The item is opaque.** `encrypted_content` must be sent back
  unchanged; it replaces the prior turns (user messages included), so
  it goes first and the new user message goes after it. Re-compacting a
  compacted conversation is allowed. One compaction pass per call. The
  conversation must still fit in the context window to be compacted.
- **The call costs tokens.** It reads the whole history once.
- **Models.** llmcapa 0.6.14 marks 8 xAI models with
  `server_compaction_forms: ["on_demand"]`: grok-4.3/4.5/4.6/4.7,
  grok-4.20-0309-reasoning / -non-reasoning,
  grok-4.20-multi-agent-0309, grok-build-0.1.
- **Pricing shape that matters for the trigger.** Cached input is
  about 1/4 of normal input (e.g. grok-4.7: 0.5 vs 2.0 USD / 1M), and
  input above `long_context_threshold_tokens` (200k) costs double. A
  compaction rewrites the prompt prefix, so it throws the cache away.
- **Open risk.** At launch, one report said access was limited to some
  integrations. The implementation must treat a refused or failed
  compaction as "carry on with the full history" (same as Claude).

## What exists today (main after #658, plus #659)

- `providers/grok_runtime.py` builds a fresh `client.chat.create(model,
  messages=...)` every round from UAG's own history
  (`build_xai_messages`); no xAI-side conversation state is kept.
- Long Grok histories are handled only by UAG's local auto-shrink
  (`_maybe_auto_shrink_messages`, summary at `UAGENT_SHRINK_MAX_TOKENS`
  by `depname`).
- The Claude path already has the same kind of feature
  (`llm_claude.py`, on-demand compaction): on a resume after
  `UAGENT_CLAUDE_COMPACTION_IDLE_MIN` (10 min) with a history of at
  least `UAGENT_CLAUDE_COMPACTION_MIN_TOKENS` (50000), it compacts the
  history (everything before the new user message), stores the block
  with a SHA-256 fingerprint of the replaced prefix in
  `claude_compaction_states`, and reapplies it while the history still
  starts with that prefix. Mid-tool-loop rounds never compact; any
  failure falls back to the full history. `UAGENT_CLAUDE_SERVER_COMPACTION=off`
  disables it.

## Decisions

### X1 — Transport

- **A (recommended)**: use `xai_sdk` (`client.chat.compact_context`)
  on the existing gRPC client. No new dependency, same auth, proxy and
  retry settings as the chat call.
- B: call `POST /v1/responses/compact` over REST. Adds a second HTTP
  client and auth path for the same thing.

### X2 — When to compact

- **A (recommended)**: same rule as Claude, plus one Grok-specific
  trigger. Compact only on a new user turn (never mid-tool-loop), when
  the history is at least `UAGENT_XAI_COMPACTION_MIN_TOKENS` (default
  50000), and either
  1. the session was idle for `UAGENT_XAI_COMPACTION_IDLE_MIN`
     (default 10) minutes — the prompt cache is likely gone, so
     compaction costs almost nothing extra; or
  2. the request would cross the model's
     `long_context_threshold_tokens` (from llmcapa; 200k for current
     models) — compacting is cheaper than paying double for every
     later round.
- B: idle trigger only (exactly the Claude rule). Simpler; long active
  sessions keep relying on local auto-shrink.
- C: every N user turns. Easy to explain but breaks the cache in active
  sessions for no reason.

### X3 — Relation to local auto-shrink

- **A (recommended)**: keep local auto-shrink as it is. Server
  compaction runs at its own, lower triggers (X2), so in practice the
  history is compacted before `UAGENT_SHRINK_MAX_TOKENS` is reached.
  Local shrink stays as the safety net (compaction refused, model
  unknown, context limit near). The two never run on the same request:
  if a compaction item is active, the local shrink sees the compacted
  request size, not the full history.
- B: skip local auto-shrink for Grok whenever compaction is supported
  (like the Responses path does). Unsafe here: xAI has no server-side
  automatic fallback, so a failed compaction would leave nothing.

### X4 — Storage

- **A (recommended)**: generalize the existing table rather than add a
  second one: a provider column on the compaction state rows
  (`claude_compaction_states` → keyed by `(session_id, provider)`, via
  a migration that keeps existing Claude rows as `claude`), storing for
  xAI `{"id", "encrypted_content", "model"}` plus the same
  `prefix_sha256` / `prefix_count` / `last_turn_at`. The item is
  rebuilt with the SDK's `compaction()` helper on each request.
- B: a separate `xai_compaction_states` table. No migration, but
  duplicates the mixin and its tests.

### X5 — Model switch within a session

- **A (recommended)**: store the model that produced the item; if the
  current model differs, drop the item and send the full history
  (as Claude does when the prefix no longer matches). An encrypted
  item is not guaranteed to be readable by another model.
- B: keep using it across Grok models. Saves a call but risks a hard
  error on the next request.

### X6 — Switches

- **A (recommended)**: `UAGENT_XAI_SERVER_COMPACTION` (default on;
  `off/0/false/no` disables), `UAGENT_XAI_COMPACTION_IDLE_MIN`,
  `UAGENT_XAI_COMPACTION_MIN_TOKENS`. Named like the Claude ones so
  each provider can be tuned alone.
- B: one shared set (`UAGENT_SERVER_COMPACTION*`) for both providers.
  Fewer variables, but changes the meaning of the existing Claude ones.

### X7 — Model support

- **A (recommended)**: llmcapa only. Compact when
  `server_compaction_forms(model, "grok")` contains `"on_demand"`; a
  model llmcapa does not know is not compacted (no name rule). Grok
  model names do not follow a stable pattern, and the cost of a wrong
  "yes" is a failed call per turn.
- B: also a name rule (e.g. `grok-4.3` and later) for models llmcapa
  does not know yet.

## Out of scope

- OpenAI-compatible xAI endpoints used through the OpenAI provider
  (they go through the Responses path from part 1).
- Showing compaction in the AG-UI/Web UI beyond the existing info line.
- Changing the Claude trigger.

## Implementation sketch (after decisions)

1. `llmcapa_util`: helper for the long-context threshold
   (`extra.long_context_threshold_tokens`), None when unknown.
2. Session store: provider column + migration (X4 A), mixin renamed to
   cover both providers; Claude callers pass `"claude"`.
3. `grok_runtime.py`: before `chat.create`, apply a stored item when
   the prefix fingerprint and model match; otherwise evaluate the X2
   trigger, call `compact_context`, store the result, and build
   `[compaction item, new user message]`. Any exception → full history.
4. Usage: fold the compaction call's usage into the turn's usage, as
   the Claude path does.
5. Tests: trigger matrix (idle / long-context / mid-loop / too small),
   prefix mismatch, model switch, failure fallback, migration of old
   Claude rows, call goes through the SDK only (no REST).
6. Docs: DEVELOP.md / DEVELOP.ja.md, `docs/ENVIRONMENT*` variables,
   CHANGELOG.
