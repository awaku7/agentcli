# AUTO_REVIEW — `:auto` command: current implementation

This document describes the current `:auto` implementation. The superseded
proposal and the original design record are kept in the
[history](../../../docs/archive/AUTO_REVIEW_HISTORY.md).

**Status:** The reviewer path, separate judgment context, and opt-in Decision
Provider completion review are implemented. Current code is split between
`src/uagent/util_cmd_auto.py` and `src/uagent/uagent_llm.py`, with
compatibility exports in `util_tools.py`. With Decision Provider `none`,
behavior remains the existing LLM reviewer path. TypeSafe/Jev, OpenRouter,
OpenAI, or Laya may be selected explicitly; `auto` routes supported llmcapa
catalog entries by their documented protocol. Provider failures fall back to
the LLM reviewer.

For `auto`, set `UAGENT_DECISION_MODEL` to the llmcapa model ID. Optionally set
`UAGENT_DECISION_MODEL_PROVIDER` to disambiguate aliases and
`UAGENT_DECISION_DEPLOYMENT` when the API expects a deployment name rather than
the catalog ID. Microsoft Foundry also needs `UAGENT_AZURE_BASE_URL` and
`UAGENT_AZURE_API_KEY` (or a full `UAGENT_DECISION_ENDPOINT` and
`UAGENT_DECISION_API_KEY`).

______________________________________________________________________

## 1. Current implementation

### 1.1 Entry points

| File | Symbol | Role |
|---|---|---|
| `util_cmd_auto.py` | `_handle_cmd_auto()` | Parse `:auto <goal>` / `:auto off` and initialize state |
| `util_cmd_auto.py` | `_run_auto_pilot_loop()` | Run reviewer/follow-up iterations |
| `util_cmd_auto.py` | `_ask_reviewer_judgment()` | Run an isolated reviewer query through `run_llm_rounds(judgment_mode=True)` |
| `util_cmd_auto.py` | `_build_judgment_messages()` / `_get_followup_prompt()` | Build the reviewer context and continuation prompt |
| `util_tools.py` | imports and dispatch | Preserve command-handler exports and route `:auto` |
| `cli_impl/main.py`, `scheckgui_impl/worker.py`, `web_impl/agent_worker.py` | turn orchestration | Invoke the shared auto-pilot loop from CLI, GUI, and Web flows |
| `uagent_llm.py` | `run_llm_rounds()` | Shared provider path; judgment mode suppresses tool execution and main-conversation side effects |
| `core.py` | `auto_pilot_*` state | Auto-pilot flags, stop request, goal, and round limit |

### 1.2 Flow

```
User: ":auto translate README to Japanese"
  │
  ├─ command handler sets auto-pilot state and returns the initial goal
  ├─ turn handler runs the initial goal in the main conversation context
  └─ shared auto-pilot loop:
       ├─ check stop request / completion regex
       ├─ Step B: reviewer judges the latest main-context work
       │    ├─ normal mode: run_llm_rounds(judgment_mode=True) on a separate context
       │    └─ sentinel mode: inspect the target model's completion marker
       ├─ COMPLETE → finish; invalid/missing sentinel → stop safely
       └─ CONTINUE → append a follow-up prompt and run the next main round
```

The first reviewer judgment happens after the caller's initial goal execution.
The default reviewer is the same provider; `UAGENT_AP_*` settings can configure
a separate reviewer provider. `:auto` defaults to 10 follow-up rounds; an
explicit infinite mode is also supported. The reviewer only stops the run on an
explicit `COMPLETE` decision; failures and ambiguous responses continue
conservatively. A configured completion regex can finish before another
reviewer call.

### 1.3 Current stop and review behavior

| Input / outcome | Current behavior |
|---|---|
| F12 | Interrupts the current response and, during auto-pilot, also requests that auto-pilot stop. The stop is handled by the loop; it is not a guarantee that an in-flight provider request aborts instantly. |
| Reviewer judgment | Uses the shared `run_llm_rounds()` path (including Responses API handling), a separate message list, and no tool execution. |
| Reviewer failure or ambiguous output | Treated as `CONTINUE`; only an explicit `COMPLETE` ends the reviewer path. |
| Sentinel mode | Opt-in single-model completion markers replace the additional reviewer call; missing/invalid markers stop safely. |
| Round limit | Defaults to 10 follow-up rounds; `--max-rounds INFINITE` / `--infinite` disables the auto-pilot limit. |
