# USAGE (Command-line options)

This document describes the command-line options available for uag entry points.

______________________________________________________________________

## Entry points

| Command | Python module | Interface |
|---|---|---|
| `uag` | `python -m uagent` | CLI (stdin loop) |
| `uagg` | `python -m uagent.gui` | GUI (PySide6) |
| `uagw` | `python -m uagent.web` | Web server (FastAPI) |
| `uaga` | `python -m uagent.a2a.server` | A2A HTTP server |

______________________________________________________________________

## CLI startup options (`uag`)

### `--workdir` / `-C <path>`

Working directory. If not set, falls back to `UAGENT_WORKDIR` env var, then the current directory.
The directory is created if it does not exist.

### `--use-tool` / `--no-use-tool`

Enable or disable sending tool definitions to the LLM. Overrides the `UAGENT_USE_TOOL` environment variable.

- `--use-tool` forces tool sending on.
- `--no-use-tool` forces tool sending off.

When disabled, the LLM receives no tool definitions and cannot call any tool.

### `--computer-use` / `--no-computer-use`

Enable or disable Computer Use. Overrides the `UAGENT_COMPUTER_USE` environment variable.

### `--inject-message` / `-M <message>`

Inject a message into the LLM at startup and exit after completion. This implies `--non-interactive`.

### `--role-file <path>`

Add an explicitly selected UTF-8 file as task-specific role and decision guidance in a system message. It can be used with `--embedded`, `--inject-message`, and `--inject-message-auto`. The built-in system message is preserved unchanged, and the role message is placed before it. The role message explicitly says that built-in safety policies, tool constraints, and external-content policy take precedence. Since precedence between messages with the same system role is ultimately interpreted by the model, safety boundaries for physical actions continue to rely on the existing confirmation and execution controls.

If `--role-file` is omitted, the CLI uses the `UAGENT_ROLE_FILE` environment variable; the CLI option takes precedence. Relative paths are resolved against the directory from which `uag` was launched. Empty files, non-UTF-8 files, and files larger than 64 KiB cause startup to fail before an LLM call.

```text
uag --embedded --enable-tool handle_mcp_v2 --role-file route_item.txt --inject-message-auto "Item: battery --max-rounds 1"
```

The role prompt is recorded in conversation logs; do not put secrets such as API keys in it.

### `--embedded`

Embedded mode for constrained or reproducibility-sensitive deployments.

- Disables the session store.
- Hides tool-management tools (`tool_catalog`, `tool_load`, `unload_tool`) unless explicitly enabled.
- Loads no instruction files such as `AGENTS.md`, unless `UAGENT_LOAD_INSTRUCTIONS=1` is set.
- Trusts the current project, so its skills (`./.agents/skills`, `./skills`, ...) are found without `:skills trust`.
- When skills are found, loads `skills_load` and `skills_read_file` automatically (after the `--enable-tool` tools), so the model can use the skills without `tool_load`.

### `--enable-tool <name>`

Explicitly load a tool at startup. The option can be repeated, and comma-separated names are also accepted.

```
uag --embedded --enable-tool handle_mcp_v2 --enable-tool human_ask
uag --embedded --enable-tool handle_mcp_v2,human_ask
```

The specified order is preserved and is reflected in the tool order presented to the LLM. Explicitly enabled tools are pinned against automatic unloading.

### `--plugin-dir <path>`

Load plugins from the specified directory. The option can be repeated.

______________________________________________________________________

## CLI-only options

### `--inject-message-auto <goal-options>`

Start auto-pilot from a non-interactive injected goal. The value uses the same options as `:auto`; quote the complete value when it contains options.

```
uag --embedded --enable-tool handle_mcp_v2 --inject-message-auto "Sort the items --max-rounds 10"
uag --embedded --enable-tool handle_mcp_v2 --inject-message-auto "Sort the items --infinite"
```

The normal mode uses the reviewer judgment path. Set `UAGENT_AUTO_SENTINEL=1` to opt into single-LLM sentinel mode. In that mode, the target LLM must end each response with exactly one of:

- `<AUTO_CONTINUE>` — run another round
- `<AUTO_COMPLETE>` — finish successfully

Missing or invalid markers stop auto-pilot safely. This still runs the target LLM; it only avoids the additional reviewer LLM call.

### `--non-interactive`

Non-interactive mode. Does not start the stdin loop. If a file path is given as a positional argument, it is processed and the program exits immediately.

Instruction files such as `AGENTS.md` are loaded as in an interactive run, except with `--embedded`. Set `UAGENT_LOAD_INSTRUCTIONS=0` to load none, for example in CI that handles files you do not trust. See [Instruction files](ENVIRONMENT.md#instruction-files).

```
uag --non-interactive README.md
uag --non-interactive --workdir /tmp/project
```

______________________________________________________________________

## Token counts

The full-screen CLI shows token counts at the bottom of the screen, the GUI in its status bar, and the Web UI below the input field. `:tokens` prints the same line.

```text
ctx 48,210/200k (24%) | Session: in 120,430 / cached 98,000 / out 3,400
```

| Display | Meaning |
|---|---|
| `ctx 48,210` | Size of the conversation now. It is updated by each response; tool results that follow are added by the next one. It shrinks when the history is compressed |
| `/200k (24%)` | The most the model can handle at once, and the share in use. Not shown when the limit is unknown |
| `~` (before the number) | Partly estimated, for example before the first response or right after the history was compressed. The next response that reports its usage normally corrects it |
| `in` | Total sent to the model, including `cached` |
| `cached` | The part of `in` that was read from the provider's cache. Many providers charge less for it |
| `out` | Total returned by the model, including reasoning |

- The `ctx` percentage tells how much room is left; the `Session` numbers tell how much has been used.
- It is normal for `in` to be much larger than `ctx`. The model takes the whole conversation as input on every call, and all of it is added to `in` each time. With tools, one request can take many calls.
- The `Session` totals return to 0 when `uag` restarts or switches to another session. Each Web room has its own counts.
- Counts the provider does not report are left out. On a narrow screen only `ctx` is shown; the GUI shows the rest when you point at it.
- These numbers are a guide, not a bill. Check your provider's console for exact usage.

Set `UAGENT_SHOW_USAGE=0` to hide the line. `:tokens` still works.

Programs get the same numbers as data; the display setting does not affect them.

| Output | Where |
|---|---|
| AG-UI (`/agui/run`, used by `uag-sdk`) | A `token_usage` CUSTOM event after each model call, and `context` and `usage` in `RUN_FINISHED`. `usage` counts one run |
| Editor WebSocket server | `context` and `usage` in the result of `chat` |

______________________________________________________________________

## Web server options (`uagw`)

### `--host <address>`

Bind address for the Web server (default: `127.0.0.1`, overridable by `UAGENT_WEB_HOST`).

By default, the Web server listens on localhost only (`127.0.0.1`). To make it accessible from other machines on the network, use `--host 0.0.0.0`.

```env
UAGENT_WEB_ALLOWED_ORIGINS=http://192.168.1.10:8000
```

```
uagw --host 0.0.0.0
uagw --host 192.168.1.10
```

### `--use-tool` / `--no-use-tool`

Enable or disable sending tool definitions to the LLM. Overrides `UAGENT_USE_TOOL`.

### `--computer-use` / `--no-computer-use`

Enable or disable Computer Use. Overrides `UAGENT_COMPUTER_USE`.

### `--no-frontend`

Run API-only without HTML templates or static frontend files.

### `--embedded`

Disable the session store, hide tool-management tools (`tool_catalog`, `tool_load`, `unload_tool`), and load no instruction files unless `UAGENT_LOAD_INSTRUCTIONS=1` is set.

______________________________________________________________________

## A2A server options (`uaga`)

### `--host <address>`

Bind address for the A2A HTTP server (default: `0.0.0.0`, overridable by `UAGENT_A2A_HOST`).

### `--port <number>`

Port number for the A2A HTTP server (default: `8765`, overridable by `UAGENT_A2A_PORT`).

### `--reload`

Enable hot reload on code changes (default: off, overridable by `UAGENT_A2A_RELOAD`).

```
uaga --host 127.0.0.1 --port 8080 --reload
```

### `--use-tool` / `--no-use-tool`

Enable or disable sending tool definitions to the LLM. Overrides `UAGENT_USE_TOOL`.

### `--computer-use` / `--no-computer-use`

Enable or disable Computer Use. Overrides `UAGENT_COMPUTER_USE`.

### `--embedded`

Disable the session store, hide tool-management tools (`tool_catalog`, `tool_load`, `unload_tool`), and load no instruction files unless `UAGENT_LOAD_INSTRUCTIONS=1` is set.

______________________________________________________________________

## Related environment variables

| Variable | Description |
|---|---|
| `UAGENT_PROVIDER` | LLM provider name (required at startup) |
| `UAGENT_*_API_KEY` | API key for the selected provider |
| `UAGENT_WORKDIR` | Default working directory |
| `UAGENT_WEB_HOST` | Web server bind address (default: `127.0.0.1`) |
| `UAGENT_A2A_HOST` | A2A server bind address (default: `0.0.0.0`) |
| `UAGENT_A2A_PORT` | A2A server port (default: `8765`) |
| `UAGENT_A2A_RELOAD` | Enable A2A hot reload by default |
| `UAGENT_USE_TOOL` | Disable tools when set to `0`, `false`, `no`, or `off` |
| `UAGENT_COMPUTER_USE` | Enable or disable Computer Use by default |
| `UAGENT_SESSION_STORE` | Enable or disable the session store; Embedded mode forces `0` |
| `UAGENT_PLUGIN_DIRS` | Additional plugin search directories |
| `UAGENT_AUTO_SENTINEL` | Opt into single-LLM auto-pilot sentinel mode when set to `1` |
| `UAGENT_CONSECUTIVE_TOOL_CALL_LIMIT` | Maximum consecutive rounds using one tool name (arguments may vary; a mixed-tool round resets the streak; default: `50`) |
| `UAGENT_MAX_TOOL_ROUNDS` | Maximum LLM/tool rounds per user operation (default: `512`) |
| `UAGENT_SHRINK_CNT` | Optional auto-shrink threshold in messages (`0`/unset = disabled) |
| `UAGENT_SHRINK_KEEP_LAST` | Messages to retain after shrink (default: `20`) |
| `UAGENT_LANG` | Interface language (`ja`, `en`, etc.) |

For the full list of environment variables, see [ENVIRONMENT.md](ENVIRONMENT.md).

______________________________________________________________________

## Examples

### Minimal start with OpenAI

```
set UAGENT_PROVIDER=openai
set UAGENT_OPENAI_API_KEY=sk-...
uag
```

### Local Ollama with basic tools only

```
set UAGENT_PROVIDER=ollama
set UAGENT_OLLAMA_DEPNAME=qwen2.5:7b
uag
```

### Web server on all interfaces

```
set UAGENT_WEB_HOST=0.0.0.0
set UAGENT_WEB_ALLOWED_ORIGINS=http://192.168.1.10:8000
uagw
```

or

```
set UAGENT_WEB_ALLOWED_ORIGINS=http://192.168.1.10:8000
uagw --host 0.0.0.0
```

### A2A server on localhost with custom port

```
uaga --host 127.0.0.1 --port 8080
```

### Disable tools for a small model

```
uag --no-use-tool
```

### Non-interactive file processing

```
uag --non-interactive README.md
```
