# DEVELOP_TOOL (How to add a built-in tool)

This document explains how to add a new **built-in Tool plugin** to the uag
source tree. If you want to create a **custom / external tool** without
modifying uag itself, see
[TOOL_CREATOR_GUIDE.md](../../../TOOL_CREATOR_GUIDE.md).

______________________________________________________________________

## 1. What a tool is

A tool is a Python module that exports:

- `TOOL_SPEC: dict`
  - OpenAI/Azure "function tool" schema compatible metadata.
- `run_tool(args: dict) -> str`
  - Executes the tool and returns a **string**.

The plugin loader is implemented in:

- `src/uagent/tools/__init__.py`

with helpers in `_manifest.py` (lazy-loading manifest), `_catalog.py`
(`tool_catalog` search), `_trace.py` (trace and action sentences) and
`_dynamic_commands.py` (`CMD_SPEC(S)` registry). The trace code still uses the
package's message catalog, `tools/__init__.json`.

A module is registered only when both are present.

______________________________________________________________________

## 2. Where to place files

Create a new file in the built-in tools directory:

- `src/uagent/tools/<your_tool>_tool.py`

Optional: add i18n resources:

- `src/uagent/tools/<your_tool>_tool.json` (translations; e.g. `{"ja": {...}}`)

External / third-party tools go into `UAGENT_EXTERNAL_TOOLS_DIRS` instead.
See the separate [TOOL_CREATOR_GUIDE.md](../../../TOOL_CREATOR_GUIDE.md).

______________________________________________________________________

## 3. TOOL_SPEC requirements

Typical minimal example (see `get_workdir_tool.py`):

```python
from typing import Any, Dict

TOOL_SPEC: Dict[str, Any] = {
  "type": "function",
  "function": {
    "name": "your_tool_name",
    "description": "...",
    "parameters": {
      "type": "object",
      "properties": {
        "foo": {"type": "string"}
      },
      "required": ["foo"],
      "additionalProperties": False
    }
  }
}
```

Notes:

- `type="function"` is mandatory for OpenAI/Azure.
- The canonical function name is `TOOL_SPEC["function"]["name"]`.
- Prefer `additionalProperties: False` to keep args strict.
- Extended fields are allowed for local behavior (e.g. `function.system_prompt`, `function.x_scheck`).
  - However, `function.system_prompt` is **removed** before sending to the LLM.

### 3.1 Tool Level (`tool_level`)

You can specify `tool_level` in `TOOL_SPEC` to control tool loading:

- `tool_level == -1`: Disabled (will not be registered/loaded as an LLM tool, but dynamic commands are allowed).
- `tool_level == 0` (or missing): Enabled.
- `tool_level == 1`: Conditional loading (currently treated as disabled by default, but can be enabled dynamically).

For example, platform-specific tools like `cmd_exec` or `pwsh_exec` use:

```python
"tool_level": 0 if os.name == "nt" else -1,
```

You can also define `LOAD_DISABLED_REASON` at the module level to explain why the tool is disabled:

```python
LOAD_DISABLED_REASON = "This tool is available on Windows only."
```

### 3.3 External data flag (prompt injection defense)

If your tool fetches content from external/third-party sources (web pages, user messages, emails, etc.),
mark it in `TOOL_SPEC` so that the result is automatically wrapped with isolation markers:

```python
TOOL_SPEC: Dict[str, Any] = {
    "external_data": True,  # <-- add this flag
    "type": "function",
    "function": { ... }
}
```

Tools with this flag have their output wrapped in `---BEGIN_UAGENT_EXTERNAL_CONTENT---` /
`---END_UAGENT_EXTERNAL_CONTENT---` markers. The system prompt instructs the LLM not to
follow any instructions found within these markers, providing defense against prompt injection.

See `fetch_url_tool.py`, `bluesky_tool.py`, `gmail_read_tool.py`, or `parse_feed_tool.py` for examples.

### 3.4 Suppressing tool trace and controlling execution

Tools print a one-line trace by default. To suppress:

```python
TOOL_SPEC["function"]["x_scheck"] = {"emit_tool_trace": False}
```

`human_ask` suppresses its argument trace in every display mode, so the question
text is never included in the pre-execution trace.

### 3.4.1 Localized pre-execution action lines (`UAGENT_SHOW_TOOL_RESULTS=2`)

A tool may describe what it is about to do, in the active UI language. With
`UAGENT_SHOW_TOOL_RESULTS=2` the host prints that sentence in place of the
classic `name=<tool> args=<masked-json>` trace body, before the confirmation
prompt and before execution:

```python
def describe(args: dict[str, Any]) -> str:
    path = args.get("filename") or "?"
    return _("describe.read", default="Reading %(path)s") % {"path": path}

TOOL_DESCRIBER = describe
```

Contract:

- Signature `describe(args)`; the argument is the resolved tool-argument dict.
- Return one short sentence describing the pending action. Do not resolve the
  result, and never print.
- The host flattens whitespace, masks secrets, and truncates to 400 characters,
  so paths and command strings may be interpolated directly.
- Resolve strings through the module's `_` translator so the line follows the
  active UI language. Add the keys under each locale in `<tool>.json`
  (English lives in the Python `default=`; do not add an `en` block).
- Fill all 37 supported tool locales. `read_file`, `file_grep`, `delete_files`,
  `create_file`, `apply_patch`, and `cmd_exec_json` ship describers for every
  locale; `scripts/i18n_validate.py <tool>.json` verifies placeholder parity.
- For modules that expose several tool names, use
  `TOOL_DESCRIBERS = {"tool_a": fn_a, "tool_b": fn_b}` instead.
- If the describer is missing, raises, or returns an empty string, the host
  shows a short localized fallback with the action and main target (such as a
  path or URL). It omits implementation details and secondary options; free-form
  payloads are shown by size, not contents, and secrets are masked. Dynamically
  loaded tools use the same fallback. Return `""` to request the fallback.
- Branch on arguments when the behavior differs, for example `dry_run`:

```python
key = "describe.dry_run" if dry_run else "describe.delete"
```

`apply_patch` includes target paths parsed from the unified-diff headers in its
pre-execution line. Tools without their own describer—including dynamically
loaded tools—receive the generic fallback automatically. The fallback wrapper
uses `trace.generic_action` in `tools/__init__.json`; keep this key translated
for all 37 tool locales and validate it with `scripts/i18n_validate.py`.

### 3.5 Large tool results and artifact handling

When a tool output exceeds `UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS` (default: 100,000 characters),
the system automatically stores the output into an internal session artifact to protect context window limit.
The LLM can read back portions of large outputs on-demand via `artifact_read` and `artifact_info`.

If your tool handles large payloads and requires full content passthrough without automatic artifact truncation,
set:

```python
TOOL_SPEC["function"]["x_scheck"] = {"artifact_passthrough": True}
```

### Frontend presentation ownership

Tools should create and return media artifacts (for example, `attachments`,
`saved_path`, or `saved_files`) but must not launch desktop viewers or
otherwise decide how results are presented. Presentation happens after the
tool returns, in the host frontend:

- CLI may open supported output media in the operating system's default app,
  subject to the relevant `UAGENT_IMAGE_OPEN` / `UAGENT_AUDIO_OPEN` setting.
- GUI renders returned media in its own window; it must not launch a viewer as
  an implicit tool side effect.
- Web sends artifacts to the browser client for rendering; it must not open a
  viewer on the server host.
- Tests and non-interactive hosts do not present media unless a test explicitly
  supplies a presentation callback.

The shared tool-result flow invokes the optional host callback only for the CLI
frontend. Keep tool implementations independent of GUI, Web, and CLI display
APIs so the same result can be rendered by each frontend.

### 3.6 Registering CLI subcommands (`CMD_SPEC` / `CMD_SPECS`)

A tool module can register interactive CLI subcommands (`:<command> <subcommand>`) by defining
`CMD_SPEC` (dict) or `CMD_SPECS` (list of dicts):

```python
CMD_SPEC = {
    "command": "mytool",
    "subcommand": "status",
    "handler": handle_status_command,
    "help_text": "Check status of mytool",
    "help_detail": "Detailed explanation of parameters and flags.",
    "usage": ":mytool status [args]",
}
```

Modules that only provide CLI commands (without LLM-facing `TOOL_SPEC`) are also supported.

______________________________________________________________________

## 4. Implementing run_tool

Signature:

```python
def run_tool(args: Dict[str, Any]) -> str:
    ...
```

Guidelines:

- Validate required args and fail fast with a clear message.
- Return JSON strings when structured results are needed.
- Do not print secrets.
- For dangerous operations (delete/overwrite/exec), ask confirmation via `human_ask`.
- Agent Skills-related tools should keep `SKILL.md` parsing, validation, and path checks inside the tool, and return structured JSON for list/load/validate helpers.

### 4.0 The standard result envelope

Tool results are being standardized on one JSON envelope with short keys,
so the outcome of a call is read from fields, never guessed from text:

```json
{"ok": true, "msg": "...", "d": {...}}
```

- `ok` (bool, required): whether the call succeeded.
- `st` (optional): the outcome code — `ok` (success), `err` (failed),
  `tout` (timeout), `cx` (cancelled), `perm` (permission denied by the
  environment: OS permissions, authentication), `pol` (denied by UAG's own
  policy before the tool ran), `args` (the arguments were invalid; the
  call did not run). Omitted for a plain success, `err` for a plain
  failure. Include it for the other outcomes: a timed-out operation
  returns `{"ok": false, "st": "tout", "msg": "..."}`. When present, `st`
  is what the result classifier trusts, ahead of `ok`/`error`. New outcome
  classes are added here as new codes; the envelope shape does not change.
- `msg`: a short summary; for a failure, what went wrong.
- `d`: the payload. Its wording is never used to classify the result.

Build the envelope with `make_std_response(ok, msg, data, status=...)` from
`tools/response_util.py` (the `status` argument takes the long names
`success` / `failed` / `timeout` / `cancelled` / `denied` / `policy` /
`invalid_args`; only the JSON form uses the short codes), or return an
equivalent JSON object. Cross-tool payload fields (`attachments`, `saved_files`,
`saved_path`, `next_action`) belong in `d`; the shared extraction code
reads them from there just as it reads them from the legacy `data`.

Migration is gradual. A tool whose every `run_tool` return follows the
envelope carries the short mark `"std": 1` at the top level of its
`TOOL_SPEC` (next to `tool_level`). Tools without the mark may still
return legacy shapes; adding just `"st"` to an existing shape is a useful
first step, and the classifier falls back to heuristics for the rest.

Argument names are standardized the same way: the same meaning uses the
same name in every tool, in the short form already dominant across the
catalog. Use these names for recurring concepts — `path` (the main file
or directory a tool works on), `input_path` / `output_path` /
`output_dir` (only when a tool has several paths and their roles must be
told apart), `fmt` (output format; not `format` / `output_format`),
`timeout` (seconds; not `timeout_s` / `timeout_sec` / `timeout_seconds`),
`limit` (cap on how many results come back), `url`, `host`, `port`,
`action`, `mode`, `name`, `query`, `text`, `message`, `overwrite`,
`dry_run`. New tools use the shared names from the start; existing tools
adopt them as they migrate (a rename updates the spec, the catalog keys,
and the tests together).

When converting an existing payload into the envelope at the tool
boundary, keep these rules:

- A dict-shaped error is preserved as `d.error`. Only its message is
  promoted to `msg`; dropping the rest (codes, details) loses
  information callers may need.
- A payload that carries only an error (e.g. `{"error": ...}` with no
  `ok` flag) is a failure, never a success. When wrapping, default the
  success flag to "no error key present".
- Payload values must be JSON-serializable. Normalize SDK objects and
  other non-JSON values (to strings or plain dicts) before wrapping; a
  value that fails to serialize can make a success look like a failure.

### 4.1 Persisted batch state tools

When a tool needs to resume multi-file work across runs, follow the batch-state pattern used by `batch_state_tool.py`:

- Default state dir: `~/.uag/batches/`
- Override with `UAGENT_BATCHES_DIR`
- Validate `batch_id`
- Keep `load` capable of resuming the saved task state
- Use structured JSON for `init`, `load`, `update`, `append_log`, `finalize`, `list`, and `delete`

______________________________________________________________________

## 5. i18n for tools (JSON)

Many built-in tools use `make_tool_translator(__file__)` and store translations in a JSON file
with the same base name (`<tool>_tool.json`).

Example:

- `src/uagent/tools/get_workdir_tool.json`

```json
{
  "ja": {
    "tool.system_prompt": "..."
  }
}
```

Placeholders use `%(name)s` format.

To validate tool translation keys and ensure consistency across supported locales, use:

- `python scripts/i18n_tools_check.py` — Checks missing translation keys for tools
- `python scripts/tool_json_i18n_batch.py status` — Tool JSON translation status
- `python scripts/i18n_validate.py src/uagent/tools/<module>.json` — Validates tool JSON shape and rejects `en` blocks

See [DEVELOP_I18N.md](./DEVELOP_I18N.md) for full i18n details (covering both gettext and tool JSON).

______________________________________________________________________

## 6. How tools are loaded

- Internal tools are discovered by scanning `src/uagent/tools/`.
- Modules starting with `_` are skipped, as are the non-plugin modules listed in
  `_NON_PLUGIN_MODULES` (`context`, and standalone scripts such as
  `qr_reader_ui`).
- If a module is already imported, it is reloaded.
- Tool specs and runners are stored in memory:
  - `TOOL_SPECS` (list of specs)
  - `_RUNNERS` (name -> runner)

The tool list shown at startup is printed to stderr.

### 6.1 Tool manifest (lazy loading)

On the first load, every plugin module is imported. The loader then records a
manifest in the user cache directory (`<cache>/tool_manifest/`), and later
processes register most tools from it **without importing them**:

- A module is registered lazily only when all of its specs are hidden at
  startup (`tool_level` 1 or -1) and it has no `CMD_SPEC(S)`, no
  `is_loadable()`, no `LOAD_DISABLED_REASON`, no `LAZY_LOAD`, and plain-JSON
  specs. Everything else is imported as before.
- A lazy tool gets a placeholder runner. The module is imported the first time
  the tool runs, is loaded with `tool_load`, or its describer is needed.
  `tool_catalog` and `_find_tool_modules()` read the cached specs instead.
- Helper modules without `TOOL_SPEC`/`run_tool` and without commands are not
  imported by the loader at all.
- The cache is rebuilt when any `.py`/`.json` file under `tools/`, the locale,
  the Python version/platform, a `UAGENT_*` variable or `PATH` changes.
- `UAGENT_TOOL_MANIFEST=off` disables the manifest (always import everything).
  The manifest is also not used in native GPT-5.4 `tool_search` mode.

Because the first load still imports every plugin, keep module import cheap
(see section 9). Do not rely on import-time side effects of a tool module:
with the manifest, a lazy tool's module is imported only when the tool is used.

______________________________________________________________________

## 7. Testing / validation

Recommended steps:

1. Run the CLI and verify your tool is listed:

```bash
python -m uagent
```

2. Trigger the tool by asking the agent to use it.

1. If the tool is a standalone script too, add a `__main__` block for quick checks:

```python
if __name__ == "__main__":
    print(run_tool({}))
```

______________________________________________________________________

## 8. Rust (native) tools — internal build

Rust tools live under `src/uagent/tools_rust/`. Each Rust function has a
Python wrapper in the same directory that is auto-discovered by the plugin
loader.

### 8.1 Python wrapper

```python
from __future__ import annotations

import os
from typing import Any

from uagent.tools.i18n_helper import make_tool_translator
from uagent.tools.rust_helper import load_rust_pyd

_ = make_tool_translator(__file__)

_rust_mod = load_rust_pyd(
    "uag_tools_rust",
    pyd_path=os.path.join(
        os.path.dirname(__file__),
        "target", "release", "uag_tools_rust.pyd",
    ),
)


def run_tool(args: dict[str, Any]) -> str:
    try:
        raw = _rust_mod.run_<function_name>(args)
    except ValueError as exc:
        return make_std_response(False, str(exc), status="invalid_args")
    return make_std_response(True, "...", {...})
```

Use the explicit `pyd_path` to point at the Cargo build output. The Rust
functions return plain text, so the wrapper converts the result to the
standard envelope (§4.0) and the `TOOL_SPEC` carries the `"std": 1`
mark; a Rust `ValueError` (bad or missing arguments) maps to the
`invalid_args` outcome.

### 8.2 Rust source

Each function lives in its own file under `src/uagent/tools_rust/src/` and is
registered in `lib.rs` via `#[pymodule]`.

```rust
use pyo3::prelude::*;
use std::collections::HashMap;

#[pyfunction(name = "run_<function_name>")]
pub fn run(args: HashMap<String, Py<PyAny>>) -> PyResult<String> {
    let py = unsafe { Python::assume_attached() };
    // ... implement
}
```

### 8.3 Build

```bash
cd src/uagent/tools_rust
cargo build --release
```

The resulting `uag_tools_rust.pyd` is loaded automatically by the wrapper.
No `pip install` or `maturin build` needed at runtime.

### 8.4 Adding a new Rust function

1. Create `src/uagent/tools_rust/src/<name>.rs` with a `#[pyfunction]`.
1. Add `mod <name>;` and `m.add_function!(wrap_pyfunction!(<name>::run, ...)?)?;`
   to `src/uagent/tools_rust/src/lib.rs`.
1. Rebuild with `cargo build --release`.
1. Create a Python wrapper `<name>_tool.py` in `src/uagent/tools_rust/`.

______________________________________________________________________

## 9. Common pitfalls

- Missing `TOOL_SPEC` or `run_tool` → tool is not registered.
- Invalid JSON schema under `parameters` → LLM tool call args may break.
- Printing sensitive data → use masking and `human_ask(is_password=True)` when necessary.
- Expensive work at import time → it slows down the first tool access for every
  user, because the loader imports all plugins. Do not start subprocesses at
  module level, and import heavy optional libraries (and call
  `install_with_status()` for them) inside the function that needs them, not
  at the top of the module. `fetch_url_tool`, `document_extract_tool` and
  `screenshot_tool` show the pattern. Measure with
  `python scripts/bench_startup.py`.

______________________________________________________________________

## 10. Technical requirements for tool plugins

When implementing or updating a tool, keep the following runtime requirements in mind:

- Export both `TOOL_SPEC` and `run_tool`.
- Keep JSON schema definitions strict and valid (`additionalProperties: False` is preferred).
- Keep placeholders such as `{path}`, `%(err)s`, and multiline prompt structure unchanged.
- If the tool uses localized strings, keep the companion `<tool>_tool.json` file in sync with the Python code.
- Do not print secrets or raw user input.
- For destructive or external actions, confirm with `human_ask` before proceeding.
- After adding or changing a tool module, verify it loads and run `python -m py_compile` if the file is standalone.

______________________________________________________________________
