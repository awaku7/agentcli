# Memory Evaluation and Acceptance

This document describes how Memory retrieval and projection are checked: the
acceptance gate, the tests, and the comparison runner. None of these calls an
LLM or writes a persistent memory store. For runtime behavior and settings, see
[Memory and Profile](MEMORY.md).

## Defaults and the gate

| Setting | Default | Effect |
| --- | --- | --- |
| `UAGENT_MEMORY_PROJECTION` | `1` | Projects relevant Memory into each turn |
| `UAGENT_MEMORY_STRICT_SCOPE` | `0` | The project ranks results but does not exclude records |

The gate checks `strict_scope`, which is not the local default. Strict scope was
the default when Memory V2 was completed on 2026-09-22; it became opt-in on
2026-12-16 so that local records saved under another project are no longer lost.
Passing the gate shows that strict retrieval still works. It does not measure
irrelevant records under the local default. Set `UAGENT_MEMORY_STRICT_SCOPE=1`
to use strict scope locally.

Authenticated Web and A2A users are always limited to records they are
authorized to read, whatever this setting is.

## Acceptance conditions

Required strict-scope conditions:

- recall = 1.0 for the deterministic fixture after strict-scope expectation
  adjustment;
- irrelevant injection rate = 0;
- scope violation count = 0;
- legacy/unknown scope selected count = 0;
- forget reappearance count = 0;
- provider continuation state is cleared after forget.

`baseline` is informational. `projection` is a comparison mode and is expected to
fail this gate, because records without project metadata can still be selected.

## Host boundary

Memory V2 projection is owned by the shared `uagent_llm.run_llm_rounds()` turn
boundary. Host adapters must route user turns through that common path rather
than introducing host-specific Memory retrieval or projection logic.

The acceptance contract covers:

- CLI: `src/uagent/cli_impl/main.py`
- GUI: `src/uagent/scheckgui_impl/worker.py`
- Web: `src/uagent/web_impl/agent_worker.py`
- A2A: `src/uagent/a2a/engine.py`

`tests/test_memory_v2_acceptance.py` fails if one of these hosts no longer
routes through the shared LLM round path without an explicit review of the
Memory integration.

## Test command

Run the following group together:

```text
python -m pytest -q \
  tests/test_memory_evaluation.py \
  tests/test_memory_evaluation_runner.py \
  tests/test_memory_evaluation_contracts.py \
  tests/test_memory_v2_acceptance.py \
  tests/test_memory_projection.py \
  tests/test_memory_query.py \
  tests/test_memory_shadow_retrieval.py \
  tests/test_memory_forget_propagation.py \
  tests/test_memory_history_boundary.py \
  tests/test_previous_response_id_compat.py
```

These tests cover separate responsibilities and should not be replaced by a
single large end-to-end test.

## Retrieval fixture

Run the focused fixture gate with:

```text
python -m pytest -q tests/test_memory_evaluation.py
```

The fixture is `tests/fixtures/memory_evaluation_cases.json` and is evaluated by
`uagent.runtime.memory_evaluation`.

Each case reports:

- `recall`: expected notes returned / expected notes
- `irrelevant_injection_rate`: returned notes not in the expected set / returned notes
- `scope_violation_count`: candidates marked with an invalid scope status
- `excluded_count`: records excluded before projection
- `failure_reasons`: deterministic failure categories

The production retrieval implementation also has focused regression coverage in
`tests/test_memory_shadow_retrieval.py`.

## Comparison runner

The comparison runner evaluates the same fixture in four modes:

```text
baseline -> shadow -> projection -> strict_scope
```

Run it from the repository root:

```text
python -m uagent.runtime.memory_evaluation_runner \
  --fixture tests/fixtures/memory_evaluation_cases.json \
  --iterations 25 \
  --json-out reports/memory_v2_evaluation.json \
  --markdown-out reports/memory_v2_evaluation.md
```

For a release check, make a failed gate return exit code 2:

```text
python -m uagent.runtime.memory_evaluation_runner \
  --fixture tests/fixtures/memory_evaluation_cases.json \
  --iterations 25 \
  --gate-mode strict_scope \
  --enforce
```

`strict_scope` is the default gate mode. `shadow` and `projection` can also be
selected explicitly.

### Mode definitions

- `baseline`: uses the production broad startup formatter
  `build_long_memory_system_message()`. It intentionally represents the old
  broad prompt baseline and does not add V2 owner/project retrieval filtering.
- `shadow`: uses `shadow_retrieve_memories()` with legacy-unknown compatibility,
  but injects no provider context.
- `projection`: uses the same non-strict retrieval and then the production
  Memory Evidence whole-item budget behavior.
- `strict_scope`: uses projection rendering while rejecting records whose
  project boundary cannot be verified. In the production V2 path, an owner-less
  legacy record is first treated as belonging to the current OS login user.

Strict-scope expectations are adjusted only when an expected fixture note is a
legacy-unknown record that strict scope is intentionally required to reject.
This prevents deliberate legacy rejection from being counted as recall loss.

## Runner metrics

The runner records, per mode and per case:

- recall
- irrelevant injection rate
- explicit scope violations
- selected legacy-unknown records
- candidate count and candidate characters
- provider memory-context characters
- budget-dropped item count
- local retrieval/render latency
- forget reappearance count
- whether Responses-style continuation IDs are cleared by forget invalidation

The report also includes deltas against the broad baseline for recall,
irrelevant injection, context characters, and local CPU latency.

### Forget probe

The runner uses the production forget-generation and projection application
helpers. For baseline/shadow it verifies that an invalidated startup Personal
Memory system block is stripped. For projection/strict-scope it verifies that a
snapshot captured before the generation change cannot be re-applied. It also
checks that provider continuation IDs are cleared.

A forget reappearance count greater than zero is a stop condition.

## Report privacy

Memory note bodies are omitted from JSON and Markdown reports by default. Case
results contain short SHA-256-derived note fingerprints instead. Raw note text
is included only when `--include-notes` is explicitly supplied.

Do not publish reports created with `--include-notes` unless their contents have
been reviewed for sensitive information. Keep the generated
report when practical, but do not commit raw Memory note bodies.

## Measurement boundaries

The runner is intentionally local and deterministic:

- it does not call an LLM or provider;
- latency is retrieval/render CPU time, not end-to-end model latency;
- shadow mode contributes zero provider context by design;
- `context_chars` covers broad Memory text or projected Memory Evidence only;
- Profile/Applicable User Guidance budget behavior remains covered by dedicated
  projection tests;
- host/provider routing and continuation behavior remain covered by their
  dedicated acceptance tests rather than by this local benchmark.

The CPU timings are useful for relative comparison on the same machine and run.
They are not a cross-machine performance benchmark.

## Required scenarios

The fixture covers:

- owner/project scoped retrieval
- owner and project mismatch exclusion
- strict-scope rejection of project-unknown legacy records
- legacy compatibility mode
- Japanese query matching
- path and alphanumeric query matching
- duplicate and unrelated-record suppression
- common-prefix precision where unrelated memories share most of the query text
- punctuation-normalized phrase matching
- Japanese particle omission using discriminative fallback ranking
- Chinese discriminative retrieval
- Thai retrieval without requiring whitespace word boundaries
- English word-based retrieval

The multilingual precision cases intentionally verify that V2 remains useful
without requiring a Japanese-, Chinese-, or Thai-specific tokenizer. Exact and
normalized phrase evidence is preferred, while script-aware character n-grams
remain a fallback for languages where whitespace is not a reliable word
boundary.

The production projection, forget propagation, history boundary, frozen
snapshot, applicable-guidance, and contextual-query contracts remain covered by
their dedicated test modules.

## Provider and recovery boundary

Memory V2 must remain safe when provider state can retain prior context.
Acceptance therefore includes the existing contracts for:

- Responses API continuation state;
- retry after stale/invalid `previous_response_id`;
- explicit forget invalidation;
- stale frozen snapshot rejection;
- Gemini/Vertex cache refresh marker;
- durable history boundary preventing derived Memory/Profile projection from
  becoming source conversation history.

The provider tests are compatibility contracts, not a requirement to make live
provider calls during the deterministic acceptance run.

## Stop conditions

Do not ship if any of the following occurs:

- scope violation;
- forgotten Memory reappears;
- Personal/Shared scope is crossed;
- derived Memory/Profile text is persisted as original conversation history;
- projection mutates the original user message;
- provider continuation survives a forget when it can retain stale Memory;
- a supported host bypasses the shared Memory turn boundary.

## History

The measurements and reasons behind the 2026-09-22 rollout are in the
[Memory V2 completion record](archive/MEMORY_V2_COMPLETION.md). The later change
to the strict-scope default is explained in the
[memory saving design](archive/UAG_MEMORY_SAVING_DESIGN.md).
