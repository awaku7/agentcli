# Observability development contract

This document records UAG's product-level OpenTelemetry configuration and runtime tracing contract. It applies to the CLI, desktop GUI, Web server, A2A server, and programmatic/library entry points.

## Activation

OpenTelemetry is opt-in. The default is OFF.

Supported process-level controls:

- `--otel`: explicitly enable observability for the current process.
- `--no-otel`: explicitly disable observability for the current process.
- `--otel-content`: opt into the four reviewed conversation and Tool content categories. Core OTel must also be enabled. Tool metadata remains available with plain `--otel`.
- `UAGENT_OTEL_ENABLED`: environment fallback when no explicit entry-point override is supplied.
- `UAGENT_OTEL_CAPTURE_CONTENT`: controls content capture policy. The default is OFF.
- `UAGENT_OTEL_TRUSTED_PROXY_CIDRS`: optional comma/semicolon-separated IP/CIDR allowlist for trusted Web reverse-proxy trace ingress. Missing or invalid configuration means OFF.
- `UAGENT_OTEL_PSEUDONYMOUS_CORRELATION`: enables Phase 4B pseudonymous correlation. The default is OFF and core OTel must also be enabled.
- `UAGENT_OTEL_DEPLOYMENT_SCOPE`: required valid deployment scope before Phase 4B can emit pseudonyms.
- `UAGENT_OTEL_CORRELATION_KEY_NAME`: correlation credential name; default `observability/correlation`.
- `UAGENT_OTEL_CORRELATION_KEY_VERSION`: correlation key version label; default `v1`.
- `UAGENT_OTEL_PROVIDER_INSTRUMENTATION`: comma-separated Phase 4C provider selector. The default is empty/OFF; the closed tokens are `openai` and `claude`.

Advanced correlation, provider SDK and trace-query controls are operator environment or programmatic settings only; the former per-feature CLI options are no longer recognized.

Activation precedence is:

```text
explicit entry-point setting
    > UAGENT_OTEL_ENABLED
    > default OFF
```

An explicit `--otel` / `--no-otel` decision must survive later environment loading and must not be overwritten by `.env` or `.env.sec`.

## Startup and dotenv ordering

The launcher must not fully resolve observability settings at import time, because the selected project working directory may contain the effective `.env` or `.env.sec`.

The required startup sequence is:

1. Collect the supported launcher flags (`--otel`, `--no-otel`, `--otel-content`) without resolving environment fallback yet.
2. Select/apply the effective working directory.
3. Load or reload `.env` and `.env.sec` for that directory.
4. Call `refresh_observability_settings()`.
5. Initialize observability with the resolved settings.
6. If enabled, ensure the supported OTel dependencies and construct the OTel backend; otherwise retain the no-op backend.

`runtime.runtime_init.reload_dotenv_custom()` performs the post-dotenv refresh and initialization, so entry points that use that startup path inherit the same contract.

A2A has two invocation forms and both are part of the supported surface:

- normal process launch through `uaga` / `sys.argv`;
- programmatic `uagent.a2a.server.main(argv=[...])`.

The explicit `argv` form accepts `--otel`, `--no-otel`, and `--otel-content` directly and publishes the same entry-point overrides before dotenv refresh.

## Runtime architecture

The implementation lives under `uagent.runtime.observability`.

Important pieces are:

- `api.py`: UAG-owned provider-neutral span/backend Protocols;
- `settings.py`: activation and privacy policy resolution;
- `bootstrap.py`: process-level lazy initialization and safe no-op fallback;
- `dependencies.py`: `_pip_auto.install_with_status()` dependency readiness;
- `otel_backend.py`: OTel SDK/OTLP trace and metric projection backend;
- `semantic_mapping.py`: the only location that maps UAG operations to OTel/GenAI semantic names, including the closed Phase 4C `provider_sdk` projection;
- `privacy.py`: remote attribute filtering;
- `runtime.py`: lifecycle/event bridge used by centralized runtime boundaries, including the call-scoped Phase 4C provider diagnostic helper;
- `boundary_instrumentation.py`: best-effort wrappers around UAG-owned Memory and Decision Log persistence boundaries;
- `decision_log.py`: metadata-only trace/span correlation for persisted Context decision batches;
- `auto_pilot.py`: metadata-only events and metrics for Auto Pilot judgment strategy comparison;
- `trusted_ingress.py`: explicit reverse-proxy peer allowlist plus trace-context binding for Web worker threads;
- `pseudonymous_correlation.py`: Phase 4B credential validation, normative HMAC pseudonym construction, and closed Agent-span attachment.

Runtime code must not depend directly on OTel SDK span or meter classes or scatter `gen_ai.*` attributes throughout the codebase.

## Canonical Phase-1 spans

UAG owns three canonical logical span families from Phase 1:

```text
invoke_agent uag
  +-- chat <model>
  +-- execute_tool <tool>
```

- Agent spans are created at `runtime.execution.lifecycle_execution()`.
- LLM spans stay at provider-neutral logical round boundaries, never inside provider SDK adapters. Registry-backed rounds use `runtime.round_orchestrator`; compatibility providers use the two centralized fallback outcome boundaries (`runtime.legacy_round_registry` and `runtime.legacy_openai_round`) through the shared observability helper.
- Phase 4C does not create another logical LLM span. When separately enabled for `openai` or `claude`, UAG may add at most one metadata-only `provider_sdk` child beneath the already-active canonical `chat` span.
- Tool spans use the centralized tool dispatch/lifecycle boundary. Confirmation-denied calls do not create execution spans.
- Existing structured events remain independent and receive the active `trace_id` / `span_id` when a span is active.

Estimated request tokens and provider-reported usage remain distinct on both
registry and fallback LLM spans:

```text
uag.tokens.estimate.*         # UAG-only approximate input/output when available
gen_ai.usage.input_tokens     # provider-reported input tokens
gen_ai.usage.output_tokens    # provider-reported output tokens
```

Registry adapters extract usage from the provider's request-scoped response:
`prompt_tokens` / `completion_tokens` for Chat Completions and `input_tokens`
/ `output_tokens` for Responses. OpenAI streaming Chat Completions
request the final usage chunk; Azure does so only on supported API versions. No value is emitted when usage is absent or
invalid, including cancelled or incomplete streams. Per-response usage is not
subtracted from a previous response's counts.

Only standard GenAI attributes are exported when equivalent semantics
exist. The adapter removes duplicate `uag.tokens.reported.*` aliases and
does not export redundant total-token, ordinary status, or duration attributes.
Nonstandard outcomes such as `cancelled` and `disabled` retain `uag.status`
because OTel span status cannot otherwise distinguish them.
Other standard projections include `gen_ai.provider.name`,
`gen_ai.request.model`, `gen_ai.agent.name`, `gen_ai.tool.name`,
and `error.type`. Span status and timestamps express outcome and duration.
Chat spans also carry the provider-reported response metadata
`gen_ai.response.model`, `gen_ai.response.id`, and
`gen_ai.response.finish_reasons` when the provider returned them;
like usage, absent values are omitted rather than inferred (the
Responses shape reports no finish reasons).
UAG-specific context decisions and tool side-effect classification keep
their `uag.*` names.

Never report estimates as provider-exact usage. Fallback providers attach reported deltas only when the provider has populated the existing authoritative legacy usage state; missing usage is omitted rather than invented.

## Phase-2 Context, Memory, and Retrieval spans

Phase 2 adds UAG-owned spans at existing centralized boundaries without changing selection, authorization, or provider behavior.

- `uag.context.build` covers provider-neutral message/candidate Context construction.
- `retrieval` with `uag.retrieval.kind=context` covers persisted Context retrieval.
- `retrieval` with `uag.retrieval.kind=memory` covers Memory retrieval used by projection.
- Decision Log persistence remains UAG-owned storage. After a batch is persisted, a metadata-only event records aggregate action counts and the active trace/span IDs when available.

These spans export aggregate counts and sizes only. They must not export prompts, memory/profile text, retrieval queries, decision reasons, item IDs, memory IDs, references, owners, principals, rooms, projects, sessions, or turns.

## Phase-2 metrics

`ObservabilityBackend` exposes provider-neutral counter and histogram operations. The no-op backend accepts those calls without work, and runtime code never imports OTel meter types.

Initial low-cardinality metrics include:

- `uag.context.raw.chars`, `uag.context.active.chars`, `uag.context.saved.chars`;
- `uag.context.raw.tokens`, `uag.context.active.tokens`, `uag.context.saved.tokens` when available;
- `uag.context.saved.ratio`;
- `uag.context.decisions` with only the bounded decision action dimension;
- `uag.retrieval.records`, `uag.retrieval.candidates`;
- `uag.memory.records`, `uag.memory.candidates`.

Metric dimensions use an explicit allowlist. Raw identity/scope IDs, trace/span IDs, item/memory IDs, references, arbitrary user strings, file paths, URLs, and query/content text are never metric dimensions.

Alongside the UAG-owned metrics, the OTel adapter derives the standard OpenTelemetry GenAI metrics from each finished span's sanitized attributes, so runtime code never names them:

- `gen_ai.client.inference.duration` and the per-operation token histograms `gen_ai.client.inference.operation.input_tokens` / `output_tokens` for `chat` spans;
- the monotonic usage counters `gen_ai.client.inference.usage.input_tokens`, `output_tokens`, `cache_read.input_tokens`, `cache_write.input_tokens`, and `reasoning.output_tokens`, with `gen_ai.token.modality` set to `unknown` (UAG does not split usage by modality; the reasoning counter carries no modality, per the conventions);
- `gen_ai.execute_tool.duration` for `execute_tool` spans;
- `gen_ai.invoke_agent.duration`, `gen_ai.invoke_agent.inference_calls`, and `gen_ai.invoke_agent.tool_calls` for `invoke_agent` spans, counting only the invocation's direct child spans.

Dimensions are limited to the span's own standard attributes (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.tool.name`, `gen_ai.agent.name`) plus a bounded `error.type` for failed spans. When Admin pairing is active and no explicit metrics endpoint is configured, metrics are exported to the paired Admin's `/otlp/v1/metrics` endpoint with the pairing credential, mirroring the trace pairing rules.

## Phase-3 trusted propagation and local Sub-Agent spans

Authenticated A2A propagation, local Sub-Agent child spans, trusted MCP propagation, and explicitly trusted Web reverse-proxy ingress are Phase-3 runtime boundaries.

- A2A propagates only W3C `traceparent` / `tracestate` across authenticated UAG-controlled hops. Baggage is not propagated, and trace metadata never affects authentication, authorization, identity, scope, or session validity.
- Local Sub-Agent execution opens one canonical `invoke_agent <sub-agent>` child span at the existing `tools.context.set_active_sub_agent()` / `reset_active_sub_agent()` boundary.
- Sub-Agent spans always inherit the current process-local context and never force a new root. `run_sub_agent_chain` therefore produces one logical Agent span per step, while parallel tool execution inherits ContextVars through the existing `submit_with_current_context()` path.
- `parallel_edits` runs its agents in threads with a copied context, so each opens its own `invoke_agent parallel_editor` span below the tool's `execute_tool` span. When all have ended, the tool span gets one event `uag.parallel_edits.finished` with counts only (`tasks`, `done`, `overlapping`, `unfinished`, `stopped`); the structured log gets the same as `parallel_edits.finished`. Titles, instructions and paths are not exported.
- A stop by the user (`KeyboardInterrupt` and other exceptions that are no `Exception`) leaves Sub-Agent and `chat` spans `UNSET` with the description `cancelled`, like the main Agent span, instead of `ERROR`. After a stop, the spans of `parallel_edits` agents can end later than the tool span: a request that is under way is not cut off.
- Sub-Agent LLM rounds open a `chat` span under that `invoke_agent` span (`tools/sub_agent_tool.py` `_sub_agent_chat_span`): one span per logical round with retries inside it, carrying provider/model, `gen_ai.conversation.id` when a turn is bound, and the round's reported token usage, so the parent agent span's inference counts include the sub-agent's own calls. Observability failures never break the round.
- Conversation translation calls (`translate.py`, off by default) open a `chat` span per call (`_translation_chat_span`): provider/model, `gen_ai.conversation.id` when a turn is bound, the response's reported token usage and `gen_ai.response.*` metadata, recorded on the span only so translation usage never enters the conversation's own usage accounting. A provider failure sets `error.type` on the span and is recorded in `llm_error_events` when the caller passes a core with an attached session; the translated-or-original text result is unchanged either way.
- The Sub-Agent span exports only bounded agent metadata such as `gen_ai.agent.name`. Task text, ContextPack bodies, run/task IDs, file scope, shared-store values, tool payloads, provider credentials, and model output are not span attributes.
- Exceptions are forwarded to the active Agent span without replacing or swallowing the original exception. Observability creation/close failures remain best-effort and must not alter Sub-Agent results.
- Active Sub-Agent tokens remain reset-compatible across hot reloads and with the older plain ContextVar-token form.
- MCP trace propagation is OFF by default and requires the explicit `trusted_trace_propagation=True` flag on a managed HTTP or stdio server.
- Trusted MCP propagation injects the current UAG-owned W3C `traceparent` / `tracestate` into MCP request `params._meta` in line with SEP-414 and the OpenTelemetry MCP semantic conventions. UAG deliberately omits baggage. SDK methods that accept `meta` receive it directly; paginated list methods that accept `params` receive a `PaginatedRequestParams` carrying the same `_meta`. Unsupported legacy signatures retain their previous behavior.
- Trusted MCP HTTP keeps the existing transport-level header propagation for compatibility. UAG-created HTTP clients remove pre-existing `traceparent`, `tracestate`, and `baggage` request headers before injecting the current UAG-owned W3C Trace Context; Authorization/OAuth headers are preserved and propagation failures are ignored.
- Trusted MCP stdio uses the same message-level `params._meta` carrier, so propagation is transport-independent. No HTTP-style headers are invented for stdio.
- Managed MCP configuration may opt an HTTP or stdio server into this trust boundary only with the exact JSON boolean `"trusted_trace_propagation": true`. Missing, false, string, or numeric values remain OFF. Direct `url` tool arguments cannot enable the trust flag.
- The process-local MCP HTTP session pool includes the trust flag in its cache key, so trusted and untrusted sessions for the same URL/headers/protocol mode are never reused across the propagation boundary.
- Web reverse-proxy propagation is OFF unless the raw socket peer captured before Uvicorn proxy-header rewriting matches `UAGENT_OTEL_TRUSTED_PROXY_CIDRS`. The value accepts explicit IP/CIDR entries only; one malformed entry fails the whole trust policy closed.
- Reverse-proxy trust never uses `X-Forwarded-For`, `Forwarded`, query parameters, cookies, or message JSON. Once the socket peer is trusted, only `traceparent` and `tracestate` are copied into the worker's process-local context; baggage is never accepted.
- A WebSocket handshake carrier is single-use: it may parent only the first Agent execution started by that connection. Later turns return to fresh Agent roots, preserving one logical trace per user turn.
- The Web connection is authenticated and authorized before UAG resolves the trusted trace carrier. Trace metadata remains completely outside authentication, room/project policy, session revalidation, and Memory authorization.
- Operators enabling trusted proxy ingress must configure the proxy to strip or replace untrusted client trace headers before forwarding to UAG. A proxy that blindly preserves browser-supplied `traceparent` defeats the deployment trust assumption even though UAG correctly verifies the proxy peer.

Regression coverage for this slice is in `tests/test_observability_phase3_subagent.py`, `tests/test_observability_parallel_edits.py`, `tests/test_observability_phase3_a2a.py`, `tests/test_observability_phase3_mcp.py`, `tests/test_observability_phase3_mcp_config.py`, `tests/test_observability_phase3_trusted_ingress.py`, and `tests/test_observability_phase3_multi_instance.py`. The multi-instance regression uses independent OTel providers for an authenticated A -> B -> C A2A chain and verifies trace continuity, direct parentage, and exactly one canonical `invoke_agent` span per simulated UAG process.

## OTLP and standard OTel configuration

After UAG product-level activation is enabled, exporter/sampler behavior uses standard OTel environment settings.

Supported trace exporter values:

- `OTEL_TRACES_EXPORTER=otlp` (default when UAG OTel is enabled)
- `OTEL_TRACES_EXPORTER=none`

Supported metric exporter values:

- `OTEL_METRICS_EXPORTER=otlp` (default when UAG OTel is enabled)
- `OTEL_METRICS_EXPORTER=none`

Trace and metric initialization are failure-isolated. In particular, `OTEL_METRICS_EXPORTER=none` leaves tracing operational, and a metrics exporter initialization/recording failure must not disable tracing or fail Agent execution.

Supported OTLP protocols:

- `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` (default)
- `OTEL_EXPORTER_OTLP_PROTOCOL=grpc`
- signal-specific `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` and `OTEL_EXPORTER_OTLP_METRICS_PROTOCOL` override the generic protocol.

Normal OTel endpoint/header variables are passed through to the selected exporter, including `OTEL_EXPORTER_OTLP_ENDPOINT`, signal-specific endpoint variables, and the corresponding header variables. If neither a common nor signal-specific endpoint is configured (and no usable Admin trace pairing supplies one), UAG creates no exporter; it does not fall back to the SDK's implicit localhost endpoint.

After the first export failure, the affected trace or metric exporter is fail-stopped for the rest of the process, so later batches are discarded without further collector connection attempts.

`OTEL_SERVICE_NAME` defaults to `uagent` when absent.

Sampler handling supports the common standard values `always_on`, `always_off`, `traceidratio`, `parentbased_always_on`, `parentbased_always_off`, and `parentbased_traceidratio`, with `OTEL_TRACES_SAMPLER_ARG` used for ratio sampling.

## Dependency installation and failure isolation

OpenTelemetry stays outside the minimal install. When effective UAG OTel activation is ON, readiness uses the existing `_pip_auto.install_with_status()` mechanism. `UAGENT_AUTO_INSTALL=allow|prompt|off` remains authoritative.

Importing UAG by itself does not install OTel. Exporter/dependency/bootstrap failures fall back to the no-op backend and must never fail an Agent task. Metrics failures are isolated from the already-initialized trace provider.

## Privacy and content capture

Observability configuration is server/process controlled. Browser payloads, A2A messages, tool arguments, prompts, responses, memory content, artifacts, and file contents cannot enable tracing or content capture on their own.

`UAGENT_OTEL_CAPTURE_CONTENT` defaults to OFF. The OTel adapter applies a metadata allow/filter boundary before exporter submission. Authentication/session secrets and personal identity claims (OIDC subject, display name, email, groups) remain excluded even when content capture is enabled. Opaque scope identifiers (session, room, project, and principal IDs) are ordinary correlation metadata and may be exported, for example as `gen_ai.conversation.id`.

**GenAI semconv 1.44 content (breaking change):** The adapter does not export the
old UAG-specific content event. Reviewed `user_input` and `assistant_output`
are encoded as standard `gen_ai.input.messages` and `gen_ai.output.messages`
JSON-string span attributes on the canonical local `invoke_agent` span.
Reviewed tool arguments and results use `gen_ai.tool.call.arguments` and
`gen_ai.tool.call.result` JSON-string span attributes on `execute_tool`.
JSON strings are permitted by the GenAI spec where the Python OTel SDK cannot
represent arbitrarily nested structured attributes. Messages have the standard
`role` / `parts` / `type=text` / `content` schema; only the final eligible
assistant reply is emitted, not spurious additional generation choices. A
plain-text tool result is wrapped as a JSON object. No content attributes
appear on `chat`, internal, provider SDK or remote spans. Filtering, bounded
budgets, credential redaction and independent explicit category opt-in are
unchanged. UAG Admin can persist reviewed content and Tool/image metadata in encrypted storage.
Reference: https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md


Phase 4A controlled content capture is runtime-bound and fail-closed:

- reviewed plain-text `user_input` and `assistant_output` may be emitted only on the canonical `invoke_agent` span;
- reviewed `tool_arguments` and ordinary `tool_result` content may be emitted only on the canonical `execute_tool` span;
- the initial reviewed tool adapters are the built-in `calculator` and `get_current_time`; `generate_image` additionally supplies its bounded built-in projection described below;
- tool capture requires the active runner to be the exact reviewed built-in `run_tool` implementation and its current `TOOL_SPEC` parameter schema to match the reviewed schema fingerprint;
- same-name external/plugin replacements, unsupported tools, schema drift, malformed values, disabled categories, and unreviewed provenance are omitted rather than generalized into capture;
- argument/result candidates are inspected only after bounded candidate admission, and rendered content is subject to per-field and per-span limits;
- package hot-reload paths restore the runtime tool-content boundary best-effort so observability does not change tool execution semantics.

## Phase 4B pseudonymous correlation

Phase 4B is separately opt-in and remains diagnostics-only. Core OTel and `UAGENT_OTEL_PSEUDONYMOUS_CORRELATION` must both be enabled, and `deployment_scope`, correlation credential name, and key version must pass the strict runtime validation before any pseudonym can be emitted.

The runtime reads the configured credential from `CredentialStore`. It does **not** create, overwrite, or auto-provision a missing credential. Missing credentials, store failures, wrong credential type/name/kind, malformed metadata, wrong purpose/version, or non-canonical key material fail closed and emit no correlation attributes. The normative Phase 4 contract still requires any separately UAG-provisioned correlation key to use an OS CSPRNG.

The generic `:credential set observability/correlation other` command is **not sufficient** for Phase 4B because it does not populate the required correlation metadata. Provision the credential from a trusted operator process with an OS CSPRNG and the exact configured credential name/version. For example:

```python
import base64
import secrets

from uagent.auth import Credential, CredentialKind, get_default_credential_store

key_name = "observability/correlation"
key_version = "v1"
raw_key = secrets.token_bytes(32)
encoded_key = base64.urlsafe_b64encode(raw_key).decode("ascii").rstrip("=")

get_default_credential_store().set(
    Credential(
        name=key_name,
        kind=CredentialKind.OTHER,
        secret=encoded_key,
        metadata={
            "purpose": "observability_pseudonym_v1",
            "key_version": key_version,
        },
    )
)
```

Do not print, log, trace, or otherwise expose `raw_key` or `encoded_key`. The `key_name` and `key_version` values must match the effective Phase 4B configuration. Key rotation is an operator action: provision a new independently generated 32-byte key together with a new version label, update the configured version to that label, and never rely on the runtime to create or rotate correlation keys.

Accepted key material is canonical unpadded base64url representing exactly 32 raw bytes. The pseudonym construction is the normative `uag-otel-pseudo-v1` length-framed HMAC-SHA-256 construction; UAG exports only the first 128 digest bits as 32 lowercase hexadecimal characters.

Only these correlation attributes may be attached, and only to the canonical locally owned `invoke_agent` span:

```text
uag.correlation.principal
uag.correlation.room
uag.correlation.project
uag.correlation.key_version
```

`uag.correlation.key_version` is emitted only with at least one pseudonym. Late-resolved `TurnContext` values attach through the same canonical Agent span, and attachment is idempotent so a span cannot mix key generations. `chat`, `execute_tool`, provider-SDK, internal, and remote spans do not repeat the correlation attributes.

Pseudonyms and version labels are observability metadata only. They are never authentication, authorization, routing, storage keys, Memory identity, credential selection, metric dimensions, baggage, resources, or ordinary-user trace-view fields. Raw principal/room/project identifiers and raw correlation key material are never exported by Phase 4B.

## Phase 4C provider SDK diagnostics

Phase 4C is separately opt-in and remains metadata-only. It is active only when core OTel is enabled and the resolved provider selector contains the exact logical provider ID being called. The selector vocabulary is closed to `openai` and `claude`; `claude` denotes the Anthropic SDK path and `anthropic` is not an alias.

For a selected provider call UAG creates at most one UAG-controlled child beneath the active canonical `chat` span:

```text
span name: provider_sdk
attribute: uag.provider.id = openai | claude
status: UNSET | OK | ERROR
```

The child contains no other attribute, event, link, or status description. Model names, URLs, request/response IDs, prompt/response/reasoning/tool bodies, headers, credentials, exception text/stacks, resource/instrumentation attributes, and vendor metadata are not exported. `semantic_mapping.py` closes the exported attribute set even if a caller accidentally supplies additional metadata.

Instrumentation is call-scoped at UAG-owned provider boundaries. Registry-backed OpenAI wraps only `ProviderRuntime.run()` beneath its canonical `chat`; legacy OpenAI and Claude wrap only their normalized provider call. UAG does not enable generic global provider or HTTP auto-instrumentation, and retries/streaming inside one logical round remain inside the one child rather than creating duplicate logical LLM spans.

Provider exceptions mark only the child status and are deliberately not forwarded through the child context manager as exception payloads. The original exception still propagates to the existing canonical `chat` boundary. Diagnostic setup, status, and close failures are best-effort and never alter provider requests, responses, retries, tools, or Agent execution.

See `DEVELOP_OBSERVABILITY_PHASE4C.md` for the focused implementation/operator notes and `tests/test_observability_phase4_provider_sdk.py` for regression coverage.

Never export raw values such as:

- Authorization/Cookie values, access/refresh/ID/session tokens, client secrets;
- OIDC subject/display name/groups and email addresses;
- prompt/response/reasoning/tool-result/memory/artifact/file bodies by default, except the explicitly enabled and reviewed Phase 4A content categories above;
- Memory/retrieval queries, Decision Log reasons, item IDs, memory IDs, or references.

## Web/OIDC boundary

OpenTelemetry observes authorized execution; it is not part of authentication or authorization.

For OIDC WebSocket connections:

1. Connection acceptance retains a non-exported server-side session revalidation handle.
2. Before every `make_turn()`, the authoritative OIDC session store is queried again.
3. Expired, revoked, missing, configuration-stale, or identity-changing sessions are denied before a trusted `TurnContext` is created.
4. Room/project/private-room access is rechecked with the live identity.
5. Only then may Agent execution begin.

Web Agent spans start as fresh OTel roots by default, which detaches them from arbitrary browser-provided `traceparent` / `tracestate`. A deployment may opt into reverse-proxy propagation with `UAGENT_OTEL_TRUSTED_PROXY_CIDRS`; only a matching raw socket peer captured before proxy-header rewriting may supply the single-use trusted W3C parent for the first worker Agent span. `X-Forwarded-For` is never a trust input, baggage is ignored, and trace metadata never affects identity or authorization.

## Phase 4D authorization-aware trace query

Phase 4D is implemented as an opt-in ordinary-user trace-query path. Core OpenTelemetry and
`UAGENT_OTEL_TRACE_QUERY_ENABLED` must both be enabled. The Web surface is intentionally
limited to:

```text
GET /api/observability/traces/{trace_id}
```

The route does not authorize from trace possession or telemetry backend metadata. It uses the
bounded process-local ownership index populated from UAG-owned canonical spans, then revalidates
the caller's current product authentication and room/project/private-session authorization before
and after backend work. Missing, expired, incomplete, unauthorized, or invalid ownership fails
closed without granting access from backend data.

Backend reads are deliberately separated from OTLP export. UAG does not reinterpret
`OTEL_EXPORTER_OTLP_ENDPOINT` as a query endpoint and does not ship a generic production query
adapter for Jaeger, Grafana Tempo, Elasticsearch, or other vendors. A trusted application
integration must bind a reviewed adapter to the exact active observability backend with
`install_trace_query_backend_adapter()`. Without a bound adapter, a fully authorized request
returns the fixed `trace_query_unavailable` result.

Ordinary-user responses use the closed `uag.trace_view.v1` projection and never expose raw
backend payloads, attributes, events, links, resource data, provider metadata, credentials, or
captured content. Query paging, decoded bytes, span counts, output counts, and total wall-clock
time are bounded by the Phase 4 contract.

See `DEVELOP_OBSERVABILITY_PHASE4D.md`,
`runtime/observability/trace_ownership_index.py`,
`runtime/observability/trace_ownership_runtime.py`, and
`runtime/observability/trace_query_projection.py` for the focused implementation contract.

Generic global provider/HTTP auto-instrumentation remains unsupported unless a future reviewed
contract explicitly adds it.

Paired Admin OTLP trace and metric exporters probe again with a new batch after a 30-second cooldown on failure. Failed/cooldown batches are dropped; no credential rotation or backlog replay occurs. Explicit other collectors retain the fail-stop policy.


### Standard OTel user attributes

With OTel enabled, canonical `invoke_agent` spans include `user.id` for an
authenticated turn and `user.name` when a verified login name is available.
CLI/GUI use the local OS account (`local:<hostname>:<username>` for `user.id`).
Web/A2A never substitute the server OS account for a remote user. OIDC uses the
verified `preferred_username` claim; enterprise verifiers may supply `username`.
Anonymous guests omit both fields. Existing pseudonymous-correlation mode omits
raw user attributes. No additional Admin setting or content-capture flag is
required for user attributes. Values are bounded to 512 characters, reject control
characters, and do not become metric labels or authorization inputs.

Web workers bind the supplied authenticated identity before entering the canonical
lifecycle span, including workers started in a fresh WebSocket thread. The binding
covers normal rounds and auto-pilot and is restored when the lifecycle exits.


### Tool and image-generation telemetry

All centralized Tool spans carry `gen_ai.tool.name` and the dispatch call ID as
`gen_ai.tool.call.id`. The built-in `generate_image` keeps the canonical
`execute_tool` span and adds provider/model, requested/generated image count,
size, quality and format (`uag.image.*` for image-specific metadata).
Existing content-capture categories `tool_arguments` and `tool_result` opt into
a reviewed projection of the prompt and the result (success, image count, opaque
artifact IDs). No image bytes/base64, file paths, download URLs, raw exceptions,
API keys or arbitrary result metadata are exported. Other unreviewed tools still
emit execution metadata without exporting their raw arguments/results.

The actual provider responses report input/output usage when present; multi-call
Responses/Meta requests sum the returned values. Streaming uses the final usage
observation once, not intermediate cumulative totals. Missing/invalid usage stays
absent; no token or monetary estimate is fabricated. Returned image-generation
errors mark the Tool span as ERROR, even if the runner returns an error string.
The instrumentation is best-effort and does not change Tool return values.

`img2img` and `audio_transcribe` do not run under the image-generation
observation above, but record provider-reported usage on their own Tool spans
through the same normalization (`record_active_tool_response_usage`): Gemini
`usage_metadata` and OpenAI/Azure response `usage` when the model returns it
(e.g. the gpt-4o transcription family; Whisper reports none). Calls within one
tool run accumulate. Providers billed per image/second/character that report
no token usage (Grok/Z.ai image generation, text-to-speech) leave the usage
attributes absent by design.

Grok SDK protobuf usage uses `prompt_tokens`/`completion_tokens`; only present
protobuf fields are admitted so default zeros do not become reported usage.
A Grok batch shares one request's usage across image wrappers and is counted once.
When an SDK explicitly reports `cost_usd`, the request totals are exported as
`uag.image.cost_usd`; zero is retained only when reported, not filled in for missing
costs. No rate lookup, inferred charge or currency conversion is performed.
