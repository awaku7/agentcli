# Environment Variables and Configuration

## Remote Web / A2A Sandbox defaults

Remote Web defaults to MXC ProcessContainer (`UAGENT_SANDBOX_MODE=auto`); trusted
local-only Web and CLI/GUI preserve Sandbox-off defaults. A2A treats MXC as
opt-in: with `UAGENT_SANDBOX_MODE` unset (or `--sandbox off`), the A2A server
starts without MXC and its tools run on the host. Set `UAGENT_SANDBOX_MODE=auto`
or `mxc` (or pass `--sandbox auto|mxc` to the A2A server) to run A2A tools
through the MXC backend; an opted-in startup initializes an already-installed
backend, does not prompt to install dependencies, and fails closed when the
backend is unavailable. Use `UAGENT_USE_TOOL=off` (or `--no-use-tool` for the
A2A server) for tool-less A2A startup.

```env
# Minimum isolation required by Remote ingress; default: container.
# Set to vm to require a future VM backend; current ProcessContainer fails closed.
UAGENT_REMOTE_SANDBOX_MIN_ISOLATION=container
```

The default ProcessContainer is not VM isolation and does not by itself mean
Enterprise E0 acceptance is complete. See [Remote Web / A2A MXC default policy](REMOTE_MXC_DEFAULT.md)
and [MXC Sandbox platform notes](SANDBOX_MXC.md).

`uag` uses environment variables to manage LLM provider credentials and control agent behavior. These variables are typically stored in a `.env` file in your current working directory.

## Session Store and unified policy

The Session Store is enabled by default and stores structured SQLite history for session search, tool auditing, and summaries. New JSONL persistence is disabled by default. Artifact payloads are stored under `<state-dir>/artifacts/` (normally `~/.uag/artifacts/`) so they remain addressable when a stored session is opened from another workdir.

```text
UAGENT_SESSION_STORE=1
UAGENT_SESSION_BACKEND=sqlite
# Unset: user state directory/sessions/sessions.sqlite3
UAGENT_SESSION_STORE_PATH=
UAGENT_MEMORY_BACKEND=sqlite
# Unset: user state directory/memory.sqlite3
UAGENT_MEMORY_DB=
# When set, the file must exist. Unset: enterprise-policy.yaml in the user state
# directory, if there is one.
UAGENT_POLICY_FILE=~/.uag/enterprise-policy.yaml
UAGENT_POLICY_LEVEL=read_only
# Set to 1 to write an LLM session summary when the CLI exits (default: 0).
# The exit waits for it. Session lists show keywords without it.
UAGENT_SUMMARY_ON_EXIT=0
# Set to 0 to turn off the word index behind keywords and inflected-form search.
UAGENT_SESSION_TERMS=1
# Set to 1 to enable the separate profile extraction during that summary.
UAGENT_PROFILE_ON_EXIT=0
```

### Time and breaks

```env
# Tell the LLM when each message was sent and how long after the previous turn (default: 0)
UAGENT_TIME_CONTEXT=0
```

When on, the LLM gets this line before each user message. It does not appear on the screen or in
search, memory and exports.

```text
[time] 2026-12-30 09:15 +09:00 (Wed); 14h 32m since the previous turn ended
```

The break is given from 5 minutes on. Messages from remote peers, such as A2A clients and paired
devices, are given in UTC, so this computer's time zone is not disclosed. On the Web, the time is
that of the sender's browser. The time is fixed when
the message is sent and never changes, so prompt caches keep working. Messages from before you
turned it on have no time. When you turn it off again, recorded times are not sent either.

### Memory projection and evaluation (default-on)

Turn projection is enabled by default. Strict scope is disabled by default, so
the project ranks results instead of excluding records. For how this is tested,
see [`MEMORY_EVALUATION.md`](MEMORY_EVALUATION.md).

```env
# Read-only shadow retrieval diagnostics (default: 0)
UAGENT_MEMORY_SHADOW_RETRIEVAL=0
# Turn-local memory projection (default: 1)
UAGENT_MEMORY_PROJECTION=1
# Reject records whose project boundary cannot be verified (default: 0)
UAGENT_MEMORY_STRICT_SCOPE=0
# Optional explicit owner/project overrides
# Owner falls back to the current OS login ID when unset.
UAGENT_MEMORY_OWNER=
UAGENT_MEMORY_PROJECT=
# Idle gap in minutes after which a new turn first consolidates the
# previous span (default: 10)
UAGENT_MEMORY_IDLE_GAP_MIN=10
# Projection limits
UAGENT_MEMORY_PROJECTION_CHARS=4000
UAGENT_MEMORY_PROJECTION_MAX_CANDIDATES=20
UAGENT_MEMORY_GUIDANCE_CHARS=1200
```

`UAGENT_MEMORY_OWNER` is optional. When unset, new Memory writes use the current
OS login ID as the local V2 owner; on Windows, `USERDOMAIN\\username` is used
when available. Owner-less legacy records are treated as belonging to that local
owner at projection time without rewriting the stored record.

`UAGENT_MEMORY_PROJECT` is the canonical project override. If unset, saving and
projection use the same `UAGENT_WORKDIR`/current-directory basis. Missing legacy
project metadata is not inferred; the project only ranks projection results
(current project first) and never excludes a record by itself. Set
`UAGENT_MEMORY_STRICT_SCOPE=1` to restore the former strict exclusion of
project-mismatched or project-unknown records, and
`UAGENT_MEMORY_PROJECTION=0` to disable projection entirely.

Normally configure only `UAGENT_POLICY_FILE`. `UAGENT_POLICY_LEVEL` is an optional development-time restriction.

## OpenTelemetry observability

OpenTelemetry support is opt-in and disabled by default. CLI flags override the environment:

```text
uag --otel                     # metadata-only Agent/LLM/Tool spans
uag --otel --otel-content      # also capture reviewed conversation/Tool content
uag --no-otel                  # disable all observability
```

The process-level activation fallback is:

```env
# Core OpenTelemetry activation (default: 0)
UAGENT_OTEL_ENABLED=1

# Standard OpenTelemetry exporter configuration
OTEL_SERVICE_NAME=uagent
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=otlp

# Optional sampling
# OTEL_TRACES_SAMPLER=parentbased_traceidratio
# OTEL_TRACES_SAMPLER_ARG=0.1
```

When `UAGENT_OTEL_ENABLED=1` is effective, missing `opentelemetry-api`,
`opentelemetry-sdk`, and `opentelemetry-exporter-otlp` packages use the normal
`UAGENT_AUTO_INSTALL=allow|prompt|off` policy. Merely setting `OTEL_*` variables does
not enable uag observability or trigger dependency installation.

Advanced Phase 4 diagnostics are independently opt-in: controlled content capture,
pseudonymous correlation, provider SDK diagnostics, and authorization-aware trace query.
The launcher offers no further OTel flags. Advanced operator environment and programmatic
settings, accepted values, defaults, limits, precedence, and failure behavior are defined in the
[OpenTelemetry Phase 4 Normative Contract](design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md#2-configuration-contract).
Keep that contract as the single source of truth rather than duplicating its settings matrix here.

Phase 3 trusted Web reverse-proxy trace ingress remains separately configured with
`UAGENT_OTEL_TRUSTED_PROXY_CIDRS`; see the OpenTelemetry design for the trust model.

See [UAG OpenTelemetry Integration Design](design/UAG_OPENTELEMETRY_DESIGN.md) for the architecture
and rollout/status details.

## Image generation diagnostics

Internal image-generation diagnostics are disabled by default. Enable them explicitly only when troubleshooting the Meta Model API image workflow.

```env
# Image-generation diagnostics (default: 0)
UAGENT_IMG_GENERATE_DEBUG=1
# Save image-response metadata (default: 0)
UAGENT_IMG_GENERATE_SAVE_META=1
```

With `UAGENT_IMG_GENERATE_DEBUG=1`, Meta image generation and `img2img` continuation diagnostics—including whether the `response_id` continuation was used—are emitted. Leave this unset or set it to `0` during normal operation.

## Tool display

Three display modes are available. None of them prints the raw tool result.
Mode `2` is the default for CLI, Web, and GUI.

```env
# Default: 2 (localized pre-execution action line)
UAGENT_SHOW_TOOL_RESULTS=2
```

| Value | Behavior |
|---|---|
| `0` or unknown | Classic `[TOOL] <ts> name=<tool> args=<masked-json>` trace before execution. No result line. |
| `1` | The classic trace plus a masked `[TOOL-RESULT] ... summary=<derived>` line after execution. |
| `2` (default) | A localized action line before execution; no result line. Tools without a describer use a short generic action/target summary. |

Mode `2` example (CLI, `UAGENT_LANG=ja`):

```
[TOOL] 2026-10-27 16:02:11 core.py を読み取ります
```

The line appears before the confirmation prompt and before the tool runs.
In Web, the same masked description appears as a room-scoped tool message in the
conversation (without the CLI timestamp); it is not added to LLM history.
Free-form payloads are shown by size rather than contents, and secrets are
masked. Displayed text is flattened and limited to 400 characters. A tool may
suppress its trace with `emit_tool_trace=false`; `human_ask` remains suppressed
in every mode.

The mode `1` result line contains the tool name, status, call ID, a masked
summary limited to 400 characters, and an `artifact_ref` when available.

## Agent Skills

uag finds skills (directories with a `SKILL.md`) in these places, highest
precedence first. When two skills have the same name, the first one wins.

1. `UAGENT_SKILLS_DIRS`: extra skill directories, separated by the OS path
   separator (`:` on Linux/macOS, `;` on Windows).
1. The current project (only when it is trusted, see below): `./.agents/skills`,
   `./.uag/skills`, `./skills`, `./.claude/skills`, `./.cursor/skills`,
   `./.github/skills`, and the `skills` directories of plugins under
   `./.uag/plugins/` and `./.claude/plugins/`.
1. Your home directory: `~/.agents/skills`, `~/.uag/skills`, `~/skills`,
   `~/.claude/skills`, and the `skills` directories of plugins under
   `~/.uag/plugins/` and `~/.claude/plugins/`.

`.agents/skills` is the location shared by clients that support the Agent
Skills standard.

**Project trust.** A repository could otherwise add instructions without your
consent, so a project's skills are loaded only after you trust it:

```text
:skills trust      # trust the current project (and its subdirectories)
:skills untrust    # stop trusting it
:skills trusted    # list trusted projects
```

Trusted projects are stored in `trusted_skill_projects.json` in the state
directory (`~/.uag`, or `UAGENT_STATE_DIR`). The home directory is always
trusted, and in embedded mode (`--embedded`) the current project is trusted
without `:skills trust`. When an untrusted project has skills, uag shows a notice once. In a
Web room, these commands act on the room's working directory.

**Running a skill by name.** `:skills <name> [request]` runs a skill
directly (after the usual confirmation); a plugin's skill is
`<plugin>:<skill>`. `:<name> [request]` is a shortcut for the same thing, but
only when no command has that name: commands always take precedence, so a
skill can never change what a command such as `:rm` does. `:skills` lists a
skill whose shortcut is taken by a command with a hint on how to run it.
Text after the name is sent as your request once the skill is applied.
Tab completion in the CLI (`:skills <Tab>`, `:<Tab>`) and the Web command
picker offer these names.

**Who may run a skill.** Two frontmatter fields from Claude Code are
honored:

- `disable-model-invocation: true`: only you run the skill (`:skills`). It is
  left out of the list sent to the model, and the model cannot load it.
- `user-invocable: false`: only the model uses the skill. It is hidden from
  `:skills` and its shortcut.

**Skill list at session start.** At the start of a session uag tells the
model the name, description and location of each skill, so it can load a
matching skill on its own (`skills_load`). Only the skill's body is loaded
then, and its bundled files only when needed. A skill the model loads is
handled like one you pick with `:skills`: its instructions are kept whole
through history shrinking and compaction while it is active, and loading it
again does not send them twice. While the list is sent,
`skills_load` and `skills_read_file` are loaded automatically, also in
embedded mode.

- `UAGENT_SKILLS_CATALOG`: Set to `0` to stop sending the list (default: on).
  The list is also left out when tools are off (`--no-use-tool`,
  `UAGENT_USE_TOOL=0`, `:tools off`) and in Sandbox mode.
- `UAGENT_SKILL_INJECTION`: How `:skills` adds a skill you pick. Default
  `user`: as this turn's user message. `system`: as a system message (the
  earlier behavior).

## Setup Wizard

The easiest way to configure your environment is by running the interactive setup wizard:

```bash
uag_setup
# or
python -m uagent.setup_cli
```

### Automatic Setup

If required environment variables (such as provider settings) are missing when you start `uag`, the system will **automatically launch the setup wizard**. Once completed, your settings are encrypted and saved to `.env.sec`, and the agent will be ready to use.

______________________________________________________________________

### 1. Provider selection

- `UAGENT_PROVIDER` (required): LLM provider name.
  Supported values: `azure`, `openai`, `pfn`, `bedrock`, `openrouter`, `perplexity`, `ollama`, `llama_cpp`, `vllm`, `muse_inference`, `gemini`, `vertexai`, `claude`, `grok`, `nvidia`, `deepseek`, `zai`, `alibaba`, `moonshot`, `mimo`, `lmstudio`, `minimax`, `hf`, `novita`, `sakana`, `sakura`, `together`, `inception`, `vercel`, `meta`, `foundry_local`, `sarashina`.
- `UAGENT_USE_TOOL`: Set to `0`, `false`, `no`, or `off` to disable tool sending to LLM.

#### Azure OpenAI

Required if `UAGENT_PROVIDER=azure`:

- `UAGENT_AZURE_BASE_URL` (required)
- `UAGENT_AZURE_DEPNAME` (required): deployment / model name
- `UAGENT_AZURE_API_KEY` (required)
- `UAGENT_AZURE_API_VERSION` (required, e.g. `2025-03-01-preview`)

#### OpenAI / PFN

Required if `UAGENT_PROVIDER=openai`:

- `UAGENT_OPENAI_API_KEY` (required)
- `UAGENT_OPENAI_BASE_URL` (optional, default: `https://api.openai.com/v1`)
- `UAGENT_OPENAI_DEPNAME` (optional, default: `gpt-6-luna`)

##### PFN (Preferred Networks / PLaMo)

PLaMo provides an OpenAI-compatible Chat Completions API and is available as the dedicated `pfn` provider.

```bat
set UAGENT_PROVIDER=pfn
set UAGENT_PFN_API_KEY=<PLaMo API key>
set UAGENT_PFN_BASE_URL=https://api.platform.preferredai.jp/v1
set UAGENT_PFN_DEPNAME=plamo-3.0-prime
set UAGENT_RESPONSES=0
```

`UAGENT_PFN_BASE_URL` is optional. PLaMo exposes `/v1/chat/completions`, not the Responses API, so keep `UAGENT_RESPONSES=0`. Tool calling and streaming use the OpenAI-compatible Chat Completions implementation.

#### Bedrock

Used if `UAGENT_PROVIDER=bedrock`. Bedrock has three routes selected by `UAGENT_BEDROCK_API`; the default is the AWS-native Converse API. See the [Bedrock guide](BEDROCK.md) for setup steps, authentication details, and troubleshooting.

- `UAGENT_BEDROCK_API` (optional, default: `converse`): `converse` for the Converse API, `messages` for the InvokeModel Messages route (aliases: `anthropic`, `anthropic_messages`), or `gateway` for the OpenAI-compatible gateway route (aliases: `responses`, `openai`, `chat`, `chat_completions`). Unknown values fall back to `converse` with a startup warning.
- `UAGENT_BEDROCK_DEPNAME` (optional, default: `global.openai.gpt-6-luna`): model ID, e.g. `us.anthropic.claude-sonnet-4-20250514`.
- `UAGENT_BEDROCK_API_KEY` (optional on the Converse and Messages routes; required on the gateway route): Bedrock API key, sent as a bearer token. On the AWS-native routes it is used instead of AWS credentials; there is no need to set `AWS_BEARER_TOKEN_BEDROCK` manually.
- `UAGENT_BEDROCK_REGION` (required on the Converse and Messages routes unless a region resolves elsewhere): falls back to `AWS_REGION`, `AWS_DEFAULT_REGION`, then the active AWS profile's region. Without an API key, credentials come from the standard AWS credential chain.
- `UAGENT_BEDROCK_PROFILE` (optional): AWS profile for the Converse and Messages routes, used instead of `AWS_PROFILE`. Not used with an API key.
- `UAGENT_BEDROCK_BASE_URL` (optional; required on the gateway route): endpoint override. On the Converse route it becomes the bedrock-runtime endpoint (VPC endpoints, proxies); it is not used on the Messages route.

#### OpenRouter

Required if `UAGENT_PROVIDER=openrouter`:

- `UAGENT_OPENROUTER_API_KEY` (required)
- `UAGENT_OPENROUTER_DEPNAME` (optional, default: `openai/gpt-6-luna`)
- `UAGENT_OPENROUTER_BASE_URL` (optional, default: `https://openrouter.ai/api/v1`)
- `UAGENT_OPENROUTER_FALLBACK_MODELS` (optional): comma-separated models, used only when the model is `openrouter/auto`.
- `UAGENT_OPENROUTER_API` (optional): `messages` selects the Anthropic Messages API.
- `UAGENT_OPENROUTER_MESSAGES_BASE_URL` (optional, default: `https://openrouter.ai/api`): base URL of that route.

#### Perplexity Orchestrator API

Required if `UAGENT_PROVIDER=perplexity`:

- `UAGENT_PERPLEXITY_API_KEY` (required; `PERPLEXITY_API_KEY` is also accepted)
- `UAGENT_PERPLEXITY_BASE_URL` (optional, default: `https://api.perplexity.ai/orchestrator/v1`)
- `UAGENT_PERPLEXITY_DEPNAME` (optional, default: `perplexity/kimi-k3`)

The Orchestrator API supports OpenAI Chat Completions and Responses. Set `UAGENT_RESPONSES=1` to use Responses; it is stateless, so UAG sends the full conversation rather than `previous_response_id` or `store=true`. Orchestrator is currently in private preview and requires an enabled Perplexity API account. The old `/router/v1` remains supported by the vendor.

#### Inception Labs / Mercury

Required if `UAGENT_PROVIDER=inception`:

- `UAGENT_INCEPTION_API_KEY` or `INCEPTION_API_KEY` (required)
- `UAGENT_INCEPTION_BASE_URL` (optional, default: `https://api.inceptionlabs.ai/v1`)
- `UAGENT_INCEPTION_DEPNAME` (optional, default: `mercury-3`)
- `UAGENT_INCEPTION_TEMPERATURE` (optional, clamped to `0.5..1.0`)
- `UAGENT_INCEPTION_DIFFUSING` (optional: `1` enables diffusion snapshots; default: `1` for Inception)

Inception uses the OpenAI-compatible Chat Completions API. The model-specific reasoning levels are `low`, `medium`, and `high`; streaming is supported.

#### Ollama

Required if `UAGENT_PROVIDER=ollama`:

- `UAGENT_OLLAMA_DEPNAME` (optional, default: `llama3.3`)
- `UAGENT_OLLAMA_BASE_URL` (optional, default: `http://localhost:11434/v1`)
- `UAGENT_OLLAMA_API_KEY` (optional, default: `dummy`)
- `UAGENT_OLLAMA_TIMEOUT_SEC` (optional, default: `60`)
- `UAGENT_OLLAMA_TEMPERATURE` (optional, default: `0.7`): when unset, `UAGENT_TEMPERATURE` is tried before this default.
- `UAGENT_OLLAMA_TOP_P` (optional, default: `0.9`): when unset, `UAGENT_TOP_P` is tried before this default.
- `UAGENT_OLLAMA_TOP_K` (optional, default: `40`)
- `UAGENT_OLLAMA_REPEAT_PENALTY` (optional, default: `1.1`)
- `UAGENT_OLLAMA_KEEP_ALIVE` (optional, default: `5m`)
- `UAGENT_OLLAMA_NUM_CTX` (optional, default: `8192`)

#### llama.cpp / llama-server

Required when `UAGENT_PROVIDER=llama_cpp`:

- `UAGENT_LLAMA_CPP_BASE_URL` (required, default: `http://localhost:8080/v1`)
- `UAGENT_LLAMA_CPP_DEPNAME` (optional, default: `local-model`)
- `UAGENT_LLAMA_CPP_API_KEY` (optional, default: `dummy`)
- `UAGENT_LLAMA_CPP_TIMEOUT_SEC` (optional, default: `120`)
- `UAGENT_LLAMA_CPP_TOP_K` (optional): Restricts sampling to the top K candidate tokens. Smaller values are more conservative; unset uses the llama-server default.
- `UAGENT_LLAMA_CPP_MIN_P` (optional): Removes tokens whose probability is below this fraction of the most likely token. Higher values narrow the candidate set; unset uses the llama-server default.
- `UAGENT_LLAMA_CPP_REPEAT_PENALTY` (optional): Penalizes tokens that have already appeared. `1.0` disables the penalty; higher values suppress repetition more strongly. Unset uses the llama-server default.
- `UAGENT_LLAMA_CPP_FORMAT` (optional): set to `json` or a JSON Schema to request structured output through `response_format`.
- `UAGENT_LLAMA_CPP_GRAMMAR` (optional): set a llama-server GBNF grammar string. If combined with `FORMAT`, server compatibility rules apply.

These values are sent as llama-server `extra_body` sampling parameters. Invalid values and values less than or equal to zero are not sent.

The llama.cpp integration currently uses Chat Completions. Keep `UAGENT_RESPONSES=0` unless a compatible proxy/server is configured.

#### vLLM

Required if `UAGENT_PROVIDER=vllm`:

- `UAGENT_VLLM_DEPNAME` (required): exact model ID exposed by vLLM at `/v1/models` (or the `--served-model-name` value).
- `UAGENT_VLLM_BASE_URL` (optional, default: `http://localhost:8000/v1`)
- `UAGENT_VLLM_API_KEY` (optional; `VLLM_API_KEY` is also accepted; set it when the server uses `--api-key`; otherwise UAG sends `dummy`)
- `UAGENT_VLLM_TIMEOUT_SEC` (optional, default: `120`)
- `UAGENT_VLLM_PROPS_TIMEOUT_SEC` (optional; `/v1/models` context metadata lookup timeout, default: `5` seconds)
- `UAGENT_VLLM_TEMPERATURE` (optional; otherwise the shared `UAGENT_TEMPERATURE` is used)

UAG uses the vLLM OpenAI-compatible Responses API only when llmcapa confirms support for the configured model; otherwise it uses Chat Completions. Set `UAGENT_RESPONSES=0` to force Chat Completions. A `previous_response_id` continuation is tried on the first real follow-up: if the server rejects it, UAG retries with full conversation history and remembers the negative result until the UAG process restarts. vLLM's Responses store can be enabled with `VLLM_ENABLE_RESPONSES_API_STORE=1`; stored responses remain in memory. Vision remains unavailable through this provider adapter; structured-output routing is gated by llmcapa model metadata. Tool calls require a compatible model and a vLLM tool-call parser; start the server with `--enable-auto-tool-choice` and a model-appropriate `--tool-call-parser` when using tools. See [vLLM provider setup](VLLM.md) for a server example and security notes.

#### muse-inference (Meta Muse Glimmer)

[muse-inference](https://github.com/meta-models/muse-inference) runs Meta's Muse Glimmer models on your own machine (Apple silicon, or Linux with an NVIDIA or AMD GPU). Start the server first; UAG does not start it or download models:

```sh
muse-inference pull glimmer_1_5
muse-inference serve
```

`UAGENT_PROVIDER=muse_inference` is the only required setting (`muse-inference` is also accepted):

- `UAGENT_MUSE_INFERENCE_BASE_URL` (optional, default: `http://127.0.0.1:8000/v1`). `MUSE_INFERENCE_BASE_URL`, which `muse-inference serve <script>` sets, is used when this is unset.
- `UAGENT_MUSE_INFERENCE_DEPNAME` (optional, default: `glimmer_1_5`): must match the ID from `/v1/models`. Use `muse-glimmer-30B` for Glimmer 1.0.
- `UAGENT_MUSE_INFERENCE_MAX_IMAGES` (optional, default: `0`): images allowed per request. The default Mac and CUDA checkpoints are text-only. With a `text-vision` checkpoint on Mac or CUDA, set up to `8`; with a `.ptn` model (ROCm), set `1`. Older images over the limit are replaced with a short note.
- `UAGENT_MUSE_INFERENCE_TEMPERATURE` (optional; otherwise `UAGENT_TEMPERATURE`, then the server default)
- `UAGENT_MUSE_INFERENCE_TIMEOUT_SEC` (optional, default: `300`)
- `UAGENT_MUSE_INFERENCE_PROPS_TIMEOUT_SEC` (optional, default: `5`): timeout for reading the context length from `/v1/models`.
- `UAGENT_MUSE_INFERENCE_API_KEY` (optional): only for a proxy that checks a key. The server itself has no authentication.

UAG uses Chat Completions; the server has no Responses API and no JSON output mode. Muse cannot turn reasoning off, so `UAGENT_REASONING=off` and `minimal` are sent as `low`. `max` is sent as `xhigh`, and Glimmer 1.0 is limited to `high`.

#### Google Gemini

Required if `UAGENT_PROVIDER=gemini`:

- `UAGENT_GEMINI_API_KEY` (required)
- `UAGENT_GEMINI_DEPNAME` (optional, default: `gemini-4-hydrogen`)
- `UAGENT_GEMINI_API_MODE` (optional): override transport with `generate_content` or `interactions`. If unset, llmcapa selects Interactions only when it marks the configured model/provider as supported; otherwise GenerateContent is used.

#### Google Vertex AI

When `UAGENT_PROVIDER=vertexai`:

- `UAGENT_VERTEXAI_DEPNAME` (required)
- `UAGENT_VERTEXAI_API_KEY` (optional when using IAM/ADC)
- `UAGENT_VERTEXAI_PROJECT` (optional when the project is supplied by
  `GOOGLE_CLOUD_PROJECT` or ADC)
- `UAGENT_VERTEXAI_LOCATION` (optional; defaults to `global` for project/IAM/ADC
  authentication)
- `UAGENT_GOOGLE_CREDENTIALS` (optional): Path to Google Cloud service-account
  credentials. `GOOGLE_APPLICATION_CREDENTIALS` and gcloud ADC are also
  supported.
- `UAGENT_GEMINI_API_MODE` (optional): override transport with `generate_content` or `interactions`. If unset, llmcapa selects Interactions only when it marks the configured model/provider as supported; otherwise GenerateContent is used. In Vertex AI Express mode (API key without a project), GenerateContent is always used, because the Interactions API needs a project.

Image analysis, image generation and editing, transcription and embeddings use
the same project, location and credentials when no API key is set. Embeddings
need `UAGENT_VERTEXAI_PROJECT` or a credentials file; a `gcloud` login alone is
not detected for them. The startup line shows the project and location in use;
with an API key only, the location is shown as `(not used)`.

If no location is explicitly configured, a 404 from the default Vertex AI location
triggers retries in the other locations listed for the model by llmcapa. A
successful fallback location is remembered for that model for the current
process. Explicitly setting a location disables this automatic fallback.
API-key-only Express mode leaves the location unset, even when one is configured.

The API-mode setting applies to the main Gemini/Vertex chat and tool-call path.
When it is unset, llmcapa's `interactions_api` capability for the exact model
and provider selects Interactions; unknown or unsupported entries retain the
GenerateContent API. An explicit `interactions` setting requests Interactions,
but catalogued models marked unsupported are still rejected.
`interactions` uses the Google GenAI Interactions API in stateless mode
(`store=false`), keeping conversation history in UAG. Use a model listed for
Interactions by the selected provider. Interactions responses are buffered
before UAG renders them; `requires_continuation` responses are resumed using the
returned continuation token, up to 16 follow-up requests. The Interactions
adapter currently maps image and audio attachments; video and document
attachments are not yet supported. The existing `generate_content` mode retains
its current streaming and cache behavior. Other Google-backed tools keep using
their own configured API paths.

#### Claude (Anthropic)

Required if `UAGENT_PROVIDER=claude`:

- `UAGENT_CLAUDE_API_KEY` (required)
- `UAGENT_CLAUDE_DEPNAME` (optional, default: `claude-sonnet-5-5`)

#### Grok

Required if `UAGENT_PROVIDER=grok`:

- `UAGENT_GROK_API_KEY` (required)
- `UAGENT_GROK_BASE_URL` (optional, default: `https://api.x.ai/v1`)
- `UAGENT_GROK_DEPNAME` (optional, default: `grok-4.7`)

#### NVIDIA

Required if `UAGENT_PROVIDER=nvidia`:

- `UAGENT_NVIDIA_API_KEY` (required)
- `UAGENT_NVIDIA_BASE_URL` (optional, default: `https://integrate.api.nvidia.com/v1`)
- `UAGENT_NVIDIA_DEPNAME` (optional, default: `nvidia/nemotron-3-nano-30b-a3b`)

#### DeepSeek

Required if `UAGENT_PROVIDER=deepseek`:

- `UAGENT_DEEPSEEK_API_KEY` (required)
- `UAGENT_DEEPSEEK_BASE_URL` (optional, default: `https://api.deepseek.com`)
- `UAGENT_DEEPSEEK_DEPNAME` (optional, default: `deepseek-flash`)
- `UAGENT_DEEPSEEK_API` (optional): `messages` selects the Anthropic Messages API.
- `UAGENT_DEEPSEEK_MESSAGES_BASE_URL` (optional, default: `https://api.deepseek.com/anthropic`): base URL of that route.
- `UAGENT_DEEPSEEK_TEMPERATURE` (optional, default: `0.2`)
- `UAGENT_DEEPSEEK_TOP_P` (optional, default: `1.0`)
- `UAGENT_DEEPSEEK_PRESENCE_PENALTY` (optional, default: `0.0`)
- `UAGENT_DEEPSEEK_FREQUENCY_PENALTY` (optional, default: `0.0`)

The four sampling settings are sent only when thinking is disabled.

#### Z.AI (Zhipu AI)

Required if `UAGENT_PROVIDER=zai`:

- `UAGENT_ZAI_API_KEY` (required): Zhipu AI API key.
- `UAGENT_ZAI_BASE_URL` (optional, default: `https://api.z.ai/api/paas/v4/`).
- `UAGENT_ZAI_DEPNAME` (optional, default: `glm-5.3`).

#### Alibaba Cloud (Qwen)

Required if `UAGENT_PROVIDER=alibaba`:

- `UAGENT_ALIBABA_API_KEY` (required)
- `UAGENT_ALIBABA_BASE_URL` (optional)
- `UAGENT_ALIBABA_DEPNAME` (optional, default: `qwen3.7-plus`)

#### Moonshot (KIMI)

Required if `UAGENT_PROVIDER=moonshot`:

- `UAGENT_MOONSHOT_API_KEY` (required)
- `UAGENT_MOONSHOT_BASE_URL` (optional, default: `https://api.moonshot.cn/v1`)
- `UAGENT_MOONSHOT_DEPNAME` (optional, default: `kimi-k3.1-pro`)

#### Xiaomi MiMo

Required if `UAGENT_PROVIDER=mimo`:

- `UAGENT_MIMO_API_KEY` (required)
- `UAGENT_MIMO_BASE_URL` (optional)
- `UAGENT_MIMO_DEPNAME` (optional, default: `mimo-v2.6-pro`)

#### LM Studio

Required if `UAGENT_PROVIDER=lmstudio`:

- `UAGENT_LMSTUDIO_TRANSPORT` (optional: `sdk`, `chat`, or `responses`; default: `responses`; overrides `UAGENT_RESPONSES`)
- `UAGENT_LMSTUDIO_BASE_URL` (optional, default: `http://localhost:1234/v1`)
- `UAGENT_LMSTUDIO_DEPNAME` (optional, default: `local-model`)

`UAGENT_LMSTUDIO_TRANSPORT` options:

- `responses`: OpenAI-compatible `POST /v1/responses` (default; requires LM Studio 0.3.29 or newer)
- `chat`: OpenAI-compatible `POST /v1/chat/completions`
- `sdk`: LM Studio Python SDK (`lmstudio`, chat/prediction path only). The package is installed automatically only when this option is selected.

The LM Studio SDK transport does not use `UAGENT_RESPONSES` or `previous_response_id`; use `chat` or `responses` when those OpenAI-compatible features are required. LM Studio does not require an API key.

#### DeepL translation

Used by `translate_text` when `provider=deepl`, or automatically when `provider=auto` and a DeepL key is configured. The `deepl` Python package is installed on demand or can be installed through the `tools` optional dependency.

- `UAGENT_DEEPL_AUTH_KEY` (optional): DeepL API authentication key.
- `DEEPL_AUTH_KEY` / `DEEPL_API_KEY` (optional aliases): accepted for compatibility.

Provider selection for `translate_text`:

- `auto`: use DeepL when a key and a supported target are available; otherwise use Google Translate.
- `deepl`: require DeepL and fail clearly for unsupported targets.
- `google`: force Google Translate.

DeepL locale mappings include `fil` → `TL` (Tagalog), `zh_CN` → `ZH-HANS`,
`zh_TW` → `ZH-HANT`, and regional English/Portuguese source codes are normalized
for source-language requests. See the official language list:
<https://developers.deepl.com/docs/getting-started/supported-languages>

#### Google Cloud Settings

Used by Gemini / Vertex AI features that need Google Cloud access.

- `UAGENT_GOOGLE_CREDENTIALS`: Path to Google Cloud service account JSON or JSON string (optional).
- `UAGENT_GOOGLE_LOCATION`: Google Cloud location/region (e.g. `asia-northeast1`).

#### AWS / GCP / Azure management tools

AWS tool (`aws_api`):

- `UAGENT_AWS_ACCESS_KEY_ID` (optional)
- `UAGENT_AWS_SECRET_ACCESS_KEY` (optional)
- `UAGENT_AWS_SESSION_TOKEN` (optional)
- `UAGENT_AWS_PROFILE` (optional)
- `UAGENT_AWS_REGION` (optional)

GCP tool (`gcp_api`):

- `UAGENT_GCP_CREDENTIALS_FILE` (optional): path to a service-account JSON file. If omitted, Google Application Default Credentials are used.

Azure tool (`azure_api`):

- `UAGENT_AZURE_TENANT_ID` (for service-principal authentication)
- `UAGENT_AZURE_CLIENT_ID` (for service-principal authentication)
- `UAGENT_AZURE_CLIENT_SECRET` (for service-principal authentication)
- `UAGENT_AZURE_SUBSCRIPTION_ID` (required)

If the Azure service-principal values are incomplete, Azure CLI authentication via `az login` is used. Write APIs execute only when `confirm_write=true` is explicitly provided.

#### Web search and UCP tools

- `UAGENT_DDG_SSL_VERIFY` (optional, default: on): `0` turns off TLS certificate checks in `search_web`. Tampering is then not detected, so use it only when needed.
- `UAGENT_UCP_AGENT_PROFILE_URL` (required for UCP requests): public URL of your platform profile.
- `UAGENT_UCP_PAYMENT_CREDENTIAL_TOKEN` (optional): token used to complete a payment. Keep it in `.env.sec`.
- `UAGENT_UCP_AP2_KEY_FILE` (optional): private key (PEM) for AP2 signing; `UAGENT_UCP_DEFAULT_KEY_FILE` is used when it is unset.
- `UAGENT_UCP_CACHE_TTL` (optional, default: `300`): cache lifetime in seconds.

The earlier names without `UAGENT_` still work. The `UAGENT_` name wins when both are set.

#### MiniMax

Required if `UAGENT_PROVIDER=minimax`:

- `UAGENT_MINIMAX_API_KEY` (required): MiniMax API key.
- `UAGENT_MINIMAX_BASE_URL` (optional, default: `https://api.minimax.io`).
- `UAGENT_MINIMAX_DEPNAME` (optional, default: `MiniMax-M3`).

#### HuggingFace (Inference API / Serverless)

Required if `UAGENT_PROVIDER=hf`:

- `UAGENT_HF_API_KEY` (required): Your HuggingFace API token (HF_TOKEN).
- `UAGENT_HF_BASE_URL` (optional, default: `https://router.huggingface.co/v1`).
- `UAGENT_HF_DEPNAME` (optional, default: `openai/gpt-oss-120b`).

> **Note**: HuggingFace provides an OpenAI-compatible Inference API endpoint. Tool calling may have limitations depending on the model used.

#### Novita AI

Required if `UAGENT_PROVIDER=novita`:

- `UAGENT_NOVITA_API_KEY` (required): Novita AI API key.
- `UAGENT_NOVITA_BASE_URL` (optional, default: `https://api.novita.ai/openai`).
- `UAGENT_NOVITA_DEPNAME` (optional, default: `tencent/hy3`).
- `UAGENT_NOVITA_TEMPERATURE` (optional)

#### Sakana AI (Fugu)

Required if `UAGENT_PROVIDER=sakana`:

- `UAGENT_SAKANA_API_KEY` (required): Sakana AI API key.
- `UAGENT_SAKANA_BASE_URL` (optional, default: `https://api.sakana.ai/v1`).
- `UAGENT_SAKANA_DEPNAME` (optional, default: `fugu`).

#### SAKURA AI Engine

Required if `UAGENT_PROVIDER=sakura`:

- `UAGENT_SAKURA_API_KEY` (required): SAKURA AI Engine API key.
- `UAGENT_SAKURA_BASE_URL` (optional, default: `https://api.ai.sakura.ad.jp/v1`).
- `UAGENT_SAKURA_DEPNAME` (optional, default: `llm`).
- `UAGENT_SAKURA_TEMPERATURE` (optional): Temperature setting for the model.

#### Sarashina AI

Required if `UAGENT_PROVIDER=sarashina`:

- `UAGENT_SARASHINA_API_KEY` (required; `SARASHINA_API_KEY` is also accepted).
- `UAGENT_SARASHINA_BASE_URL` (optional, default: `https://api.sarashina.ai/v1`).
- `UAGENT_SARASHINA_DEPNAME` (optional, default: `sarashina3.2-mini-thinking`; `sarashina3-nano` is also a chat model. `sarashina3-guard` is moderation-only, not a general chat model).
- `UAGENT_SARASHINA_TEMPERATURE` (optional): Sampling temperature.

#### Meta Model API

Required if `UAGENT_PROVIDER=meta`:

- `UAGENT_META_API_KEY` (required)
- `UAGENT_META_BASE_URL` (optional, default: `https://api.meta.ai/v1`)
- `UAGENT_META_DEPNAME` (optional, default: `muse-spark-1.3`)

#### Together AI

Required if `UAGENT_PROVIDER=together`:

- `UAGENT_TOGETHER_API_KEY` (required)
- `UAGENT_TOGETHER_BASE_URL` (optional, default: `https://api.together.ai/v1`)
- `UAGENT_TOGETHER_DEPNAME` (optional, default: `MiniMaxAI/MiniMax-M3`)
- `UAGENT_TOGETHER_TEMPERATURE` (optional)

#### Vercel AI Gateway

Required if `UAGENT_PROVIDER=vercel`:

- `UAGENT_VERCEL_API_KEY` (required)
- `UAGENT_VERCEL_BASE_URL` (optional, default: `https://gateway.vercel.ai/v1`)
- `UAGENT_VERCEL_DEPNAME` (optional, default: `openai/gpt-6-luna`)
- `UAGENT_VERCEL_TEMPERATURE` (optional)

#### Microsoft Foundry Local

Required if `UAGENT_PROVIDER=foundry_local`:

- `UAGENT_FOUNDRY_LOCAL_BASE_URL` (required): endpoint on this machine, e.g. `http://localhost:<port>/v1`. Other hosts are refused.
- `UAGENT_FOUNDRY_LOCAL_API_KEY` (optional, default: `dummy`)
- `UAGENT_FOUNDRY_LOCAL_DEPNAME` (optional, default: `phi-4-mini`)

See the [Foundry Local guide](FOUNDRY_LOCAL.md).

### Decision Provider

The dedicated decision layer is opt-in and defaults to `none`.

- `UAGENT_DECISION_PROVIDER`: `none`, `typesafe`, `openrouter`, or `laya`.
- `UAGENT_DECISION_LIVE_TEST`: set to `1` only when intentionally running the opt-in live TypeSafe/OpenRouter Decision Provider smoke tests; normal CI leaves it unset.
- TypeSafe/Jev:
  - `UAGENT_DECISION_TYPESAFE_DEPNAME` (default: `jev-latest`)
  - `UAGENT_DECISION_TYPESAFE_BASE_URL` (default: `https://api.typesafe.ai`)
  - `UAGENT_DECISION_TYPESAFE_API_KEY`
- OpenRouter Decisions/Jev:
  - `UAGENT_DECISION_OPENROUTER_DEPNAME` (default: `~typesafe/jev-latest`)
  - `UAGENT_DECISION_OPENROUTER_BASE_URL` (default: `https://openrouter.ai/api`)
  - `UAGENT_DECISION_OPENROUTER_API_KEY` (optional when `UAGENT_OPENROUTER_API_KEY` or `OPENROUTER_API_KEY` is set)
- Laya:
  - `UAGENT_DECISION_LAYA_DEPNAME` (default: `laya-multilingual`)
  - `UAGENT_DECISION_LAYA_DEVICE` (default: `auto`)

OpenRouter decision requests use its Decisions API (`/api/alpha/decisions`),
not the normal chat-completions endpoint.

### 3. Basic Agent Behavior

- `UAGENT_LANG`: Host UI language (e.g., `en`, `ja`, `zh_CN`, `zh_TW`, `ko`, `th`, `es`, `fr`, `de`, `it`, `pt_BR`, `ru`).
- `UAGENT_WORKDIR`: Default working directory for agent operations.
- `UAGENT_LOAD_INSTRUCTIONS`: Instruction files are loaded at startup, and the files loaded are listed (see [Instruction files](#instruction-files)). Set to `0` to load none, for example in a folder whose files you do not trust: the model follows what they say.
- `UAGENT_INSTRUCTIONS_SKIP_PROMPT`: Set to `0` to be asked at startup which instruction files to load (CLI, GUI, and Web). By default they are loaded without asking.
- `UAGENT_INSTRUCTION_FILES`: Which instruction files to read: `agents-md-or-claude-md` (default), `agents-md-and-claude-md`, `agents-md` or `claude-md`.
- `UAGENT_INSTRUCTION_EXCLUDES`: Instruction files to leave out, as glob patterns over absolute paths such as `**/monorepo/AGENTS.md`. Separate several with `:` (`;` on Windows).
- `UAGENT_ROLE_FILE`: CLI startup file containing task-specific role instructions. The `--role-file` CLI option takes precedence. Relative paths are resolved from the directory where `uag` was launched; see `USAGE.md` for details.
- `UAGENT_WEB_HOST`: Web server bind address (default: `127.0.0.1`). Set to `0.0.0.0` to allow external access.
- `UAGENT_IDENTITY_MODE`: Web identity mode (default: `browser`). The default mints an opaque, per-browser HttpOnly guest cookie and isolates that browser's history/private Project; it is not person authentication. Set `oidc` or a secured enterprise mode for identified multi-user access. Set `local` explicitly only for trusted single-user use; all browser clients then share one principal/history. Only exact `127.0.0.1` bind with `browser` (default guest-cookie identity) or explicit `local` uses the trusted local Web profile. Other bind/identity combinations use the Remote MXC baseline.
- `UAGENT_BROWSER_SESSION_TTL`: Signed browser guest cookie lifetime in seconds (default: `31536000`, one year). Deleting/losing the cookie loses access to that guest identity's history; clearing it does not revoke a copied cookie before expiry.
- `UAGENT_BROWSER_SESSION_SECRET`: Optional shared signing secret (at least 32 bytes) for multiple server processes that must accept the same guest cookie. Otherwise UAG creates a random key in its protected state directory.
- `UAGENT_BROWSER_COOKIE_SECURE`: `1`/`true` forces Secure; `0`/`false` disables it. If unset, Secure is used for HTTPS/WSS requests.
- `UAGENT_WEB_ALLOWED_ORIGINS`: Comma-separated exact browser origins allowed to open `/ws` (for example `https://uag.example.com`). Non-local identity modes require this setting for network-exposed WebSocket access. Browser and local modes default only to loopback origins (`http://localhost:8000`, `http://127.0.0.1:8000`, `http://[::1]:8000`, and Vite `http://localhost:5173`). Wildcards are not accepted.
- `UAGENT_STREAMING`: Enable/disable streaming LLM responses (`1`: Enabled(default), `0`: Disabled).
- `UAGENT_VERBOSITY`: How detailed the answers should be (`off`, `low`, `medium`, `high`). It is an instruction to the model about style and does not limit the output tokens; use `UAGENT_MAX_TOKENS` for a limit. `off` or unset leaves the model's own style.
- `UAGENT_PARALLEL_WORKERS`: Number of threads for parallel tool execution (default: `8`). Increase for more concurrency on I/O-bound tasks.
- `UAGENT_AUTO_UNLOAD_ROUNDS`: Automatically unload tools that haven't been used for this many LLM rounds (default: `10`). Set to `0` to disable auto-unload.
- `UAGENT_AUTO_SENTINEL`: Set to `1` to use single-LLM auto-pilot sentinel mode. `<AUTO_CONTINUE>` continues and `<AUTO_COMPLETE>` finishes; capitalization, surrounding whitespace, and optional angle brackets are accepted. A missing or malformed marker still stops safely.
- `UAGENT_CONSECUTIVE_TOOL_CALL_LIMIT`: Maximum adjacent rounds containing only one tool name, regardless of arguments; a mixed-tool round resets the streak (default: `50`).
- More specific loop guards stop the same tool+argument fingerprint after 4 repeats, a repeated management target after 4 repeats, or an exact 2-4-round tool-call cycle after 3 repetitions. Cycle history is scoped to one `run_llm_rounds` invocation and stores only short argument digests. The `computer` actions of Claude, Gemini, Vertex AI, and the Messages and Converse APIs do not count toward these guards; the computer-use policy limits them.
- `UAGENT_MAX_TOOL_ROUNDS`: Maximum LLM/tool rounds per user operation (default: `512`), as the final backstop for varied or non-repeating work. Set higher only for workflows that require it.
- `UAGENT_FILE_GREP_TURN_LIMIT`: Maximum actual `file_grep` executions per user turn (default: `8`). After the limit, the agent is directed to use `read_file`, an index section tool, or `code_map` instead.
- `UAGENT_STARTUP_TIMING`: Set to `1` to print startup, stdin-loop, first-event, and first-LLM timing markers to stderr.
- `UAGENT_SHOW_ROUND_STATUS`: Set to `1` to print machine-readable `[ROUND]` status lines to stderr for each LLM round. Public statuses are `completed`, `continue`, `failed`, `cancelled`, or `interrupted`.
- `UAGENT_SHOW_USAGE`: The full-screen CLI status line, the GUI status bar, and the Web UI show the context size and the session's token totals by default (or provider-reported usage as `[USAGE]` on stderr when none of them is available). Set to `0` to hide it. `:tokens` prints the same line and works either way. See [Token counts](USAGE.md#token-counts) for what the numbers mean.
- `UAGENT_MCP_SESSION_REUSE`: Reuse initialized Streamable HTTP MCP sessions and cached `tools/list` results within the process (default: `1`). Set to `0` to restore per-call connection creation.
- `UAGENT_TOOL_RESULT_JSON_UNESCAPE`: Set to `1` to parse JSON-shaped tool results and reserialize them with `ensure_ascii=False` before passing them to the LLM. This converts escaped Unicode such as `\u65e5` into readable text. Default: `0`.
- `UAGENT_AUTO_REVIEW_LANGUAGE`: Language or locale requested for auto-pilot reviewer feedback (for example `ja` or `en`). Defaults to the current UI locale; `COMPLETE` and `CONTINUE` remain fixed protocol tokens.
- `--complete-regex REGEX`: CLI option for non-interactive or auto-pilot runs. Stops after the latest assistant text matches the regex and prints a structured `[COMPLETE]` line. Example: `uag --inject-message-auto "build the project --max-rounds 5" --complete-regex "^ALL DONE$"`.
- Non-interactive exit codes: `0` for completed, `1` for failed/loop-guard/max-rounds, and `130` for cancelled or interrupted runs.
- `UAGENT_TOOL_RESULT_MAX_CHARS`: Maximum characters retained for each tool result passed to an LLM (default: `12000`). Applies during normal conversations and when replaying history to the Responses API. Oversized results keep their beginning and end. Set to `0` to disable truncation. `skills_load` results are never truncated, so a skill's instructions reach the model whole.
- `UAGENT_HISTORY_TOOL_RESULT_MAX_CHARS`: Legacy setting name. Used only when `UAGENT_TOOL_RESULT_MAX_CHARS` is not set.
- `UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS`: Promote a textual tool result larger than this many characters to a workdir-local artifact and pass only a preview plus reference to the LLM (default: `100000`). Set to `0` to disable artifact promotion; the normal result-size limit still applies.

#### Instruction files

Instruction files tell the model how to work for you and in a project. They are read in this order, so that what is closest to the working directory comes last:

1. **Yours:** `~/.uag/AGENTS.md`, or `~/.claude/CLAUDE.md` when you have none, then `~/.claude/rules/` and `~/.uag/rules/`. `UAGENT_STATE_DIR` replaces `~/.uag`.
2. **The project's:** for every folder from the top down to the working directory, `AGENTS.md`, `.uag/AGENTS.md`, the `.md` files in `.claude/rules/` and `.uag/rules/`, and `AGENTS.local.md`. The root of the file system is not searched. Keep `AGENTS.local.md` for yourself and add it to `.gitignore`.

`CLAUDE.md`, `.claude/CLAUDE.md` and `CLAUDE.local.md` are read in the same way, but only when none of those folders has an `AGENTS.md`, `.uag/AGENTS.md` or `AGENTS.local.md`. So **an `AGENTS.local.md` in a project that has only `CLAUDE.md` files stops them from being read**; set `UAGENT_INSTRUCTION_FILES=agents-md-and-claude-md` to read both.

- `@path` anywhere in a file also loads that file, and the files it imports, up to four deep. The path is relative to the file it is written in, `~` is your home folder, and a space is written `\ `. Paths in code are left alone.
- An import, or a link in a rules folder, that leads outside the project is not loaded until you trust the project with `:skills trust`. Your own files may import from anywhere.
- The model is told which files it was given, whose they are, that a later file wins over an earlier one, and that your requests come before all of them.
- HTML comments that start a line are removed before the model reads the file.
- **While the agent works**, using a file below the working directory also loads the instruction files and rules of the folders on the way to it. A folder's `CLAUDE.md` files are read when that folder has no `AGENTS.md`. Using a file means reading or changing it with a file tool, or reading it with a plain command such as `cat notes.txt`.
- A rule can be limited to certain files. It is then loaded when the agent uses one of them:

  ```markdown
  ---
  paths:
    - "src/api/**/*.ts"
  ---
  Validate every input.
  ```

  Patterns are relative to the folder that holds `.uag` or `.claude`, and for your own rules to the working directory. `*` stays inside one folder, `**` does not, and `{ts,tsx}` stands for either. `*.md` matches in every folder, `/*.md` only in the base folder.
- Files loaded while working are given once, together with the tool's result, and again after compaction removed them. Past 40,000 characters only the start is given. They are not loaded when `UAGENT_INSTRUCTIONS_SKIP_PROMPT=0`.
- **Sub-agents** get the startup files too, and those that come with the files they use or are asked to look at. `summarizer` and `translator` do not. A role file leaves them out with `"project_instructions": false`, an agent of a plugin with `omitClaudeMd: true`. When you are asked which files to load, sub-agents only get the ones you chose.
- **When the working directory changes**, by `:cd`, a loaded session, the Web or GUI, or the agent itself, your next message tells the model the new directory and gives it the instruction files there that it does not have yet. Those of the earlier directory then apply only to work inside it.
- **To check what is loaded**, `:instructions` lists the files the model has now, with how each one got there, and the files left out, with the reason. `:instructions show 1` shows the text the model was given for the first one.
- After you edit an instruction file, `:reload` reads the files again. What was loaded at startup stays through compaction.
- A file over 4 MiB is not loaded. One over 40,000 characters is marked as a large file in the list, because it takes that much of every request.
- In Sandbox mode only the files inside the workspace are read.
- **Embedded mode** (`--embedded`) loads no instruction files, not even your own, so that a run does not depend on files that happen to be there. Set `UAGENT_LOAD_INSTRUCTIONS=1` to load them. The current project counts as trusted there, so `@` imports from outside it are then loaded too.
- **Non-interactive runs** (`--non-interactive`, `--inject-message`) load the same files without asking, whatever `UAGENT_INSTRUCTIONS_SKIP_PROMPT` says, and list them on stderr, not stdout. Set `UAGENT_LOAD_INSTRUCTIONS=0` where others can change those files, such as a CI job that runs on pull requests from outside: the model would follow what they say.

#### LLM Parameters (OpenAI-compatible)

Optional parameters passed directly to the LLM API.

- `UAGENT_MAX_TOKENS`: Optional maximum number of output tokens. Providers count reasoning and tool calls as well, so a small limit can end a reply before its text begins.
- `UAGENT_GEMINI_MAX_OUTPUT_TOKENS`: Optional Gemini output-token limit; it replaces `UAGENT_MAX_TOKENS`.
- `UAGENT_OLLAMA_NUM_PREDICT`: Optional Ollama output-token limit; it replaces `UAGENT_MAX_TOKENS`.
- `UAGENT_TOP_P`: Nucleus sampling parameter (e.g. `0.9`).
- `UAGENT_STOP` (Grok only): Comma-separated stop sequences (e.g. `stop,because`).
- `UAGENT_SEED` (Grok only): Random seed for reproducible generation.
- `UAGENT_FREQUENCY_PENALTY` (Grok only): Frequency penalty (e.g. `0.5`).
- `UAGENT_PRESENCE_PENALTY` (Grok only): Presence penalty (e.g. `0.5`).

### 4. Advanced Features (Responses API, Reasoning, etc.)

- `UAGENT_RESPONSES`: Set to `1` to enable the "Responses API" for supported providers (Azure/OpenAI/Bedrock/OpenRouter/Ollama).
- `UAGENT_OPENAI_FAST_MODE`: Set to `1`/`true`/`yes`/`on` to request OpenAI Fast mode (`service_tier=fast`). OpenAI only; ignored by Azure and other providers.
- `UAGENT_REASONING`: Reasoning effort level for reasoning models (`off`, `auto`, `minimal`, `low`, `medium`, `high`, `xhigh`).
  When it is unset, DeepSeek reasons over the Responses API (its default) and does not over Chat Completions; `off` turns reasoning off on both.
- `UAGENT_VLLM_THINKING_TOKEN_BUDGET`: Optional positive integer hard ceiling for vLLM Chat Completions reasoning tokens on models with explicit llmcapa `thinking_token_budget` support; overrides budgets derived from `UAGENT_REASONING` for llmcapa-verified budget-style models (no simultaneous effort parameter); auto transport selects Chat Completions, explicit Responses is rejected. When an output-token cap is active, the reasoning budget is reduced as needed to reserve 1,024 tokens for the final answer. If the model's verified minimum budget cannot fit, the numeric reasoning budget is omitted with a warning.
- `UAGENT_REASONING_EFFORT`: Reasoning effort level for Grok / xAI models (`none`, `low`, `medium`, `high`, `xhigh`). Used when `UAGENT_REASONING` is unset.
- `UAGENT_DEBUG_OPENAI_RUNTIME`: Set to `1` to log OpenAI-compatible runtime metadata. For Sarashina it also reports request field names, message roles/field names/content types, tool names/count, and per-tool schema keyword names, never prompt, response, API-key, or tool-argument values. For Foundry Local it includes request tool names/count and response finish/tool-call counts, but not prompt, response, or tool-argument contents.

### 5. Built-in Web Search

Configuration settings for built-in web search (grounding) features provided directly by LLM backends.

- **`UAGENT_GEMINI_WEB_SEARCH`**: Controls Gemini / Vertex AI's built-in Google Search (Google Search Grounding).
  - Set to `1`, `true`, `yes`, `on`, or **leave unset (default)** to enable. When active, local web search tools are automatically disabled.
  - Set to `0`, `false`, `no`, `off` to disable and fall back to local web search tools.

## Realtime Audio

- `UAGENT_AUDIO_REALTIME_PROVIDER`: Provider override (`openai`, `azure`, `bedrock`, `grok`, `xai`, `google`, `gemini`, `vertexai`).
- `UAGENT_GEMINI_API_KEY` / `UAGENT_GOOGLE_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_API_KEY`: API key for Gemini Realtime.
- `UAGENT_GEMINI_REALTIME_DEPNAME` / `UAGENT_GOOGLE_REALTIME_DEPNAME`: Realtime model deployment name (default `gemini-3.1-flash-live-preview`).
- `UAGENT_GEMINI_REALTIME_VOICE` / `UAGENT_GOOGLE_REALTIME_VOICE`: Prebuilt voice name (default `Puck`).
- `UAGENT_AZURE_REALTIME_DEPNAME`: Azure Realtime deployment name (falls back to `UAGENT_AZURE_DEPNAME`). The endpoint, key and API version come from `UAGENT_AZURE_BASE_URL`, `UAGENT_AZURE_API_KEY` and `UAGENT_AZURE_API_VERSION`.
- `UAGENT_BEDROCK_REALTIME_DEPNAME` (default `amazon.nova-sonic-v1:0`), `UAGENT_BEDROCK_REALTIME_VOICE` (default `matthew`).
- `UAGENT_BEDROCK_REALTIME_REGION`: Region for Bedrock Realtime; falls back to `UAGENT_BEDROCK_REGION`, `AWS_REGION`, `AWS_DEFAULT_REGION`, then `us-east-1`. See the [Bedrock guide](BEDROCK.md#realtime-voice) for credentials.

## envsec key storage

Encrypted `.env.sec` files use a 32-byte master key. By default, envsec uses the OS keyring when `python-keyring` is installed, and falls back to `~/.uag/uag_envsec_key` when no usable keyring is available. Existing key files remain authoritative for backward compatibility; in `auto`, a usable keyring receives a copy of the existing key at startup, while the file is retained as a rollback copy.

Set `UAGENT_ENVSEC_KEY_BACKEND` to control the backend:

- `auto` (default): use an existing key file, otherwise OS keyring, otherwise create a key file.
- `keyring` (or `os`): require the OS keyring; fail if `python-keyring` or a usable backend is unavailable.
- `file`: always use the key file.

`UAGENT_KEYRING_TIMEOUT` is how many seconds to wait for the OS keyring at startup (default `60`, at most `300`). If it does not answer in time, the settings in `.env.sec` are not used in that run, and the file is not changed. Set it before starting uag: a value in `.env` is read too late.

An explicit `uag_envsec --key-file PATH` continues to use that file regardless of the backend setting.

## Managing encrypted environment files

The `uag_envsec` command is provided by the standalone `uag-envsec` PyPI dependency. Use it instead of editing `.env.sec` directly. The file is encrypted and is loaded at startup.

Add or update a variable (use `--format-version 0` for compatibility with older uag releases):

```text
uag_envsec add --format-version 0 --file .env.sec --key UAGENT_OPENAI_IMG_GENERATE_DEPNAME --value gpt-image-2.5-flare
```

Delete a variable completely:

```text
uag_envsec delete --format-version 0 --file .env.sec --key UAGENT_OPENAI_IMG_GENERATE_DEPNAME
```

Use `--key-file PATH` when the encryption key is stored at a non-default path. Restart uag after changing `.env.sec` so the updated environment is loaded.
