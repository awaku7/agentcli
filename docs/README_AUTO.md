# :auto — Automated multi-round execution command

`:auto` makes uag **repeat a task across multiple LLM rounds**.
Use it for long-running analysis, editing, research, or any task that needs more than a single message.

______________________________________________________________________

## Optional dependency installation policy

When a feature is first used, uagent may install a declared optional dependency. Control this behavior with `UAGENT_AUTO_INSTALL`:

- `allow` (default): install an allow-listed optional dependency automatically.
- `prompt`: ask only in an interactive TTY; non-interactive A2A, Web, and CI runs do not install.
- `off`: never invoke pip; the error includes the package name so it can be installed manually.

Only packages registered by uagent are eligible. Unknown package names are rejected without invoking pip.

The same policy keeps installed dependencies at the minimum versions uag declares (`pyproject.toml`): when a feature or provider uses a package that is older than that minimum, uagent upgrades it; a newer version than uag's upper bound is left as is.

## Basic usage

```
:auto <goal> [--max-rounds N|INFINITE]
:auto <goal> --infinite
:auto INFINITE <goal>
```

Examples:

```
:auto translate README.md to Japanese
:auto analyze the project codebase and produce a summary
:auto investigate the bug and fix it --max-rounds 20
```

______________________________________________________________________

## What happens

When `:auto` runs, it starts the following loop:

```
Round 1: LLM executes toward the goal → LLM responds / runs tools
         ↓
        Reviewer asks "goal achieved?"
         ↓ "not yet" → continue

Round 2: "Continue" → LLM runs → reviewer judges
         ↓ "not yet"

Round 3: ... (repeat)
```

Each round has two steps:

| Step | Role |
|---|---|
| **Step A** (main query) | LLM continues working toward the goal |
| **Step B** (reviewer judgment) | A separate LLM call decides "COMPLETE or CONTINUE?" |

## Termination semantics (current implementation)

The initial user goal is executed once by the normal generation path before `_run_auto_pilot_loop()` starts. The first operation inside the loop is the reviewer judgment for that initial result; no follow-up LLM round is run if the reviewer returns `COMPLETE`.

### Optional Decision Provider reviewer

When `UAGENT_PROVIDER=openai` and neither `--decision-provider` nor
`UAGENT_DECISION_PROVIDER` is set, UAG uses OpenAI Decisions with the default
model `gpt-6-luna` for auto-pilot review. Set `UAGENT_DECISION_PROVIDER=none`
or pass `--decision-provider none` to keep the existing LLM reviewer. For other
main LLM providers, the default remains `none`.

When `UAGENT_DECISION_PROVIDER=cloudflare`, `typesafe`, `openrouter`, `openai`, or
`laya` or `vllm` is explicitly selected, Step B first asks that Decision Provider for a typed
completion review.
Cloudflare Clef, TypeSafe/Jev, and OpenRouter/Jev use two boolean/noul questions;
OpenAI Decisions and vLLM use two predicate questions in one request:
`goal_satisfied` and `material_work_remaining`. UAG returns `COMPLETE` only for
true/false. Laya retains its `COMPLETE` / `CONTINUE` choice. Completion regex and
sentinel mode still take precedence. If the
Decision Provider cannot initialize, lacks the required question capability, raises during
the decision, or returns an invalid answer, auto-pilot falls back to the existing
LLM reviewer. `UAGENT_AP_*` therefore remains useful as the fallback reviewer
configuration.

`uag_setup` can configure `none`, `cloudflare`, `vllm`, `typesafe`, `openrouter`,
`openai`, or `laya` and emits the matching `UAGENT_DECISION_*` settings. For Cloudflare, setup asks
for the account ID and API token; the model defaults to `@cf/cloudflare/clef` and can be
changed to `@cf/cloudflare/clef-flash` or `@cf/cloudflare/clef-omni`. For a vLLM Decisions endpoint, configure `UAGENT_DECISION_VLLM_DEPNAME` and `UAGENT_DECISION_VLLM_BASE_URL`; the decision API key is optional. When Laya is selected, setup also tries
to install the optional `laya` runtime through the shared
`UAGENT_AUTO_INSTALL=allow|prompt|off` policy. The model itself is still loaded
only on first inference. If the runtime remains unavailable, UAG retries on
first use before falling back to the LLM reviewer.

For a vLLM server exposing a Clef model such as `clef:27b`, set
`UAGENT_PROVIDER=vllm` and `UAGENT_VLLM_BASE_URL` to its `/v1` base URL. Then
`UAGENT_DECISION_OPENAI_DEPNAME=clef:27b` is sufficient for UAG to infer the
OpenAI Decisions adapter; `UAGENT_DECISION_PROVIDER` can be omitted. The adapter
inherits the vLLM base URL. Set `UAGENT_DECISION_OPENAI_BASE_URL` only when the
decision endpoint differs. Custom endpoints may omit authentication; unrelated
stored/global OpenAI keys are not forwarded unless the decision-specific key is set.

Decision Provider state is bounded to the recent conversation/tool summaries
and secret-masked before use. Provider confidence is diagnostic only; no
confidence threshold controls auto-pilot completion.

Laya uses an additional order-consistency guard for the binary choice. UAG asks
the same semantic question twice, once as `COMPLETE / CONTINUE` and once with
the choice order reversed. The Laya result is used only when both calls select
the same semantic answer. An order-dependent disagreement falls back to the
existing LLM reviewer. TypeSafe/Jev, OpenRouter Decisions, and OpenAI Decisions
remain single-call reviewers.

### Observed first-review completion (2026-10-03)

A user-reported CLI run with main model `openai / gpt-6-luna` and OpenRouter/Jev
answered both today's weather and the weather on the same date last year, then
completed on the first decision review:

```text
[INFO] Decision Provider = openrouter; model = ~typesafe/jev-latest
agentcli> :auto 今日の天気と去年の今日の天気を調べる
[AUTO] Started. Goal: 今日の天気と去年の今日の天気を調べる
[AUTO] Max rounds: 10
[Answer includes weather for 2026-10-03 and 2025-10-03.]
[AUTO:judge:decision] provider=openrouter model=typesafe/jev-1.13-20260917 judgment=COMPLETE confidence=0.7100 latency_ms=1531.3
[AUTO] Review/analysis completed.
```

The answer placeholder above summarizes the weather response; the decision log
is copied from the reported run. No follow-up work round was needed. A limit of
10 is a maximum, not a requirement to run 10 rounds; it is not sent in decision
state. The startup banner shows the configured model alias, while the decision
log shows the model returned by the provider. Both the label and banner format
are localized in all 38 shipped languages. Confidence and latency are observed
diagnostics for this one run, not a completion threshold or a performance guarantee.

### Comparing the three judgment strategies

When OpenTelemetry is enabled, Auto Pilot records metadata-only observability for
the three judgment strategies:

- `llm_reviewer`: the existing extra LLM reviewer call;
- `decision_provider`: Cloudflare Clef, vLLM Clef, TypeSafe/Jev, OpenRouter Decisions/Jev, or Laya;
- `sentinel`: the main LLM's `AUTO_COMPLETE / AUTO_CONTINUE` marker, with no
  extra judgment call.

The `uag.auto.judgment` event records the judgment source, answer, round,
fallback state, provider/model, latency, and confidence when available. Failed
Decision Provider attempts are recorded separately from the authoritative
fallback LLM judgment. No goal, prompt, conversation body, tool body, or reviewer
response text is exported.

Metrics include `uag.auto.judgment.attempts`, `uag.auto.judgments`,
`uag.auto.judgment.failures`, `uag.auto.judgment.latency_ms`,
`uag.auto.runs`, and `uag.auto.followup_rounds`. The terminal
`uag.auto.run.finished` event also records the reason and whether the
max-round limit was reached.

A reviewer result is interpreted as follows:

- `CONTINUE` takes precedence over `COMPLETE` when both words appear.
- `NOT COMPLETE` is treated as `CONTINUE`.
- An explicit `COMPLETE` (without a continuing decision) stops auto-pilot.
- Missing or unrecognized decision text is treated conservatively as `CONTINUE`.
- Reviewer-call errors also fall back to `CONTINUE`.

When `UAGENT_AUTO_SENTINEL=1` is enabled, the final sentinel line is matched
case-insensitively with surrounding whitespace ignored. The angle brackets are
optional (`<AUTO_COMPLETE>` and `Auto_complete` are both accepted), but extra
text is not; a missing or malformed marker still stops safely.

The `--max-rounds N` counter applies to follow-up Step A LLM rounds. It is incremented after a reviewer returns `CONTINUE` and checked before the follow-up runs. With the default `N=10`, the initial execution is followed by at most 10 additional Step A rounds, each followed by reviewer judgment. `--infinite` or `--max-rounds INFINITE` removes this limit; reviewer completion or an explicit stop is still required.

Auto-pilot also stops when:

- the user presses F12 or runs `:auto off`; F12 also interrupts the current LLM round;
- a controller clears the active flag (for example, the GUI stop button); or
- an exception exits the loop. The active flag is cleared in `finally` so auto-pilot is not left latched.

F12 stops the current LLM response and, when Auto-Pilot is active, requests Auto-Pilot termination as well. There is currently no automatic stop based on unchanged output, successful tests, completed file changes, elapsed time, or tool completion; those outcomes must be reflected in the reviewer decision or bounded by `--max-rounds`.

______________________________________________________________________

## How to stop

There are three ways to stop `:auto`:

| Method | Description |
|---|---|
| **F12 key** | Interrupts the current response and requests Auto-pilot stop |
| **Reviewer says `COMPLETE`** | Auto-pilot stops when the goal is deemed achieved |
| **`--max-rounds N` reached** | Default is 10; change with `--max-rounds` |

Use `:auto off` to cancel before it starts. While it is running, press **F12** to interrupt the current LLM response and stop Auto-pilot.

______________________________________________________________________

## Options

| Option | Default | Description |
|---|---|---|
| `--max-rounds N` | `10` | Maximum number of rounds. Use e.g. `--max-rounds 30` for complex tasks |
| `--max-rounds INFINITE` / `--infinite` | unlimited | Continue until the reviewer returns `COMPLETE` or the user stops it |

______________________________________________________________________

## Separate LLM for reviewer (optional)

By default, the reviewer (Step B) uses the **same provider and model** as the main query (Step A).
You can specify a **different LLM** for the reviewer via environment variables with the `UAGENT_AP_` prefix.

Example: main = Claude, reviewer = OpenAI GPT-4o-mini

```bash
set UAGENT_PROVIDER=claude
set UAGENT_CLAUDE_API_KEY=sk-ant-...
set UAGENT_AP_PROVIDER=openai
set UAGENT_AP_OPENAI_API_KEY=sk-...
set UAGENT_AP_OPENAI_DEPNAME=gpt-4o-mini
```

Example: main = GPT-4o, reviewer = Gemini Flash (cheaper)

```bash
set UAGENT_PROVIDER=openai
set UAGENT_OPENAI_API_KEY=sk-...
set UAGENT_AP_PROVIDER=gemini
set UAGENT_AP_GEMINI_API_KEY=AIza...
set UAGENT_AP_GEMINI_DEPNAME=gemini-2.0-flash
```

How it works:

- Set `UAGENT_AP_PROVIDER` to the desired reviewer provider.
- Any `UAGENT_AP_*` variable is mapped to `UAGENT_*` (without `AP_`) when creating the reviewer client.
- If `UAGENT_AP_PROVIDER` is not set, the reviewer uses the same LLM as the main query (default behavior).
- Any provider supported by `make_client()` can be used; see [ENVIRONMENT.md](ENVIRONMENT.md) for provider-specific variables.

______________________________________________________________________

## Tips

### Write specific goals

- Good: `:auto refactor src/ to pass all existing tests`
- Bad: `:auto fix it`

The more specific the goal, the easier it is for the reviewer to say "COMPLETE".

### Give enough rounds

Complex tasks may need many rounds. Start with the default (10) and increase if needed.

### Combine with other commands

Press F12 during Auto-pilot to interrupt the current LLM response and stop the run. You can then adjust the next task manually.

______________________________________________________________________

## How it works (brief architecture)

```
CLI: ":auto translate README to Japanese"
  │
  ├─ _handle_cmd_auto()          # parse goal, set flags
  ├─ run_llm_rounds()            # Step A: first LLM execution
  └─ _run_auto_pilot_loop()      # loop control
       │
       ├─ run_llm_rounds()        # Step A: continued LLM execution
       └─ _ask_reviewer_judgment() # Step B: reviewer judgment
            └─ run_llm_rounds(judgment_mode=True)  # separate context
```

- Main query and reviewer judgment use the **same provider and API path** (Responses API included).
- Reviewer judgment runs in a **separate message context**; it does not modify the conversation history.

______________________________________________________________________

## Notes

- `:auto` calls the LLM API **twice per round** (Step A + Step B).
  More rounds = higher API costs.
- Tool execution (file read/write, etc.) only happens in Step A.
  The reviewer judgment (Step B) does not execute any tools.
