# AGENTS.md

uag is a local tool-execution agent written in Python. It runs shell commands,
edits files, and interacts with LLMs through multiple providers (OpenAI, Claude,
Gemini, DeepSeek, Ollama, OpenRouter, etc.).

## Project structure

- `src/uagent/` — main Python package
  - `cli.py` — CLI entry point (`python -m uagent`, command: `uag`)
  - `gui.py` — GUI entry point (`python -m uagent.gui`, command: `uagg`)
  - `web.py` — Web entry point (`python -m uagent.web`, command: `uagw`)
  - `core.py` — core state and UI integration
  - `uagent_llm.py` — LLM orchestration entrypoint
  - `llm_helpers.py`, `llm_message_helpers.py`, `llm_round_helpers.py`, `llm_flow_helpers.py` — round/message/tool-call helpers
  - `llm_loop_guards.py`, `llm_turn_context.py`, `llm_responses_runtime.py`, `llm_registry_round.py`, `llm_computer_use_nav.py` — parts of the round loop split out of `uagent_llm.py`
  - `llm_errors.py` — retry/backoff
  - `util_tools.py` — common helpers, commands (`:auto`, `:cd`, `:ls`, etc.)
  - `util_providers.py` — provider wiring (detect, model name, client creation)
  - `tools/` — tool plugin modules (one file per tool)
  - `providers/` — LLM provider implementations
  - `runtime/` — startup initialization, workdir, banner, env, memory
  - `a2a/` — A2A server implementation
  - `docs/` — developer documentation (DEVELOP.md, DEVELOP_TOOL.md, DEVELOP_I18N.md, etc.)
- `scripts/` — utility scripts (compile_locales.py, po_qc_summary.py)
- `pyproject.toml` — project metadata and dependencies
- `README.md`, `README.ja.md`, `README_AUTO.md` — user-facing documentation

## Entry points

| Command | Description |
|---|---|
| `python -m uagent` (or `uag`) | Interactive CLI |
| `python -m uagent.gui` (or `uagg`) | GUI mode |
| `python -m uagent.web` (or `uagw`) | Web UI |
| `python -m uagent.a2a.server` | A2A server (default port 8765) |

## Startup flow

1. Decide workdir (`--workdir` / `-C` > `UAGENT_WORKDIR` > current dir)
1. Load `.env` and `.env.sec` (decrypted with `.uagent.key`)
1. Build and print startup banner
1. Load tool plugins from `src/uagent/tools/`
1. Create provider client from environment variables
1. Enter UI loop (CLI/GUI/Web) and receive user input
1. LLM rounds via `uagent_llm.run_llm_rounds()`

## Dev environment tips

- Python 3.11+ required. Check with `python --version`.
- Node.js v24.18.0 required for locale tooling.
- Runtime dependencies are declared as optional extras and are auto-installed when
  missing. For a full development environment use:
  `pip install -e ".[core,providers,tools,development,platform,web,test]"`.
- `requirements.txt` is the convenience entry point for the full environment.
- Work in the project root (`C:\KAIHATSU\agentcli` on the primary dev machine).
- Use VSCode for editing. The workspace is at the project root.
- Environment variables prefixed with `UAGENT_` configure behavior.
- Sensitive config goes into `.env.sec` (encrypted with `.uagent.key`).
- Run `python -m uagent` to start the CLI and test changes interactively.

## Supported providers

| Provider key | Name |
|---|---|
| `openai` | OpenAI-compatible |
| `pfn` | PFN (Preferred Networks / PLaMo) OpenAI-compatible Chat Completions |
| `azure` | Azure OpenAI |
| `bedrock` | Bedrock OpenAI-compatible gateway |
| `openrouter` | OpenRouter |
| `perplexity` | Perplexity Router API (Chat Completions / Responses) |
| `gemini` | Gemini |
| `vertexai` | Vertex AI |
| `grok` | Grok |
| `claude` | Claude |
| `ollama` | Ollama |
| `vllm` | vLLM OpenAI-compatible server |
| `muse_inference` | muse-inference local server (Meta Muse Glimmer) |
| `nvidia` | NVIDIA |
| `deepseek` | DeepSeek |
| `zai` | Z.AI (Zhipu AI) |
| `alibaba` | Alibaba Cloud (Qwen) |
| `moonshot` | Moonshot AI |
| `mimo` | Xiaomi MiMo |
| `lmstudio` | LM Studio |
| `minimax` | MiniMax |
| `hf` | HuggingFace |
| `sakana` | Sakana AI (Fugu) |
| `sakura` | SAKURA AI Engine |
| `sarashina` | Sarashina AI (SB Intuitions) |
| `novita` | Novita AI |
| `together` | Together AI |
| `vercel` | Vercel AI Gateway |

## Commands to run before committing

Choose checks according to the change. Documentation-only edits need Markdown
formatting and `git diff --check`, not Python lint or pytest. During code iteration,
run only the smallest relevant test selection; do not start the full suite after
each edit, tool call, or intermediate response. **Never run the full suite locally
unless the user explicitly requests and approves it**, regardless of whether the
task appears complete. If more edits are expected, keep using targeted tests. If
the relevant tests are unclear, inspect the diff and test layout or ask before
running broader tests. CI is responsible for full-suite validation. For CI-only changes, validate workflow
syntax and changed routing behavior; the PR CI runs the Python checks. Prompt/skill
Markdown and test fixtures are not documentation-only.

- **Python syntax**: `python -m py_compile src/uagent/` (catches import/syntax errors).
- **Format/lint**: install the pinned toolchain with
  `pip install -e ".[quality]"`. For Python edits, run
  `python -m black <changed-python-files>` before committing, then verify with
  `python -m ruff check src tests` and `python -m black --check src tests`.
  Do not rely on an unpinned globally installed Black/Ruff version.
- **Locale compile**: `python scripts/compile_locales.py` (after editing .po files).
- **Locale QC**: `python scripts/po_qc_summary.py` (check translation quality).
- **Targeted tests**: `pytest -q tests/<affected_area>`.
- **Full test suite**: do not run locally unless the user explicitly requests
  and approves it. CI runs the full PR suite; otherwise use targeted tests and
  report that the full suite was not run.
- **Tool catalogs**: `python scripts/tool_json_i18n_batch.py status` and validate
  each tool-side translation JSON with `scripts/i18n_validate.py`. English lives
  in Python `default=` values; tool JSON must not contain an `en` block.
- After changing tools, startup, or MCP behavior, run the affected path end-to-end.

## Git commit convention

- For GitHub-hosted operations (pull requests, issues, releases, Actions, and GitHub
  API tasks), prefer the `gh` CLI when installed and authenticated. Check its
  availability with `gh --version`; use `cmd_exec_json` to run `gh` commands.
  Fall back when `gh` is unavailable or unauthenticated.
- For GitLab-hosted operations (merge requests, issues, releases, pipelines, and
  repository information), use `git_ops` with `command="glab"` for supported operations
  when `glab` is installed and authenticated. Check its version with
  `cmd_exec_json` (`glab --version`) and its authentication with `git_ops`
  (`command="glab"`, `args=["auth", "status"]`). The tool supports merge requests, issues, releases,
  CI/pipelines, and repository view; mutating actions require `allow_danger=true`.
  `glab api`, host/repository overrides, and unlisted actions are intentionally
  blocked. Do not bypass those safety checks with `cmd_exec_json` without first
  reviewing the specific operation and getting user confirmation.
- Select `gh` or `glab` according to the target repository's hosting platform,
  using its remote URL when needed. Do not use one platform's CLI for the other.
- Use `git_ops` for local repository work and core Git operations such as status,
  diff, staging, commits, branches, fetch, pull, and push. `gh` does not replace
  these operations.
- Write every commit message in English.
- Use a concise Conventional Commits-style subject when practical, for example `feat: add infinite mode to auto command` or `fix: preserve locale in background tasks`.
- Complete the work in this order: implement, run the relevant tests and checks, review the diff, then commit.
- Keep each commit focused on one completed work item.

## Changelog

- Edit `CHANGELOG.md` and `CHANGELOG.ja.md` only when bumping the version. Do not
  touch them in feature, fix, or documentation pull requests.
- When bumping the version, list what users will notice in everything merged since the
  previous version tag, including direct commits, and keep both languages in step.
  Leave out fixes for problems that were introduced after that tag.

## Coding conventions

- New tools go in `src/uagent/tools/<name>_tool.py` with `TOOL_SPEC` dict and a `run_tool()` function.
- CLI subcommands are registered via `CMD_SPEC` dicts (command + subcommand + handler).
- i18n: use `_("msgid", default="English text")` via `make_tool_translator(__file__)`.
- Keep `DEVELOP.md` in sync with implementation changes.
- Backup files (`.org`, `.org1`, `.org2`) must not be edited directly.
- Prefer CLI arguments over environment variables for configuration.
- All entry points (CLI/GUI/Web/A2A) should share consistent behavior.
- File creation: output full file contents, not diffs or partial summaries.
- Dangerous operations require user confirmation before execution.

## Tool flow

Tools are delivered to the LLM differently depending on the provider and mode:

- **Chat Completions API (DeepSeek, etc.)**: Tools start with a small set and discover additional tools dynamically. The LLM discovers additional tools dynamically via `tool_catalog` → `tool_load`. See `src/uagent/docs/TOOL_FLOW.md`.
- **Responses API + GPT-5.4+ (OpenAI/Azure)**: All tools are sent to the server (server-side `tool_search`). Server-side compaction is applied automatically unless llmcapa reports that the model does not support it.
- **`UAGENT_GPT54_TOOL_SEARCH=legacy`**: Client-side narrowing via `tool_catalog`. Only management tools sent initially.
- **Auto-unload**: Skipped when `previous_response_id` is set.

## Tool system

- Tools are plugin modules under `src/uagent/tools/`.
- Each tool exports `TOOL_SPEC` (OpenAI function schema compatible) and `run_tool(args) -> str`.
- Tool-less mode: `--no-use-tool` or `UAGENT_USE_TOOL=0` or `:tools off`.
- Skills: installed via `:skills install` or APM (`:skills apm use`); run with `:skills <name> [request]`, or `:<name> [request]` when no command has that name (commands always win). See the Agent Skills section of `docs/ENVIRONMENT.md`.
- MCP servers: defined in `mcp_servers.json`, managed via `mcp_servers` / `mcp_tools_list` / `handle_mcp_v2` tools.

## i18n (internationalization)

See the unified guide at [`src/uagent/docs/DEVELOP_I18N.md`](./src/uagent/docs/DEVELOP_I18N.md) for complete documentation covering both host-side (gettext `.po`/`.mo`) and tool-side (JSON key-based) i18n.

**Key points:**

- **Host side**: `from .i18n import _` — gettext with `.po`/`.mo` files in `src/uagent/locales/`
- **Tool side**: `_ = make_tool_translator(__file__)` — JSON key-value in `src/uagent/tools/*_tool.json`
- **Placeholders**: Use `%(name)s` format in both systems
- **Workflow scripts**: `scripts/compile_locales.py`, `scripts/po_rebuild_en.py`, `scripts/po_rebuild_non_en.py`, `scripts/po_qc_summary.py`, `scripts/i18n_tools_check.py`

## PR instructions

- Run the applicable checks above before submitting.
- If adding a new LLM provider, update: `provider_caps.py` (add to `ALL_PROVIDERS`), `setup_cli.py`, `util_providers.py`, `providers/runtime_registry.py`, `runtime_banner.py`. `detect_provider()` and `env_validate.py` validation are centralised via `provider_caps.ALL_PROVIDERS`.
- If adding a CLI option, ensure it works across all entry points (CLI/GUI/Web/A2A).
- Update `DEVELOP.md` and any relevant docs under `src/uagent/docs/`.
- For i18n changes, run `python scripts/compile_locales.py` and `python scripts/po_qc_summary.py`.
- Test the affected flow end-to-end.

## Repository ontology

- [Repository ontology (JSON-LD)](./docs/repository-ontology.jsonld) — generated by `code_map`.
