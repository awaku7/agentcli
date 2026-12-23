> Current user-attribute extension: when OTel is enabled, authenticated Agent
> spans can export standard `user.id` / verified `user.name`. Local CLI/GUI use
> the OS account. This supersedes historical blanket identity exclusions below
> for these two attributes only. Pseudonymous-correlation mode still suppresses
> raw user attributes; credentials, raw subject/display-name/group claims,
> room/project/session IDs and metric-label restrictions remain unchanged.
> See `src/uagent/docs/DEVELOP_OBSERVABILITY.md` for the current contract.

# UAG OpenTelemetry Integration Design

Status: Implemented on `main` through Phase 4D<br>
Implementation baseline: v0.7.26<br>
Scope: observability architecture, activation, automatic dependency installation, privacy, Web/OIDC boundaries, propagation, rollout, and current implementation status<br>
Implementation contract: `src/uagent/docs/DEVELOP_OBSERVABILITY.md` and the phase-specific documents/tests describe the runtime behavior.

Companion Web/OIDC design:

- `docs/design/UAG_OPENTELEMETRY_WEB_IDENTITY.md`

## 1. Core rule

> UAG owns the observability model. OpenTelemetry is one projection/export backend of that model.

OpenTelemetry must not become UAG's internal runtime contract, identity system, authorization system, Decision Log store, or provider-specific coupling point.

When OpenTelemetry is enabled, missing OTel Python packages are installed automatically through UAG's existing auto-install mechanism unless `UAGENT_AUTO_INSTALL` forbids it.

## 2. UAG boundaries used by the implementation

The implementation instruments existing centralized boundaries rather than provider SDKs independently:

- Agent lifecycle in `runtime/execution.py`;
- provider-neutral LLM rounds in `runtime/round_orchestrator.py`;
- centralized tool execution;
- Context Runtime / Decision Log;
- `IdentityContext` / `TurnContext`;
- Web room/project authorization;
- Sub-Agent, A2A, and MCP boundaries;
- `_pip_auto.install_with_status()` for optional dependencies;
- existing structured `log_event()` events and `correlation_id`.

## 3. Architecture

```text
Authentication / Authorization
             |
             v
         TurnContext
             |
             v
         UAG Runtime
             |
             v
   UAG Observability API
      |              |
      v              v
structured events   OTel adapter
                       |
                 Traces / Metrics
                       |
                      OTLP
                       |
                    Collector
```

The Collector is recommended but is not required for normal UAG operation.

## 4. Internal module boundary

The runtime-neutral implementation lives under:

```text
src/uagent/runtime/observability/
    __init__.py
    api.py
    settings.py
    bootstrap.py
    dependencies.py
    noop.py
    otel_backend.py
    semantic_mapping.py
    privacy.py
    runtime.py
    trusted_ingress.py
    pseudonymous_correlation.py
    trace_ownership_index.py
    trace_ownership_runtime.py
    trace_query_projection.py
```

Important rules:

- structured event logging and trace/span correlation remain in `src/uagent/runtime/logging_setup.py`, which reads the active observability backend's current trace IDs;
- runtime code calls UAG observability functions, not raw `span.set_attribute("gen_ai.*", ...)` throughout the tree;
- semantic-convention-specific names stay in `semantic_mapping.py`;
- disabled or unavailable OTel resolves to a no-op backend;
- observability failure never changes Agent behavior.

## 5. Activation and configuration

### 5.1 Product-level activation

UAG provides an explicit product-level switch.

For CLI:

```text
--otel
--no-otel
--otel-content
```

Core activation is tri-state: explicitly enabled, explicitly disabled, or unspecified. `--otel-content` separately opts into the reviewed conversation/Tool content categories when core OTel is enabled. Other observability features are controlled through advanced operator environment/programmatic settings rather than separate CLI flags.

Resolution order:

```text
explicit entry-point setting
    > UAGENT_OTEL_ENABLED
    > default OFF
```

For CLI this means CLI flags override the environment variable, consistent with repository configuration conventions.

All entry points must use the same shared `ObservabilitySettings` resolver:

- CLI: `--otel` / `--no-otel` override env;
- GUI: explicit GUI/application setting, if exposed, overrides env;
- Web: server/operator configuration overrides env; browser input cannot enable OTel;
- A2A: server/process configuration overrides env; remote callers cannot enable OTel;
- library/internal entry points: explicit programmatic setting may override env.

Entry points must not independently invent different enablement semantics.

### 5.2 Standard OTel configuration

After UAG enables the OTel backend, prefer standard variables for exporter and sampler behavior:

```text
OTEL_SERVICE_NAME
OTEL_EXPORTER_OTLP_ENDPOINT
OTEL_EXPORTER_OTLP_PROTOCOL
OTEL_TRACES_EXPORTER
OTEL_METRICS_EXPORTER
OTEL_RESOURCE_ATTRIBUTES
```

UAG-specific policy remains limited to UAG-specific concerns, for example:

```text
UAGENT_OTEL_ENABLED=0
UAGENT_OTEL_CAPTURE_CONTENT=0
```

## 6. Automatic dependency installation

OpenTelemetry packages remain outside the minimal/base installation.

Runtime dependency set:

```text
opentelemetry-api
opentelemetry-sdk
opentelemetry-exporter-otlp
```

These remain optional runtime dependencies and are installed through the existing UAG auto-install path when OTel is effectively enabled.

When effective OTel activation is ON:

```text
initialize observability
      |
      v
ensure OTel dependencies once per process
      |
      +-- present -> continue
      |
      +-- missing -> _pip_auto.install_with_status()
                       |
                       +-- allow  -> install
                       +-- prompt -> ask only when interactive
                       +-- off    -> do not install
      |
      +-- ready -> OTel backend
      +-- unavailable -> warning/event + no-op backend
```

Rules:

- importing UAG alone never installs OTel;
- unrelated `OTEL_*` variables alone do not trigger installation;
- installation is process-level, never per user/room/turn/span;
- do not add a second pip wrapper;
- OTel packages must be added to `_pip_auto.py`'s allowlist;
- installation/exporter failures never fail the Agent task.

The current package does not require a dedicated `uag[otel]` extra. Enabled use relies on the existing auto-install policy, while reproducible/offline deployments may preinstall the three OTel packages explicitly.

## 7. Canonical trace model

A logical Agent task is the root application operation:

```text
invoke_agent uag
  +-- uag.context.build
  +-- chat <model>
  +-- execute_tool <tool>
  +-- chat <model>
  +-- invoke_agent <sub-agent>
```

For Web, each authorized user turn/task gets its own logical Agent trace. A room or long-lived WebSocket is never a cross-user Agent trace root.

## 8. Operation mapping

Recommended logical mapping:

| UAG operation | OTel operation/span | Notes |
|---|---|---|
| Agent task | `invoke_agent` | one logical task/turn |
| LLM round | `chat` / matching inference operation | provider-neutral UAG boundary |
| Tool execution | `execute_tool` | logical tool operation |
| Planner | `plan` | non-trivial planning only |
| Retrieval | `retrieval` | local/remote as appropriate |
| Memory search/create/update | matching GenAI memory operation | no memory body by default |
| Context build | `uag.context.build` | UAG custom span |
| Provider projection | `uag.provider.project` | internal span if useful |
| Sub-Agent | `invoke_agent` | child/sibling according to execution |
| A2A | agent + transport spans | W3C propagation only on trusted boundaries |
| MCP | logical tool + transport spans | avoid duplicates |

The canonical LLM trace is created at UAG's provider-neutral round boundary. Phase 4C can optionally add one metadata-only `provider_sdk` child for reviewed OpenAI or Claude provider calls; it never replaces or duplicates the canonical UAG `chat` span.

## 9. Tokens and Decision Log

Keep estimated and provider-reported token data distinct. Export measured usage
on `chat` spans only as `gen_ai.usage.input_tokens` and
`gen_ai.usage.output_tokens`. `uag.tokens.estimate.*` remains an explicitly
UAG-specific estimate; missing *measured* usage is never fabricated. If a Provider does not report
input/output tokens, UAG emits a separately labeled approximate count as
`uag.tokens.estimate.input` / `uag.tokens.estimate.output` when request/output
text is available. Admin displays estimated and measured values separately,
with reported values taking precedence per field. No estimated value is ever
placed in `gen_ai.usage.*`. Where the provider reports cached input, the
LLM `chat` span additionally exports `gen_ai.usage.cache_read.input_tokens`
as a **subset** of the measured `gen_ai.usage.input_tokens` (never added to
the total). Missing cache usage remains unknown rather than zero. For an
enabled OTel session, UAG also reports metadata-only approximate request
components as `uag.tokens.context.instructions`,
`uag.tokens.context.messages`, and `uag.tokens.context.tools`. These are
per-request estimates, not a provider's actual input counts or a guaranteed
complete/tokenizer-equivalent partition. They never include raw messages,
system instructions, or Tool definitions in the attributes.

For Anthropic's non-streaming Messages API, response `usage.input_tokens`
covers **uncached input only**. UAG therefore exports measured input as
`usage.input_tokens + usage.cache_read_input_tokens +
usage.cache_creation_input_tokens` (valid available integer fields only).
Cache reads and creations are separately mapped to standard
`gen_ai.usage.cache_read.input_tokens` and
`gen_ai.usage.cache_write.input_tokens`. Both are included in the measured
input total, never counted again in Admin. A successful Claude response
replaces the previous per-request usage snapshot; rejected/retried requests
do not generate extra usage counts. Missing or invalid provider usage is
not replaced by an invented measured count.

Gemini Developer API and Vertex AI share the google-genai response
`usage_metadata` format. UAG uses `prompt_token_count` plus
`tool_use_prompt_token_count` for measured input; cached tokens from
`cached_content_token_count` are already included in the prompt count and
are exported as a cache-read subset, **never added twice**. Measured output
uses `candidates_token_count + thoughts_token_count`; the thinking portion
is also exported through standard
`gen_ai.usage.reasoning.output_tokens` as an output subset. Partial
streaming chunks contain cumulative metadata, so only the latest complete
stream metadata is recorded, not a sum of chunks. User-interrupted or failed
streams do not report incomplete usage as a measured total. Missing or
invalid components remain unknown, never fabricated. This does not change
the existing opt-in policy for full message capture.

DeepSeek Chat Completions (registry and legacy direct SDK routes) export
per-request measured `prompt_tokens` and `completion_tokens` without
estimating or double-counting. DeepSeek's `prompt_cache_hit_tokens` (or
`prompt_tokens_details.cached_tokens` when the dedicated field is absent)
is a subset of input tokens; `prompt_cache_miss_tokens` is used only for
consistency checks. `completion_tokens_details.reasoning_tokens` is a
subset of `completion_tokens`, not an extra output portion, and is
projected to standard `gen_ai.usage.reasoning.output_tokens`. Explicit
invalid cache/reasoning breakdowns are not exported as measured totals.
Chat Completions streaming uses `stream_options.include_usage`; the
terminal usage snapshot is recorded once after stream completion, including
when DeepSeek returns it on a chunk without content. Failed/interrupted
streams are not reported as completed measured usage. DeepSeek Responses
usage continues through the existing Responses terminal event path.

Z.AI (Zhipu GLM) native `zai-sdk` Chat Completions report
`prompt_tokens` and `completion_tokens` as per-response measured counts.
`prompt_tokens_details.cached_tokens` is a subset of prompt tokens;
optional `completion_tokens_details.reasoning_tokens` is a subset of
completion tokens when supplied. No additional measured tokens are inferred
from reasoning text. Z.AI streaming publishes the last chunk's `usage`
snapshot only after the owning request has completed; interrupted worker
threads and failed/incomplete streams cannot overwrite the shared usage
snapshot. Z.AI's documented streaming response includes final usage
without requiring the DeepSeek-specific `stream_options.include_usage`
request. Existing metadata-only context estimation and opt-in content
capture policy are unchanged.

vLLM's OpenAI-compatible Chat Completions and Responses API report
request-scoped `prompt_tokens` / `completion_tokens` or `input_tokens` /
`output_tokens`. For streamed Chat Completions, UAG requests
`stream_options.include_usage=true` (unless explicitly overridden) so
the final usage-only chunk is collected; Responses usage comes from the
completed response or `response.completed` event. A vLLM-specific provider
module, `src/uagent/providers/llm_vllm_usage.py`, owns the usage schema and
stream-option policy while the shared OpenAI-compatible runtime retains
transport/event handling. Both registry and completed legacy calls use
provider-reported values. The optional Chat cache fields
`prompt_tokens_details.cached_tokens` / `created_cache_tokens`, Responses
`input_tokens_details.cached_tokens` / `cache_write_tokens`, and
`completion_tokens_details.reasoning_tokens` /
`output_tokens_details.reasoning_tokens` are subsets, never added to the
input/output totals. Missing and inconsistent measurements are omitted;
server startup flags and models determine which details are returned.
Only completed requests publish usage; failed or cancelled streams do not.
OTel content collection policy and other providers remain unchanged.

Novita AI's OpenAI-compatible Chat Completions API reports measured
`prompt_tokens` and `completion_tokens` per response. Streaming requests
use `stream_options={"include_usage": true}` to retrieve an optional
terminal usage-only chunk, including when `choices=[]`. The completed
nonstreaming response's usage is captured as well. The Novita-specific
`llm_novita_usage.py` helper validates counts and passes any reported
`prompt_tokens_details.cached_tokens`, `cache_write_tokens`, and
`completion_tokens_details.reasoning_tokens` as subsets of input/output
usage, without double counting. Missing or malformed measurements are
omitted; actual breakdown support varies by model and response. The owning
request publishes measurements only after the wait function returns.
Partial usage from a failed stream and usage from an abandoned worker are
not published. No new OTel settings, content capture, or other provider
changes are introduced.

Together AI's native `together` SDK Chat Completions returns request-scoped
`prompt_tokens` and `completion_tokens`. Streaming requests include
`stream_options={"include_usage": true}` so the terminal, possibly
empty-choice chunk carries `usage`. The nonstreaming response's `usage`
is also captured. When present, `prompt_tokens_details.cached_tokens`
(or Together's flat `cached_tokens`) is a subset of input and
`completion_tokens_details.reasoning_tokens` is a subset of output,
exported to standard `gen_ai.usage.*` breakdown attributes. Absent,
invalid, or inconsistent breakdowns are omitted rather than estimated.
The total is derived only when both validated input and output counts exist.
The owning request publishes usage after successful stream completion; an
interrupted worker or failed stream cannot publish its partial counts.
No new telemetry settings or content collection are introduced.

Native Grok xAI gRPC SDK `response.usage` reports `prompt_tokens`,
`completion_tokens` (final text) and `reasoning_tokens` (additional output)
separately. Measured output is their sum; reasoning is exported only as the
standard `gen_ai.usage.reasoning.output_tokens` subset. Cached prompt text
(`cached_prompt_text_tokens`) is a subset of `prompt_tokens`, never added
to input again. For streamed native SDK responses, the last accumulated
response usage is recorded only after successful stream exhaustion. Failed
or cancelled requests do not export partial usage. The same normalization
applies to the registry runtime and the legacy gRPC fallback; OpenAI-compatible
xAI REST remains on the existing OpenAI-compatible usage mapping. No text or
reasoning content is added to observability attributes.

Total token usage is derivable from input/output counts, not redundantly
exported.

Registry Chat Completions and Responses adapters forward verified, non-negative
per-request usage from the provider response (including final streaming usage
chunks) to the terminal event. OpenAI Chat Completions streaming requests
opt into `stream_options.include_usage`; Azure does so only for known-supporting
API versions (2024-08-01-preview onward or 2024-10-21 GA onward).
Other compatible providers are not
sent unsupported request options. A missing final usage chunk, unsupported
provider, or omitted field stays unreported rather than being estimated or
converted to zero. The orchestrator never subtracts a previous response's
usage from a per-request terminal usage report. Explicit cumulative snapshots
retain their separate delta reconciliation path.

The OTel adapter emits only standard attributes for provider, model, agent,
tool, token usage and error type. OTel Span Status and timestamps represent
outcome and duration, so redundant `uag.status` and `uag.duration_ms` are
not exported. Exceptional UAG outcomes such as `cancelled` (OTel UNSET) and
`disabled` (OTel OK) retain `uag.status` because the standard span status
cannot distinguish them. UAG-specific context decisions and side-effect classifications
retain their `uag.*` namespace because no equivalent standard semantics exist.
The internal UAG observability API stays provider-neutral.

Do not present estimates as exact provider usage.

Decision Log remains separate from OTel. It may store linkage such as:

```text
correlation_id
trace_id
span_id
decision_id
plan_id
projection_id
```

Detailed decision reasoning remains in UAG storage/debug artifacts.

## 10. Privacy and cardinality

Default is metadata only.

Do not export by default:

- system/user/assistant/reasoning bodies;
- tool arguments/results;
- memory/artifact/file bodies;
- OAuth/OIDC tokens and cookies;
- raw Authorization/Cookie headers;
- raw principal IDs, OIDC subjects, display names, or groups.

Never use the following as metric dimensions:

```text
principal_id
subject
room_id
project_id
session_id
trace_id
group name
```

`UAGENT_OTEL_CAPTURE_CONTENT` is operator/server policy, not browser/message input.

## 11. Web/OIDC security boundary

The companion document is normative.

Critical rules:

1. Authentication and authorization occur before Agent execution and remain authoritative outside OTel.
2. Trace IDs, baggage, `traceparent`, and span attributes are never authorization inputs.
3. Each user turn gets a separate logical Agent trace.
4. Shared rooms never merge principals into one trace tree.
5. OIDC session validity must be revalidated on every WebSocket turn before creating the turn's trusted execution context.
6. Room/project/private-room authorization must still be revalidated using server-side policy.
7. Browser-provided inbound trace context is rejected/detached by default from the first OTel-enabled Web release.
8. Phase 3 supports trusted reverse-proxy inbound context only through explicit `UAGENT_OTEL_TRUSTED_PROXY_CIDRS` deployment policy.
9. OIDC/session secrets and raw identity claims remain outside remote telemetry.
10. External trace backends are operator/admin surfaces by default.

## 12. Inbound trace policy

### 12.1 Phase-1 minimum requirement

Untrusted browser `traceparent` / `tracestate` must be rejected or detached **before** a UAG Web turn/server span is parented from it.

This requirement ships with initial Web tracing, not a later distributed-tracing phase.

This is important even if ASGI/HTTP auto-instrumentation is enabled: UAG must not let arbitrary browser context cause server spans or Agent traces to join an attacker-selected trace.

Default:

```text
browser request / WebSocket message
      -> discard untrusted inbound OTel parent
      -> perform authentication/session revalidation
      -> perform authorization
      -> create fresh trusted UAG turn/Agent trace
```

Phase 3 implements an explicit trusted-ingress policy for controlled reverse proxies through `UAGENT_OTEL_TRUSTED_PROXY_CIDRS`; malformed policy fails closed.

## 13. OIDC live-session requirement

The Web implementation retains server-side session state separately from telemetry and revalidates live OIDC/session authorization before each WebSocket turn.

Implemented requirement:

- retain or derive a server-side OIDC session revalidation handle/reference at connection acceptance;
- never expose that handle to OTel;
- before every WebSocket turn, revalidate the handle against the authoritative OIDC session store/configuration;
- if expired/revoked/stale, deny the turn and do not create downstream Agent/LLM/Tool spans;
- only after successful revalidation create the trusted `TurnContext` and Agent trace;
- non-OIDC modes use their own appropriate revalidation semantics through the shared identity boundary.

This is an authentication hardening requirement discovered during design review, not an OTel authorization mechanism.

## 14. Signals

Priority:

1. traces;
2. low-cardinality metrics;
3. existing UAG structured logs with trace/span correlation;
4. OTel Logs only later if justified.

Useful aggregate metrics include operation duration, token usage, retry/error counts, and Context Runtime compression/savings. Security/audit logs remain useful even when OTel is disabled or sampled out.

## 15. Rollout and implementation status

### Phase 0 - design complete

- finalize core design;
- finalize Web/OIDC companion design;
- no runtime behavior change.

### Phase 1 - safe core tracing — implemented

- shared `ObservabilitySettings` including CLI `--otel` / `--no-otel` precedence;
- automatic dependency readiness;
- no-op and OTel backends;
- Agent/LLM/Tool spans;
- trace/log correlation;
- Web per-turn root behavior;
- **reject/detach untrusted browser inbound trace context**;
- **OIDC live-session revalidation before every WebSocket turn**;
- content and raw identity capture OFF.

### Phase 2 - Context and metrics — implemented

- Context/Memory/Retrieval spans and aggregate metrics;
- Decision Log linking;
- auth/authz operational events/spans where useful.

### Phase 3 - trusted distributed propagation — complete

- Sub-Agent/A2A/MCP propagation hardening;
- explicit trusted reverse-proxy/internal ingress policy;
- multi-instance validation;
- duplicate-span policy with transport instrumentation.

### Phase 4 - optional advanced diagnostics — implemented in slices 4A-4D

- Phase 4A: controlled, reviewed content capture;
- Phase 4B: optional pseudonymous principal/room/project correlation;
- Phase 4C: optional metadata-only OpenAI/Claude provider SDK diagnostics;
- Phase 4D: authorization-aware ordinary-user trace-query route, bounded local ownership index, and closed backend projection.

Phase 4D intentionally does **not** ship a generic production query adapter for Jaeger, Grafana Tempo, Elasticsearch, or other vendors. A trusted application integration must register a reviewed adapter with `install_trace_query_backend_adapter()`; without one, an otherwise authorized query returns `trace_query_unavailable`. The OTLP export endpoint is never reinterpreted as a trace-query API.

## 16. Testing requirements

Core tests:

- OTel disabled requires no OTel package;
- enabling OTel auto-installs when policy allows;
- `prompt`/`off` policy is honored;
- CLI flags override env and all entry points resolve through shared settings;
- exporter/install failure falls back safely;
- Agent/LLM/Tool hierarchy is coherent;
- estimated and reported tokens remain distinct;
- secrets/content are excluded;
- metrics avoid high-cardinality identity/scope fields.

Web/OIDC tests:

- user A and user B turns have separate root Agent traces;
- shared room/WebSocket does not create a long-lived cross-user trace;
- OIDC session expiry/revocation after connection acceptance denies the next turn;
- authentication configuration change denies stale sessions;
- room/project/private-room revocation still takes effect;
- authorization denial creates no downstream Agent/LLM/Tool spans;
- forged browser `traceparent` is detached/rejected in Phase 1;
- trace context never changes authorization outcome;
- no OIDC/session secrets or raw identity values are exported.

## 17. Acceptance criteria

The first implementation is acceptable only when all are true:

1. UAG behavior is unchanged with OTel disabled.
2. CLI supports explicit enable/disable and CLI overrides environment fallback.
3. CLI/GUI/Web/A2A share one activation resolver and equivalent semantics.
4. Missing OTel dependencies auto-install when enabled and policy permits.
5. `UAGENT_AUTO_INSTALL=prompt|off` is honored.
6. OTel/exporter/install failures do not fail Agent tasks.
7. Each Web user turn has an isolated logical Agent trace.
8. An OIDC session expired/revoked after WebSocket acceptance is rejected on the next turn through server-side revalidation.
9. Untrusted browser `traceparent` is rejected/detached from the initial Web tracing phase.
10. Existing room/project/private-room authorization remains server-authoritative and revalidated.
11. OTel trace context never acts as identity or authorization input.
12. OIDC/session secrets and raw identity claims are not exported by default.
13. Prompt/response/tool-result content is not exported by default.
14. Room/project/principal identifiers are not metric dimensions.
15. Existing structured events remain operational and trace-linkable.
16. Decision Log remains independent and trace-linkable.
17. Provider paths share the same logical trace model.
18. Semantic-convention-specific names remain isolated in the adapter.

## 18. Decisions fixed by this design

- OpenTelemetry is opt-in and disabled by default.
- CLI `--otel` / `--no-otel` overrides `UAGENT_OTEL_ENABLED`.
- All entry points use shared activation semantics.
- OTel dependencies auto-install through the existing UAG installer when enabled.
- OTel is a projection backend, not UAG's canonical observability contract.
- `correlation_id` remains distinct from `trace_id`.
- Decision Log remains separate.
- Canonical LLM tracing is provider-neutral.
- Web Agent traces are per turn/task, not per room/WebSocket.
- OIDC live sessions must be revalidated per WebSocket turn.
- Untrusted browser inbound trace context is detached/rejected in Phase 1.
- Authentication/authorization remain independent of telemetry.
- Raw OIDC/session secrets and identity claims are excluded by default.
- Standard `OTEL_*` exporter/sampler configuration is preferred after UAG activation.
- OTLP is the standard export path.

## 19. Current implementation notes and remaining integration choices

The core architecture and Phase 1-4D runtime behavior are implemented. Remaining choices are deployment/integration concerns rather than missing core tracing:

1. select and operate the OTLP Collector/backend appropriate to the deployment;
2. choose exporter endpoints, headers, protocol, sampling, and retention through standard OTel configuration;
3. if ordinary-user Phase 4D trace lookup is required, provide a reviewed vendor-specific backend query adapter and register it through `install_trace_query_backend_adapter()`;
4. keep provider semantic-convention changes isolated in `semantic_mapping.py` and review them before expanding exported metadata;
5. enable Phase 4A-4D diagnostics independently only where their privacy and operational requirements are understood.

The runtime remains functional with all observability features disabled, and telemetry/backend failures must not change Agent behavior.
