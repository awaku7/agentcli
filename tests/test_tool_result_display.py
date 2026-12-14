from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.llm_flow_helpers import (
    _cli_tool_result_display_enabled,
    _cli_tree_result_display_enabled,
    _host_tool_result_display_enabled,
    _tool_result_status,
)


def test_tree_result_display_is_mode2_and_cli_only(monkeypatch) -> None:
    core = SimpleNamespace(_is_web=False, IS_GUI=False)

    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    assert _cli_tree_result_display_enabled(core) is True

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "1")
    assert _cli_tree_result_display_enabled(core) is False
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "0")
    assert _cli_tree_result_display_enabled(core) is False
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    assert (
        _cli_tree_result_display_enabled(SimpleNamespace(_is_web=True, IS_GUI=False))
        is False
    )
    assert (
        _cli_tree_result_display_enabled(SimpleNamespace(_is_web=False, IS_GUI=True))
        is False
    )


def test_tool_result_display_is_opt_in_and_cli_only(monkeypatch) -> None:
    core = SimpleNamespace(_is_web=False, IS_GUI=False)

    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    assert _cli_tool_result_display_enabled(core) is False

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "1")
    assert _cli_tool_result_display_enabled(core) is True
    assert (
        _cli_tool_result_display_enabled(SimpleNamespace(_is_web=True, IS_GUI=False))
        is False
    )
    assert (
        _cli_tool_result_display_enabled(SimpleNamespace(_is_web=False, IS_GUI=True))
        is False
    )


def test_tool_trace_timestamp_is_opt_in(monkeypatch) -> None:
    from uagent.runtime.tool_result_display import tool_trace_timestamp_enabled

    monkeypatch.delenv("UAGENT_TOOL_TRACE_TIMESTAMP", raising=False)
    assert tool_trace_timestamp_enabled() is False
    monkeypatch.setenv("UAGENT_TOOL_TRACE_TIMESTAMP", "0")
    assert tool_trace_timestamp_enabled() is False
    monkeypatch.setenv("UAGENT_TOOL_TRACE_TIMESTAMP", "1")
    assert tool_trace_timestamp_enabled() is True
    monkeypatch.setenv("UAGENT_TOOL_TRACE_TIMESTAMP", "yes")
    assert tool_trace_timestamp_enabled() is True
    monkeypatch.setenv("UAGENT_TOOL_TRACE_TIMESTAMP", "banana")
    assert tool_trace_timestamp_enabled() is False


def test_tool_trace_line_timestamp_opt_in(monkeypatch) -> None:
    import re
    from types import SimpleNamespace

    from uagent import core
    from uagent.tools import _trace as tools

    lines: list[str] = []
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools, "_emit_trace_line", lambda line, kind="tool": lines.append(line)
    )
    monkeypatch.setattr(
        tools, "get_callbacks", lambda: SimpleNamespace(tool_trace=None)
    )

    monkeypatch.delenv("UAGENT_TOOL_TRACE_TIMESTAMP", raising=False)
    tools._emit_tool_trace("probe", {})
    assert len(lines) == 1
    assert lines[0].startswith("[TOOL] ")
    assert not re.match(r"\[TOOL\] \d{4}-\d{2}-\d{2} ", lines[0])

    lines.clear()
    monkeypatch.setenv("UAGENT_TOOL_TRACE_TIMESTAMP", "1")
    tools._emit_tool_trace("probe", {})
    assert len(lines) == 1
    assert re.match(r"\[TOOL\] \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", lines[0])


def test_fullscreen_cli_tool_trace_omits_redundant_tool_prefix(monkeypatch) -> None:
    import re
    from types import SimpleNamespace

    from uagent import core
    from uagent.cli_impl import console_view
    from uagent.tools import _trace as tools

    lines: list[str] = []
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setenv("UAGENT_TOOL_TRACE_TIMESTAMP", "1")
    monkeypatch.setattr(console_view, "active_view", lambda: object())
    monkeypatch.setattr(tools, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools, "_emit_trace_line", lambda line, kind="tool": lines.append(line)
    )
    monkeypatch.setattr(
        tools, "get_callbacks", lambda: SimpleNamespace(tool_trace=None)
    )

    tools._emit_tool_trace("probe", {})

    assert len(lines) == 1
    assert "probe" in lines[0]
    assert not lines[0].startswith("[TOOL]")
    assert re.match(r"^\[\d{2}:\d{2}:\d{2}\] ", lines[0])
    assert not re.search(r"\d{4}-\d{2}-\d{2}", lines[0])


def test_python_exec_trace_emits_source_by_default_as_highlightable_segment(
    monkeypatch,
):
    from types import SimpleNamespace

    from uagent import core
    from uagent.cli_impl import console_view
    from uagent.tools import _trace as tools

    emitted: list[tuple[str, str]] = []
    code = "print('hello')\\nprint('world')"
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(console_view, "active_view", lambda: object())
    monkeypatch.setattr(tools, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(tools, "_localized_tool_action", lambda *_: "Run Python code")
    monkeypatch.setattr(tools, "_generic_action_details", lambda *_: ['code="..."'])
    monkeypatch.setattr(tools, "_mask_args", lambda args, **_kwargs: args)
    monkeypatch.setattr(
        tools,
        "_emit_trace_line",
        lambda line, kind="tool": emitted.append((line, kind)),
    )
    monkeypatch.setattr(
        tools, "get_callbacks", lambda: SimpleNamespace(tool_trace=None)
    )
    monkeypatch.setattr(tools, "_PENDING_TRACES", [])
    monkeypatch.delenv("UAGENT_TOOL_ARGS", raising=False)

    tools._emit_tool_trace("python_exec", {"code": code})

    assert ("└ code:", "tool") in emitted
    assert (
        "    print('hello')\n    print('world')",
        "tool_code",
    ) in emitted


def test_python_exec_display_preserves_string_escape_sequences():
    from uagent.tools._trace import _expand_escaped_python_newlines

    code = "print('hello\\nworld')"

    assert _expand_escaped_python_newlines(code) == code


def test_host_tool_result_display_is_enabled_for_gui_and_web(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_core = SimpleNamespace(_is_web=True, IS_GUI=False)
    gui_core = SimpleNamespace(_is_web=False, IS_GUI=True)

    # The developer shell may already export the opt-in; start from unset.
    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    assert _host_tool_result_display_enabled(web_core) is False
    assert _host_tool_result_display_enabled(gui_core) is False
    assert (
        _host_tool_result_display_enabled(SimpleNamespace(_is_web=False, IS_GUI=False))
        is False
    )
    assert _host_tool_result_display_enabled(None) is False

    # GUI/Web use the same explicit opt-in as the CLI.
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "1")
    assert _host_tool_result_display_enabled(web_core) is True
    assert _host_tool_result_display_enabled(gui_core) is True


def test_tool_result_status_classifies_common_results() -> None:
    assert _tool_result_status({"ok": True}) == "success"
    assert _tool_result_status({"ok": False, "error": "nope"}) == "failed"
    assert _tool_result_status({"status": "cancelled"}) == "cancelled"
    assert _tool_result_status({"cancelled": True}) == "cancelled"
    assert _tool_result_status({"timed_out": True, "cancelled": True}) == "timeout"
    assert (
        _tool_result_status({"timeout": True, "ok": False, "error": "expired"})
        == "timeout"
    )
    assert _tool_result_status({"timeout": False, "ok": False}) == "failed"
    assert _tool_result_status({"timed_out": False, "cancelled": False}) == "success"
    assert _tool_result_status("[tool runtime error] failed") == "failed"
    assert _tool_result_status("[tool argument error] bad alias") == "invalid_args"
    assert _tool_result_status("[tool error] unknown tool") == "failed"
    assert _tool_result_status("  Error: plugin failed") == "failed"
    assert _tool_result_status("エラー: コマンドを実行できません") == "failed"
    assert _tool_result_status("[ツール引数エラー] 引数不正") == "invalid_args"
    assert _tool_result_status("[ツール実行時エラー] 実行失敗") == "failed"
    assert _tool_result_status("[get_env error] missing") == "failed"
    assert _tool_result_status("[tool policy] confirmation denied") == "policy"
    assert _tool_result_status({"status": "blocked"}) == "failed"
    assert _tool_result_status({"status": "timed_out"}) == "timeout"
    assert _tool_result_status("timeout: tool request expired") == "timeout"
    assert _tool_result_status("[python_exec timeout] exceeded limit") == "timeout"
    assert _tool_result_status("MCP_CANCELLED") == "cancelled"
    assert _tool_result_status("request timed out") == "success"
    assert _tool_result_status("timeout = 30; cancelled = False") == "success"
    assert _tool_result_status("source code: request cancelled") == "success"


def test_translated_tool_errors_keep_explicit_status(monkeypatch) -> None:
    from uagent.tools import i18n_helper

    monkeypatch.setattr(i18n_helper, "get_locale", lambda: "fr")
    monkeypatch.setattr(
        i18n_helper,
        "_load_tool_dict",
        lambda _path: {"fr": {"err.path_required": "Erreur : 'path' est requis."}},
    )
    translate = i18n_helper.make_tool_translator(__file__)
    message = translate("err.path_required", default="Error: path is required.")
    assert str(message) == "Erreur : 'path' est requis."
    assert message._uag_execution_status == "failed"
    assert message.format()._uag_execution_status == "failed"

    # bash_exec formats with .format(); pwsh_exec uses % interpolation.
    bash_timeout = translate(
        "err.timeout",
        default="[bash_exec timeout] exceeded {seconds}s",
    )
    assert bash_timeout.format(seconds=12)._uag_execution_status == "timeout"
    pwsh_timeout = translate(
        "err.timeout",
        default="[pwsh_exec timeout] exceeded %(seconds)s seconds",
    )
    assert (pwsh_timeout % {"seconds": 12})._uag_execution_status == "timeout"
    assert str(bash_timeout.format(seconds=12)).startswith("[bash_exec timeout]")
    assert str(pwsh_timeout % {"seconds": 12}).startswith("[pwsh_exec timeout]")

    complete = translate("msg.completed", default="Processed {count} files.")
    assert complete.format(count=2) == "Processed 2 files."
    assert getattr(complete, "_uag_execution_status", None) is None


def test_upnp_error_uses_the_standard_envelope(monkeypatch) -> None:
    from uagent.tools import upnp_device_info_tool

    def fail_fetch(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(upnp_device_info_tool, "fetch_url_text", fail_fetch)

    result = upnp_device_info_tool.run_tool(
        {"location": "http://192.0.2.1/description.xml"}
    )

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["msg"] == "offline"
    assert payload["d"] == {"location": "http://192.0.2.1/description.xml"}
    assert _tool_result_status(payload) == "failed"


def test_pdf_export_generation_error_keeps_explicit_status(
    monkeypatch, tmp_path
) -> None:
    from uagent.tools import pdf_export_tool

    log_path = tmp_path / "session.jsonl"
    log_path.write_text('{"role":"user","content":"hello"}\n', encoding="utf-8")

    def fail_generate(*args, **kwargs):
        raise RuntimeError("renderer unavailable")

    monkeypatch.setattr(pdf_export_tool, "_generate_pdf_from_html", fail_generate)

    result = pdf_export_tool.run_tool(
        {"log_path": str(log_path), "output_path": str(tmp_path / "session.pdf")}
    )

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["msg"].startswith("Error generating PDF:")
    assert _tool_result_status(payload) == "failed"


def test_system_reload_error_keeps_explicit_status(monkeypatch) -> None:
    from uagent.tools import system_reload_tool

    monkeypatch.setattr(system_reload_tool, "_stop_running_backgrounds", lambda: [])
    monkeypatch.setattr(system_reload_tool, "_restore_runtime_boundaries", lambda: None)
    monkeypatch.setattr(
        system_reload_tool,
        "sys",
        SimpleNamespace(modules={"uagent.tools": object()}),
    )

    def fail_reload(module):
        raise RuntimeError("reload failed")

    monkeypatch.setattr(system_reload_tool.importlib, "reload", fail_reload)

    result = system_reload_tool.run_tool({})

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["msg"] == "Error during system reload: reload failed"
    assert _tool_result_status(payload) == "failed"


def test_generate_image_validation_error_uses_the_standard_envelope(
    monkeypatch,
) -> None:
    import uagent.llmcapa_util as llmcapa_util
    from uagent.tools import generate_image_tool

    monkeypatch.setattr(generate_image_tool, "_get_provider", lambda: "openai")
    monkeypatch.setattr(
        generate_image_tool,
        "_get_image_depname",
        lambda get_env, provider: "gpt-image-1",
    )
    monkeypatch.setattr(llmcapa_util, "check_image_output_support", lambda *args: None)
    monkeypatch.setattr(llmcapa_util, "check_image_size", lambda *args: None)

    result = generate_image_tool.run_tool(
        {"prompt": "test prompt", "partial_images": "not-an-integer"}
    )

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["msg"] == "[generate_image] partial_images must be an integer"
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_img2img_validation_error_uses_the_standard_envelope(
    monkeypatch, tmp_path
) -> None:
    import uagent.llmcapa_util as llmcapa_util
    from uagent.tools import img2img_tool

    image_path = tmp_path / "input.png"
    image_path.write_bytes(b"test image")
    monkeypatch.setattr(img2img_tool, "_provider", lambda: "openai")
    monkeypatch.setattr(img2img_tool, "_get_model", lambda provider: "gpt-image-1")
    monkeypatch.setattr(llmcapa_util, "check_image_output_support", lambda *args: None)
    monkeypatch.setattr(llmcapa_util, "check_image_size", lambda *args: None)

    result = img2img_tool.run_tool(
        {
            "img": str(image_path),
            "prompt": "test edit",
            "partial_images": "not-an-integer",
        }
    )

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["msg"] == "[img2img] partial_images must be an integer"
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_mcp_file_payload_error_keeps_explicit_status() -> None:
    from uagent.tools.handle_mcp_v2_tool import _format_result

    result = _format_result({"data_base64": "!not-base64!", "filename": "x.bin"})

    assert result.startswith("[Error] Failed to save returned file payload:")
    assert result._uag_execution_status == "failed"


def test_powershell_truncation_bounds_payload_and_marks_failure(monkeypatch) -> None:
    from uagent.runtime.history import truncate_output
    from uagent.tools import pwsh_exec_tool

    monkeypatch.setattr(pwsh_exec_tool.shutil, "which", lambda shell: shell)
    monkeypatch.setattr(pwsh_exec_tool, "decide_cmd_exec", None)
    monkeypatch.setattr(
        pwsh_exec_tool,
        "get_callbacks",
        lambda: SimpleNamespace(
            cmd_encoding="utf-8",
            cmd_exec_timeout_ms=120_000,
            truncate_output=truncate_output,
        ),
    )
    monkeypatch.setattr(
        pwsh_exec_tool,
        "run_interruptible",
        lambda **kwargs: SimpleNamespace(
            returncode=7, stdout="x" * 400_100, stderr="error"
        ),
    )

    result = pwsh_exec_tool.run_tool({"command": "example"})
    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["d"]["returncode"] == 7
    assert "[pwsh_exec truncated:" in payload["d"]["stdout"]
    assert len(payload["d"]["stdout"]) < 400_100
    assert _tool_result_status(payload) == "failed"


def test_display_mode_parsing_covers_default_and_localized() -> None:
    from uagent.runtime.tool_result_display import parse_tool_result_display_mode

    assert parse_tool_result_display_mode("") == 0
    assert parse_tool_result_display_mode("0") == 0
    assert parse_tool_result_display_mode("off") == 0
    assert parse_tool_result_display_mode("1") == 1
    assert parse_tool_result_display_mode("on") == 1
    assert parse_tool_result_display_mode("2") == 2
    assert parse_tool_result_display_mode("localized") == 2
    # Unknown values must not silently enable the display.
    assert parse_tool_result_display_mode("3") == 0
    assert parse_tool_result_display_mode("yes please") == 0


def test_mode_2_disables_the_result_line(monkeypatch) -> None:
    cli_core = SimpleNamespace(_is_web=False, IS_GUI=False)
    web_core = SimpleNamespace(_is_web=True, IS_GUI=False)

    # Mode 2 replaces the pre-execution [TOOL] trace with a localized action
    # sentence, so no post-execution result line is shown.
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    assert _cli_tool_result_display_enabled(cli_core) is False
    assert _host_tool_result_display_enabled(web_core) is False

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "1")
    assert _cli_tool_result_display_enabled(cli_core) is True
    assert _host_tool_result_display_enabled(web_core) is True


def test_bound_display_text_is_masked_and_bounded() -> None:
    from uagent.runtime.tool_result_display import bound_display_text

    assert len(bound_display_text("x" * 1000)) == 400
    masked = bound_display_text("api_key=abcd1234efgh")
    assert "abcd1234efgh" not in masked
    assert bound_display_text("  a\n\n b  ") == "a b"
    assert bound_display_text(None) == ""
    assert bound_display_text("x", max_chars=0) == ""


def test_build_tool_description_uses_registry_and_degrades_safely() -> None:
    from uagent import tools as tools_pkg

    def fake(args):
        return f"act:{args.get('k')}"

    def boom(args):
        raise RuntimeError("broken describer")

    tools_pkg._TOOL_DESCRIBERS["fake_tool"] = fake
    tools_pkg._TOOL_DESCRIBERS["boom_tool"] = boom
    tools_pkg._TOOL_DESCRIBERS["none_tool"] = lambda args: None
    try:
        assert tools_pkg.build_tool_description("fake_tool", {"k": 1}) == "act:1"
        assert tools_pkg.build_tool_description("boom_tool", {}) == ""
        assert tools_pkg.build_tool_description("none_tool", {}) == ""
        assert tools_pkg.build_tool_description("no_such_tool", {}) == ""
        assert tools_pkg.build_tool_description("fake_tool", None) == "act:None"
    finally:
        for name in ("fake_tool", "boom_tool", "none_tool"):
            tools_pkg._TOOL_DESCRIBERS.pop(name, None)


def test_tool_action_sentence_ignores_display_mode(monkeypatch) -> None:
    from uagent import tools as tools_pkg

    tools_pkg._TOOL_DESCRIBERS["sentence_probe"] = lambda args: "probe line"
    try:
        # The remote progress feed needs the sentence even when the local
        # trace display is in a classic mode.
        monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "0")
        assert (
            tools_pkg.tool_action_sentence("sentence_probe", {"a": 1}) == "probe line"
        )
        # Without a describer, fall back to the generic action sentence.
        generic = tools_pkg.tool_action_sentence("mystery_tool", {"path": "x.py"})
        assert "mystery_tool" in generic
    finally:
        tools_pkg._TOOL_DESCRIBERS.pop("sentence_probe", None)


def test_trace_body_switches_with_display_mode(monkeypatch) -> None:
    from uagent import tools as tools_pkg
    from uagent.runtime.tool_result_display import tool_result_display_mode

    tools_pkg._TOOL_DESCRIBERS["trace_probe"] = lambda args: "probe line"
    try:
        monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
        assert tool_result_display_mode() == 2
        assert tools_pkg._tool_trace_body("trace_probe", {"a": 1}) == "probe line"

        monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "0")
        classic = tools_pkg._tool_trace_body("trace_probe", {"a": 1})
        assert classic == 'name=trace_probe args={"a":1}'

        monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "1")
        assert tools_pkg._tool_trace_body("trace_probe", {"a": 1}) == classic

        monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
        assert tools_pkg._tool_trace_body("trace_probe", {"a": 1}) == "probe line"
        # Tools without a describer get a generic, compact action summary.
        generic = tools_pkg._tool_trace_body(
            "mystery",
            {
                "action": "read",
                "path": "src/a.py",
                "dry_run": True,
                "payload": "private content",
            },
        )
        assert "mystery" in generic
        assert 'action="read"' in generic
        assert 'path="src/a.py"' in generic
        assert "dry_run" not in generic
        assert "About to use mystery" in generic or "mystery を実行します" in generic
        assert "payload=<15 chars>" in generic
        assert len(generic) < 150
        assert "private content" not in generic
    finally:
        tools_pkg._TOOL_DESCRIBERS.pop("trace_probe", None)


def test_tree_display_nests_content_and_result_tiers(monkeypatch) -> None:
    from uagent import core, tools as tools_pkg

    lines: list[str] = []
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": lines.append(line),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS,
        "tree_probe",
        lambda _args: "Reading the file.",
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    tools_pkg._emit_tool_trace(
        "tree_probe", {"path": "src/a.py", "content": "private payload"}
    )
    assert lines[0].startswith("[TOOL] ")
    assert "Reading the file." in lines[0]
    # Content tier: one important argument per line; payloads stay sizes.
    assert lines[1] == '└ path="src/a.py"'
    assert lines[2] == "└ content=<15 chars>"
    assert "private payload" not in lines[1]
    assert "private payload" not in lines[2]

    tools_pkg.emit_tool_result_tree_line("tree_probe", "success", "42 lines")
    assert lines[3] == "  └ success: 42 lines"
    # The nesting slot is consumed; a repeated result stands alone.
    tools_pkg.emit_tool_result_tree_line("tree_probe", "success", "again")
    assert lines[4] == "└ tree_probe: success: again"
    # A different tool's result names the tool (parallel-batch shape).
    tools_pkg.emit_tool_result_tree_line("other_tool", "failed", "boom")
    assert lines[5] == "└ other_tool: failed: boom"


def test_tree_display_inserts_warning_lines_in_warning_kind(monkeypatch) -> None:
    from uagent import core
    from uagent import tools as tools_pkg

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    posted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": posted.append((kind, line)),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS,
        "warn_probe",
        lambda _args: "Resetting the state.",
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_WARNINGS,
        "warn_probe",
        lambda _args: "(dangerous-operation override enabled)",
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    tools_pkg._emit_tool_trace("warn_probe", {"path": "src/a.py"})
    assert "Resetting the state." in posted[0][1]
    # The warning gets its own line in the warning kind, above the
    # argument details.
    assert posted[1] == ("tool_warning", "└ (dangerous-operation override enabled)")
    assert posted[2] == ("tool", '└ path="src/a.py"')

    from uagent.cli_impl.console_view import _kind_style

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("UAGENT_NO_COLOR", raising=False)
    assert _kind_style("tool_warning") == "ansiyellow"


def test_result_line_shows_change_counts_and_elapsed(monkeypatch) -> None:
    import time as time_module

    from uagent import core
    from uagent import tools as tools_pkg

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    posted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": posted.append((kind, line)),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS, "apply_patch", lambda _args: "Applying the patch."
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    patch_text = "\n".join(
        [
            "--- a/src/a.py",
            "+++ b/src/a.py",
            "@@ -1 +1 @@",
            "-old",
            "+new",
        ]
    )
    tools_pkg._emit_tool_trace("apply_patch", {"patch_text": patch_text})
    # Pretend the call took 2.5 seconds.
    tools_pkg._trace._PENDING_TRACES[-1]["started"] = time_module.monotonic() - 2.5
    tools_pkg.emit_tool_result_tree_line("apply_patch", "success", "done")
    result_lines = [line for _kind, line in posted if "success" in line]
    assert result_lines == ["  └ success: done (+1 -1) (2.5s)"]

    # A call that finished quickly but whose result line renders late
    # (parallel batch, prefetch) shows its own duration, not the wait.
    tools_pkg._emit_tool_trace(
        "apply_patch", {"patch_text": patch_text}, call_id="slow-render"
    )
    for entry in tools_pkg._trace._PENDING_TRACES:
        if entry.get("call_id") == "slow-render":
            entry["started"] = time_module.monotonic() - 10.0
            entry["finished"] = entry["started"] + 2.5
    tools_pkg.emit_tool_result_tree_line(
        "apply_patch", "success", "done", call_id="slow-render"
    )
    rendered = [line for _kind, line in posted if "success" in line]
    assert rendered and "(2.5s)" in rendered[-1]
    assert "(10.0s)" not in rendered[-1]

    # A fast failed call shows neither counts nor elapsed.
    posted.clear()
    tools_pkg._emit_tool_trace("apply_patch", {"patch_text": patch_text})
    tools_pkg.emit_tool_result_tree_line("apply_patch", "failed", "boom")
    result_lines = [line for _kind, line in posted if "failed" in line]
    assert result_lines == ["  └ failed: boom"]


def test_full_args_mode_shows_values_in_full(monkeypatch) -> None:
    from uagent.tools._trace import _generic_action_details

    content = "line one\n" + ("x" * 200)
    args = {"path": "src/a.py", "content": content}
    bounded = _generic_action_details("create_file", args)
    assert any("<209 chars>" in line for line in bounded)

    monkeypatch.setenv("UAGENT_TOOL_ARGS", "full")
    full = _generic_action_details("create_file", args)
    content_line = next(line for line in full if line.startswith("content="))
    assert "x" * 200 in content_line
    assert "chars>" not in content_line

    # A payload longer than the masker's 300-char display truncation
    # still arrives whole in full mode.
    long_content = "y" * 1000
    long_full = _generic_action_details(
        "create_file", {"path": "src/b.py", "content": long_content}
    )
    long_line = next(line for line in long_full if line.startswith("content="))
    assert "y" * 1000 in long_line
    assert "truncated" not in long_line

    # URLs nested inside list arguments are sanitized in full mode too.
    url_full = _generic_action_details(
        "git_ops",
        {
            "command": "push",
            "args": ["https://example.com/callback?code=private-oauth-code#frag"],
        },
    )
    args_line = next(line for line in url_full if line.startswith("args="))
    assert "private-oauth-code" not in args_line
    assert "frag" not in args_line

    # Browser action payloads are recursively masked in full mode:
    # an evaluate expression carrying an inline key must not print it.
    browser_full = _generic_action_details(
        "browser_playwright",
        {
            "actions": [
                {
                    "type": "evaluate",
                    "expression": "const api_key='sk-live-1234567890';",
                }
            ]
        },
    )
    actions_line = next(line for line in browser_full if line.startswith("actions="))
    assert "sk-live-1234567890" not in actions_line


def test_run_tests_target_is_shown_in_default_content_tier(monkeypatch) -> None:
    from uagent.tools import _trace

    monkeypatch.delenv("UAGENT_TOOL_ARGS", raising=False)
    monkeypatch.setattr(
        _trace,
        "_tool_function_spec_for_action",
        lambda _name: {
            "parameters": {
                "properties": {
                    "target": {
                        "description": (
                            "Target (pytest path, unittest start directory, "
                            "npm script, etc.)."
                        )
                    }
                }
            }
        },
    )

    details = _trace._generic_action_details(
        "run_tests", {"framework": "pytest", "target": "tests/test_cli.py"}
    )

    assert 'target="tests/test_cli.py"' in details
    assert not any("chars>" in detail for detail in details)


def test_parallel_results_insert_under_their_own_calls(monkeypatch) -> None:
    import time as time_module

    from uagent import tools as tools_pkg
    from uagent.runtime import display_channel

    doc = display_channel.OutputDocument()
    monkeypatch.setattr(display_channel, "default_document", lambda: doc)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    posted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": posted.append((kind, line)),
    )

    # Two same-name calls in one batch: their blocks land in the
    # document, each bookmarked at its end.
    doc.append("tool", '[TOOL] Reading a file\n└ path="a.py"\n')
    epoch_a, end_a = doc.position()
    doc.append("tool", '[TOOL] Reading a file\n└ path="b.py"\n')
    epoch_b, end_b = doc.position()
    assert epoch_a == epoch_b
    tools_pkg._trace._PENDING_TRACES.clear()
    for call_id, epoch, end in (("a", epoch_a, end_a), ("b", epoch_b, end_b)):
        tools_pkg._trace._PENDING_TRACES.append(
            {
                "name": "read_file",
                "nestable": False,
                "started": time_module.monotonic(),
                "counts": "",
                "call_id": call_id,
                "doc_epoch": epoch,
                "doc_end": end,
            }
        )

    # Results arrive out of order (b first); each is inserted under
    # its own call instead of being appended at the tail.
    tools_pkg.emit_tool_result_tree_line("read_file", "success", "read b", call_id="b")
    tools_pkg.emit_tool_result_tree_line("read_file", "success", "read a", call_id="a")
    assert posted == []
    text = "".join(segment.text for segment in doc.snapshot()[0])
    assert text == (
        "[TOOL] Reading a file\n"
        '└ path="a.py"\n'
        "  └ success: read a\n"
        "[TOOL] Reading a file\n"
        '└ path="b.py"\n'
        "  └ success: read b\n"
    )

    # A bookmark gone stale (epoch moved on) falls back to the
    # standalone appended line.
    tools_pkg._trace._PENDING_TRACES.append(
        {
            "name": "read_file",
            "nestable": False,
            "started": time_module.monotonic(),
            "counts": "",
            "call_id": "c",
            "doc_epoch": 999,
            "doc_end": end_a,
        }
    )
    tools_pkg.emit_tool_result_tree_line("read_file", "success", "read c", call_id="c")
    assert posted == [("tool_success", "└ read_file: success: read c")]


def test_content_tier_shows_file_targets() -> None:
    from uagent.tools._trace import _generic_action_details

    assert _generic_action_details("delete_file", {"filenames": ["a.py", "b.py"]}) == [
        'filenames=["a.py","b.py"]'
    ]
    assert _generic_action_details("rename_path", {"src": "a.py", "dst": "b.py"}) == [
        'src="a.py"',
        'dst="b.py"',
    ]
    assert _generic_action_details(
        "disc_image_ops", {"action": "convert", "path": "in.iso", "output": "out.chd"}
    ) == ['action="convert"', 'path="in.iso"', 'output="out.chd"']


def test_tree_result_lines_carry_status_kinds(monkeypatch) -> None:
    from uagent import core, tools as tools_pkg

    posted: list[tuple[str, str]] = []
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": posted.append((kind, line)),
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    tools_pkg.emit_tool_result_tree_line("probe", "success", "done")
    tools_pkg.emit_tool_result_tree_line("probe", "failed", "boom")
    tools_pkg.emit_tool_result_tree_line("probe", "timeout", "slow")
    tools_pkg.emit_tool_result_tree_line("probe", "cancelled", "stopped")

    assert [kind for kind, _line in posted] == [
        "tool_success",
        "tool_failure",
        "tool_failure",
        "tool_failure",
    ]


def test_kind_style_colours_tool_results(monkeypatch) -> None:
    from uagent.cli_impl.console_view import _kind_style

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("UAGENT_NO_COLOR", raising=False)
    assert _kind_style("tool_success") == "ansigreen"
    assert _kind_style("tool_failure") == "ansired"
    assert _kind_style("tool") == ""
    monkeypatch.setenv("NO_COLOR", "1")
    assert _kind_style("tool_success") == ""
    assert _kind_style("tool_failure") == ""


def test_content_tier_shows_read_range_for_partial_reads() -> None:
    from uagent.tools._trace import _generic_action_details

    partial = _generic_action_details(
        "read_file", {"path": "src/a.py", "start_line": 100, "maxl": 50}
    )
    assert partial == ['path="src/a.py"', "start_line=100", "maxl=50"]

    full = _generic_action_details("read_file", {"path": "src/a.py"})
    assert full == ['path="src/a.py"']


def test_tree_display_has_no_content_tier_without_describer(monkeypatch) -> None:
    from uagent import core, tools as tools_pkg

    lines: list[str] = []
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": lines.append(line),
    )

    tools_pkg._emit_tool_trace("mystery", {"path": "src/a.py"})
    # The generic sentence already carries the arguments inline.
    assert len(lines) == 1
    assert 'path="src/a.py"' in lines[0]


def test_web_tool_trace_uses_the_cli_description_without_raw_results(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from uagent import core, tools as tools_pkg
    from uagent.web_impl import rooms
    from uagent.web_impl.io import web_tool_trace

    monkeypatch.setattr(tools_pkg.get_callbacks(), "tool_trace", web_tool_trace)

    displayed = []
    room = SimpleNamespace(add_message=displayed.append)
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", True, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(rooms, "get_context_web_room", lambda: room)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS,
        "web_trace_probe",
        lambda _args: "Reading file api_key=abcd1234efgh",
    )

    tools_pkg._emit_tool_trace("web_trace_probe", {"content": "private payload"})

    assert len(displayed) == 1
    assert displayed[0]["role"] == "tool"
    assert displayed[0]["name"] == "web_trace_probe"
    assert "Reading file" in displayed[0]["content"]
    assert "abcd1234efgh" not in displayed[0]["content"]
    assert len(displayed[0]["content"]) <= 400
    assert "[TOOL]" not in capsys.readouterr().out


def test_browser_pre_execution_summary_explains_actions_without_echoing_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import browser_playwright_tool as browser_tool

    def use_english_defaults(_key, *, default, **kwargs):
        return default % kwargs if kwargs and isinstance(default, str) else default

    monkeypatch.setattr(browser_tool, "_", use_english_defaults)
    summary = browser_tool._describe_browser_action(
        {
            "actions": [
                {
                    "type": "goto",
                    "url": "https://user:password@example.invalid/landing?token=secret#fragment",
                },
                {"type": "fill", "selector": "#password", "value": "secret"},
                {"type": "click", "selector": "button"},
                {"type": "content"},
            ]
        }
    )
    assert "Perform browser actions" in summary
    assert "Open a page: https://example.invalid/landing?…" in summary
    assert "password" not in summary
    assert "secret" not in summary
    assert "Fill a field" in summary
    assert "Click an element" in summary
    assert "4 actions" in summary
    assert "secret" not in summary
    assert browser_tool._describe_browser_action({"session_action": "close"}) == (
        "Close the browser session."
    )
    assert "existing browser session" in browser_tool._describe_browser_action(
        {"session_action": "act", "actions": [{"type": "screenshot"}]}
    )


def test_web_tool_trace_does_not_fallback_to_other_rooms(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from uagent import core, tools as tools_pkg
    from uagent.web_impl import rooms
    from uagent.web_impl.io import web_tool_trace

    monkeypatch.setattr(tools_pkg.get_callbacks(), "tool_trace", web_tool_trace)
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", True, raising=False)
    monkeypatch.setattr(rooms, "get_context_web_room", lambda: None)
    monkeypatch.setattr(rooms._thread_ctx, "room", None, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)

    tools_pkg._emit_tool_trace("web_trace_probe", {"path": "src/example.py"})

    assert "[TOOL]" not in capsys.readouterr().out


def test_read_file_describer_is_localized(monkeypatch) -> None:
    from uagent.tools import i18n_helper, read_file_tool

    monkeypatch.setattr(i18n_helper, "get_locale", lambda: "ja")
    text = read_file_tool.describe({"filename": "src/a.py"})
    assert "src/a.py" not in text
    assert "読み取ります" in text
    assert read_file_tool.describe({}).count("?") == 0


def test_apply_patch_describer_omits_target_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import apply_patch_tool

    monkeypatch.setattr(
        apply_patch_tool,
        "_",
        lambda _key, *, default, **kwargs: (
            default % kwargs if kwargs and isinstance(default, str) else default
        ),
    )

    patch_text = "\n".join(
        [
            "--- a/src/alpha.py",
            "+++ b/src/alpha.py",
            "@@ -1 +1 @@",
            "-old",
            "+new",
            "--- a/src/beta.py",
            "+++ b/src/beta.py",
            "@@ -1 +1 @@",
            "-before",
            "+after",
        ]
    )

    preview = apply_patch_tool.describe({"patch_text": patch_text, "dry_run": True})
    apply = apply_patch_tool.describe({"patch_text": patch_text, "dry_run": False})

    # The action line itself carries no paths; the parsed targets ride
    # on a derived detail line for the content tier.
    assert "src/alpha.py" not in preview.split("\n")[0]
    assert "src/beta.py" not in preview.split("\n")[0]
    assert 'paths=["src/alpha.py","src/beta.py"]' in preview
    assert 'paths=["src/alpha.py","src/beta.py"]' in apply
    assert "Preview" in preview or "プレビュー" in preview
    assert "Applying" in apply or "適用" in apply

    unknown_target = apply_patch_tool.describe(
        {"patch_text": "not a valid diff", "dry_run": False}
    )
    assert (
        "パッチを解析できません。このパッチは適用されません。" in unknown_target
        or "could not be parsed and will not be applied" in unknown_target
    )

    reverse_preview = apply_patch_tool.describe(
        {"patch_text": patch_text, "dry_run": True, "revert": True}
    )
    reverse_apply = apply_patch_tool.describe(
        {"patch_text": patch_text, "dry_run": False, "revert": True}
    )
    assert "Preview" in reverse_preview
    assert "Reversing" in reverse_preview
    assert "Reversing" in reverse_apply

    deleted_patch = "\n".join(
        [
            "--- a/old.txt",
            "+++ /dev/null",
            "@@ -1 +0,0 @@",
            "-old",
        ]
    )
    restore_summary = apply_patch_tool.describe(
        {"patch_text": deleted_patch, "dry_run": True, "revert": True}
    )
    assert "old.txt" not in restore_summary.split("\n")[0]
    assert 'paths=["old.txt"]' in restore_summary
    assert "(deleted)" not in restore_summary

    created_patch = "\n".join(
        [
            "--- /dev/null",
            "+++ b/new.txt",
            "@@ -0,0 +1 @@",
            "+new",
        ]
    )
    remove_summary = apply_patch_tool.describe(
        {"patch_text": created_patch, "dry_run": True, "revert": True}
    )
    assert "new.txt" not in remove_summary.split("\n")[0]
    assert 'paths=["new.txt"]' in remove_summary
    assert "(deleted)" not in remove_summary

    # The bare "dev/null" spelling (no leading slash) is also a
    # deletion marker at execution time; the preview must fall back
    # to the deleted file's path for it too.
    bare_null_patch = "\n".join(
        [
            "--- a/gone.txt",
            "+++ dev/null",
            "@@ -1 +0,0 @@",
            "-old",
        ]
    )
    bare_summary = apply_patch_tool.describe(
        {"patch_text": bare_null_patch, "dry_run": False}
    )
    assert 'paths=["gone.txt"]' in bare_summary


def test_apply_patch_describer_names_deleted_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import apply_patch_tool

    monkeypatch.setattr(
        apply_patch_tool,
        "_",
        lambda _key, *, default, **kwargs: (
            default % kwargs if kwargs and isinstance(default, str) else default
        ),
    )

    patch_text = "\n".join(
        [
            "--- a/old_config.yaml",
            "+++ /dev/null",
            "@@ -1,2 +0,0 @@",
            "-key: value",
            "-foo: bar",
            "--- a/src/app.py",
            "+++ b/src/app.py",
            "@@ -1 +1 @@",
            "-x = 1",
            "+x = 2",
        ]
    )

    text = apply_patch_tool.describe({"patch_text": patch_text, "dry_run": False})
    assert "old_config.yaml" not in text.split("\n")[0]
    assert "src/app.py" not in text.split("\n")[0]
    assert 'paths=["old_config.yaml","src/app.py"]' in text


def test_content_tier_shows_edt_for_echonet_writes() -> None:
    from uagent.tools import _trace as trace_mod

    details = trace_mod._generic_action_details(
        "echonet_property_set",
        {"ip": "192.0.2.10", "eoj": "0x0130", "epc": "0x80", "value": 49, "edt": "30"},
    )

    # edt overrides value at execution time; both must be visible.
    assert 'edt="30"' in details


def test_packet_describers_announce_effective_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import packet_probe_tool, packet_send_tool

    for module in (packet_send_tool, packet_probe_tool):
        monkeypatch.setattr(
            module,
            "_",
            lambda _key, *, default, **kwargs: (
                default % kwargs if kwargs and isinstance(default, str) else default
            ),
        )

    # packet_send defaults to a preview when dry_run is omitted; the
    # preview notice now comes from the warning provider.
    preview_args = {
        "action": "udp_send",
        "target": "192.0.2.1",
        "port": 9,
        "payload_text": "x",
    }
    preview = packet_send_tool.describe(preview_args)
    assert preview == "Send UDP data."
    assert "Preview only" in packet_send_tool.describe_warning(preview_args)
    sent_args = {**preview_args, "dry_run": False}
    assert packet_send_tool.describe(sent_args) == "Send UDP data."
    assert packet_send_tool.describe_warning(sent_args) == ""

    probe_args = {"action": "tcp_connect", "target": "192.0.2.1", "port": 9}
    assert "Dry run" in packet_probe_tool.describe_warning(
        {**probe_args, "dry_run": True}
    )
    assert packet_probe_tool.describe_warning(probe_args) == ""


def test_web_tool_trace_receives_the_content_tier(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent import core
    from uagent import tools as tools_pkg

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", True, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    received: list = []
    monkeypatch.setattr(
        tools_pkg._trace,
        "get_callbacks",
        lambda: SimpleNamespace(tool_trace=lambda *x: received.append(x)),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS, "web_probe", lambda _args: "Reading a file."
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    tools_pkg._emit_tool_trace("web_probe", {"path": "src/a.py"})
    assert len(received) == 1
    assert received[0][0] == "web_probe"
    assert "Reading a file." in received[0][1]
    assert 'path="src/a.py"' in received[0][1]

    # Full-args mode reaches the Web sink whole as well: the composed
    # tier text is masked but not length-bounded per line.
    monkeypatch.setenv("UAGENT_TOOL_ARGS", "full")
    received.clear()
    tools_pkg._emit_tool_trace("web_probe", {"path": "src/a.py", "content": "z" * 1000})
    assert len(received) == 1
    assert "z" * 1000 in received[0][1]


def test_web_python_exec_trace_shows_source_by_default(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent import core
    from uagent import tools as tools_pkg

    monkeypatch.delenv("UAGENT_TOOL_ARGS", raising=False)
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", True, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    received: list = []
    monkeypatch.setattr(
        tools_pkg._trace,
        "get_callbacks",
        lambda: SimpleNamespace(tool_trace=lambda *x: received.append(x)),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS, "python_exec", lambda _args: "Running Python."
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    source = "print('visible source')\nprint('second line')"
    tools_pkg._emit_tool_trace("python_exec", {"code": source})

    assert len(received) == 1
    assert "Running Python." in received[0][1]
    assert source in received[0][1]
    assert "<" not in received[0][1]


def test_result_with_unknown_call_id_keeps_other_traces(monkeypatch) -> None:
    from uagent import core
    from uagent import tools as tools_pkg

    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    posted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": posted.append((kind, line)),
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    tools_pkg._emit_tool_trace("read_file", {"path": "src/good.py"}, call_id="good")
    # A malformed sibling call renders its argument error first; its
    # id has no trace, and it must not consume the valid call's entry.
    tools_pkg.emit_tool_result_tree_line(
        "read_file", "failed", "bad args", call_id="malformed"
    )
    assert len(tools_pkg._trace._PENDING_TRACES) == 1
    standalone = [line for _kind, line in posted if "failed" in line]
    assert standalone and standalone[-1].startswith("└ read_file: failed")

    tools_pkg.emit_tool_result_tree_line(
        "read_file", "success", "read ok", call_id="good"
    )
    nested = [line for _kind, line in posted if "success" in line]
    assert nested == ["  └ success: read ok"]


def test_rename_path_describer_omits_src_and_dst() -> None:
    from uagent.tools import rename_path_tool

    text = rename_path_tool.describe({"src": "old/a.txt", "dst": "new/b.txt"})
    assert "old/a.txt" not in text
    assert "new/b.txt" not in text
    assert rename_path_tool.describe({}).count("?") == 0


def test_change_workdir_describer_omits_new_dir() -> None:
    from uagent.tools import change_workdir_tool

    text = change_workdir_tool.describe({"new_dir": "src/project"})
    assert "src/project" not in text
    assert change_workdir_tool.describe({}).count("?") == 0


def test_python_exec_describer_does_not_echo_source_code(monkeypatch) -> None:
    from uagent.tools import python_exec_tool

    monkeypatch.setattr(python_exec_tool, "_", lambda _key, default="": default)
    source = """password = 'SENSITIVE_SENTINEL_9381'
print('not shown')"""
    text = python_exec_tool.describe({"code": source})
    assert source not in text
    assert "SENSITIVE_SENTINEL_9381" not in text
    assert "password" not in text
    assert "print" not in text
    assert "temporary script" in text


def test_python_exec_describer_translations_do_not_include_code_preview() -> None:
    spec_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "uagent"
        / "tools"
        / "python_exec_tool.json"
    )
    translations = json.loads(spec_path.read_text(encoding="utf-8"))

    assert translations
    for locale, messages in translations.items():
        description = messages.get("describe.python", "")
        assert description, f"missing describe.python translation for {locale}"
        tool_description = messages.get("tool.description", "")
        assert tool_description, f"missing tool.description translation for {locale}"
        assert len(tool_description) >= 150, f"tool.description too brief for {locale}"
        assert "describe.python_multi" not in messages, locale
        assert "%(code)s" not in description, locale
        assert "冒頭プレビュー" not in description, locale


def test_analyze_image_describer_does_not_echo_path_or_prompt() -> None:
    from uagent.tools import analyze_image_tool

    text = analyze_image_tool.describe(
        {"img": "shots/chart.png", "prompt": "read the private title"}
    )
    assert "shots/chart.png" not in text
    assert "read the private title" not in text


def test_echonet_property_set_describer_is_action_only() -> None:
    from uagent.tools import echonet_property_set_tool

    text = echonet_property_set_tool.describe(
        {"ip": "192.168.1.50", "obj": "013001", "epc": "80", "value": 1}
    )
    assert "192.168.1.50" not in text
    assert "013001" not in text


def test_bacnet_write_describer_is_action_only() -> None:
    from uagent.tools import bacnet_write_tool

    text = bacnet_write_tool.describe(
        {
            "ip": "192.168.1.60",
            "object_type": "analogValue",
            "object_instance": 3,
            "property_name": "presentValue",
            "value": 42.5,
        }
    )
    assert "192.168.1.60" not in text
    assert "presentValue" not in text
    assert "42.5" not in text


def test_git_ops_describer_shows_operation(monkeypatch) -> None:
    from uagent.tools import git_ops_tool

    def use_english_defaults(_key, *, default, **kwargs):
        return default % kwargs if kwargs and isinstance(default, str) else default

    monkeypatch.setattr(git_ops_tool, "_", use_english_defaults)
    describe = git_ops_tool.describe

    text = describe({"command": "add", "args": ["src/app.py"]})
    assert "Stage changes" in text
    assert "src/app.py" not in text

    dangerous = describe({"command": "reset", "args": ["--hard"], "allow_danger": True})
    assert "Reset" in dangerous
    assert "dangerous" not in dangerous
    assert "--hard" not in dangerous

    from uagent.tools.git_ops_tool import describe_warning

    assert "dangerous" in describe_warning(
        {"command": "reset", "args": ["--hard"], "allow_danger": True}
    )
    assert describe_warning({"command": "add", "args": ["x"]}) == ""

    commit_message = "feature: improve local search"
    commit = describe({"command": "commit", "args": ["-m", commit_message]})
    assert "commit" in commit
    assert commit_message not in commit


def test_run_tests_describer_omits_framework_details() -> None:
    from uagent.tools._trace import _generic_action_details
    from uagent.tools.run_tests_tool import describe

    args = {
        "framework": "pytest",
        "target": "tests/test_api.py",
        "cwd": "project",
        "timeout_sec": 45,
        "xargs": ["-k", "login"],
    }
    text = describe(args)
    assert "pytest" not in text
    details = _generic_action_details("run_tests", args)
    assert 'framework="pytest"' in details
    assert 'target="tests/test_api.py"' in details


def test_composite_and_side_effect_tool_describers_explain_targets_and_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import (
        batch_state_tool,
        disc_image_ops_tool,
        echonet_control_tool,
        packet_probe_tool,
        packet_send_tool,
        switchbot_batch_tool,
        ucp_ap2_tool,
        ucp_cart_tool,
        ucp_checkout_tool,
    )

    def use_english_defaults(_key, *, default, **kwargs):
        return default % kwargs if kwargs and isinstance(default, str) else default

    modules = (
        batch_state_tool,
        disc_image_ops_tool,
        echonet_control_tool,
        packet_probe_tool,
        packet_send_tool,
        switchbot_batch_tool,
        ucp_ap2_tool,
        ucp_cart_tool,
        ucp_checkout_tool,
    )
    for module in modules:
        monkeypatch.setattr(module, "_", use_english_defaults)

    switchbot = switchbot_batch_tool.describe(
        {"commands": [{"devname": "Desk lamp", "action": "off"}]}
    )
    assert "1" not in switchbot
    assert "SwitchBot" in switchbot

    packet_preview = packet_send_tool.describe(
        {
            "action": "udp_send",
            "target": "192.0.2.10",
            "port": 9000,
            "payload": "secret payload",
            "count": 2,
        }
    )
    assert "Send UDP data" in packet_preview
    assert "192.0.2.10:9000" not in packet_preview
    assert "secret payload" not in packet_preview

    probe = packet_probe_tool.describe(
        {"action": "tcp_connect", "target": "example.invalid", "port": 443}
    )
    assert "example.invalid" not in probe
    assert "443" not in probe

    echonet = echonet_control_tool.describe(
        {"ip": "192.0.2.20", "eoj": "013001", "action": "off"}
    )
    assert "192.0.2.20" not in echonet
    assert "013001" not in echonet

    disc = disc_image_ops_tool.describe(
        {"action": "convert", "path": "images/game.iso", "output": "out/game.chd"}
    )
    assert "images/game.iso" not in disc
    assert "out/game.chd" not in disc

    batch = batch_state_tool.describe(
        {
            "action": "init",
            "batch_id": "release-1",
            "targets": [{"dir": "src", "files": ["a.py", "b.py"]}],
        }
    )
    assert "release-1" not in batch
    assert "a.py" not in batch

    cart = ucp_cart_tool.describe(
        {
            "mode": "create",
            "business_url": "https://user:password@shop.example/store?token=private#fragment",
            "line_items": [{"item_id": "SKU-17", "quantity": 2}],
            "currency": "JPY",
        }
    )
    assert "https://shop.example/store?…" not in cart
    assert "password" not in cart
    assert "private" not in cart
    assert "SKU-17" not in cart

    checkout = ucp_checkout_tool.describe(
        {
            "mode": "complete",
            "business_url": "https://shop.example",
            "checkout_id": "checkout-9",
            "currency": "JPY",
        }
    )
    assert "checkout-9" not in checkout
    assert "trigger payment" not in checkout
    assert "trigger payment" in ucp_checkout_tool.describe_warning({"mode": "complete"})
    assert ucp_checkout_tool.describe_warning({"mode": "create"}) == ""

    ap2 = ucp_ap2_tool.describe(
        {
            "mode": "mandate_create",
            "merchant_name": "Example Shop",
            "max_amount": 50000,
            "currency": "JPY",
            "ap2_token": "never-show-this-token",
        }
    )
    assert "Example Shop" not in ap2
    assert "50000" not in ap2
    assert "never-show-this-token" not in ap2


def test_external_communication_and_api_describers_are_action_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import (
        a2a_send_tool,
        aws_api_tool,
        azure_api_tool,
        bluesky_tool,
        discord_channel_tool,
        gmail_send_tool,
        gcp_api_tool,
        http_request_tool,
        matter_control_tool,
        mqtt_publish_tool,
        pybitchat_send_tool,
        teams_webhook_tool,
    )
    from uagent.tools._trace import _generic_action_details

    def use_english_defaults(_key, *, default, **kwargs):
        return default % kwargs if kwargs and isinstance(default, str) else default

    modules = (
        a2a_send_tool,
        aws_api_tool,
        azure_api_tool,
        bluesky_tool,
        discord_channel_tool,
        gmail_send_tool,
        gcp_api_tool,
        http_request_tool,
        matter_control_tool,
        mqtt_publish_tool,
        pybitchat_send_tool,
        teams_webhook_tool,
    )
    for module in modules:
        monkeypatch.setattr(module, "_", use_english_defaults)

    # The action line names the action only: no targets, no payloads.
    # Targets belong to the content tier (checked below).
    post = bluesky_tool.describe(
        {"action": "post", "actor": "user.example", "text": "Public announcement"}
    )
    assert "user.example" not in post
    assert "Public announcement" not in post

    email_args = {
        "to": "person@example.test",
        "subject": "Schedule",
        "body": "Meet at noon",
    }
    email = gmail_send_tool.describe(email_args)
    assert "person@example.test" not in email
    assert "Schedule" not in email
    assert "Meet at noon" not in email
    assert 'to="person@example.test"' in _generic_action_details(
        "gmail_send", email_args
    )

    discord = discord_channel_tool.describe(
        {"action": "send", "channel_id": "12345", "message": "Deploy now"}
    )
    assert "12345" not in discord
    assert "Deploy now" not in discord

    teams = teams_webhook_tool.describe(
        {"webhook_env": "TEAMS_WEBHOOK", "title": "Build", "message": "Passed"}
    )
    assert "TEAMS_WEBHOOK" not in teams
    assert "Build" not in teams
    assert "Passed" not in teams

    mqtt_args = {
        "host": "broker.example",
        "topic": "devices/light/set",
        "payload": "ON",
        "retain": True,
    }
    mqtt = mqtt_publish_tool.describe(mqtt_args)
    assert "broker.example" not in mqtt
    assert "devices/light/set" not in mqtt
    assert "ON" not in mqtt
    mqtt_details = _generic_action_details("mqtt_publish", mqtt_args)
    assert 'host="broker.example"' in mqtt_details
    assert 'topic="devices/light/set"' in mqtt_details

    aws_args = {
        "action": "call",
        "service": "s3",
        "operation": "PutObject",
        "region": "us-east-1",
        "parameters": {"Bucket": "archive"},
        "confirm_write": True,
    }
    aws = aws_api_tool.describe(aws_args)
    assert "s3" not in aws
    assert "PutObject" not in aws
    assert "us-east-1" not in aws
    aws_details = _generic_action_details("aws_api", aws_args)
    assert 'service="s3"' in aws_details
    assert 'operation="PutObject"' in aws_details
    assert 'region="us-east-1"' in aws_details

    azure = azure_api_tool.describe(
        {
            "provider": "Microsoft.Storage",
            "method": "PUT",
            "resource": "/subscriptions/1/storage",
            "parameters": {"api-version": "2023"},
            "body": {"sku": "Standard"},
            "confirm_write": True,
        }
    )
    assert "Microsoft.Storage" not in azure
    assert "storage" not in azure

    gcp = gcp_api_tool.describe(
        {
            "action": "call",
            "api": "compute",
            "version": "v1",
            "method": "instances.insert",
            "resource": "projects/demo",
            "parameters": {"zone": "us-central1-a"},
        }
    )
    assert "compute.v1" not in gcp
    assert "instances.insert" not in gcp
    assert "projects/demo" not in gcp

    a2a = a2a_send_tool.describe(
        {"profile": "review-agent", "message": "Please review this change"}
    )
    assert "review-agent" not in a2a
    assert "Please review this change" not in a2a

    mesh = pybitchat_send_tool.describe(
        {"type": "text", "payload": "Hello mesh", "recipient": "peer-1", "via": "ble"}
    )
    assert "peer-1" not in mesh
    assert "Hello mesh" not in mesh

    request = http_request_tool.describe(
        {
            "method": "POST",
            "url": "https://api.example.test/items?token=<redacted>",
            "query": {"page": 2},
            "body": {"name": "item"},
        }
    )
    assert "api.example.test/items" not in request
    assert "do-not-show" not in request

    matter = matter_control_tool.describe(
        {"dev": "device-7", "action": "set_value", "value": 42, "ctrl": "ctrl-1"}
    )
    assert "device-7" not in matter
    assert "set_value" not in matter
    assert "42" not in matter


def test_generic_tool_action_uses_localized_schema_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent import tools as tools_pkg
    from uagent.tools import i18n_helper

    spec = {
        "function": {
            "name": "generic_schema_probe",
            "description": "ファイルを読み取る",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "対象ファイル"},
                    "message": {"type": "string", "description": "自由形式テキスト"},
                },
            },
        }
    }
    tools_pkg.TOOL_SPECS.append(spec)
    monkeypatch.setattr(i18n_helper, "get_locale", lambda: "ja")
    try:
        preview = tools_pkg._generic_tool_action(
            "generic_schema_probe",
            {"path": "src/target.txt", "message": "private message"},
        )
    finally:
        tools_pkg.TOOL_SPECS.remove(spec)

    assert "generic_schema_probe を実行します" in preview
    assert 'path="src/target.txt"' in preview
    assert "message=<15 chars>" in preview
    assert "ファイルを読み取る" not in preview
    assert "対象ファイル" not in preview
    assert "自由形式テキスト" not in preview
    assert "private message" not in preview
    assert len(preview) < 120


def test_human_ask_trace_remains_suppressed_in_all_display_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent import tools as tools_pkg

    previous = tools_pkg._TOOL_TRACE_FLAGS.get("human_ask")
    tools_pkg._TOOL_TRACE_FLAGS["human_ask"] = False
    try:
        for mode in ("0", "1", "2"):
            monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", mode)
            assert tools_pkg._should_emit_tool_trace("human_ask") is False
    finally:
        if previous is None:
            tools_pkg._TOOL_TRACE_FLAGS.pop("human_ask", None)
        else:
            tools_pkg._TOOL_TRACE_FLAGS["human_ask"] = previous


def test_sensitive_payloads_are_not_echoed_in_action_summaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import (
        add_long_memory_tool,
        analyze_image_tool,
        python_exec_tool,
        update_long_memory_tool,
    )

    def use_english_defaults(_key, *, default, **kwargs):
        return default % kwargs if kwargs and isinstance(default, str) else default

    for module in (
        add_long_memory_tool,
        analyze_image_tool,
        python_exec_tool,
        update_long_memory_tool,
    ):
        monkeypatch.setattr(module, "_", use_english_defaults)

    secret = "SENSITIVE_SENTINEL_9381"
    summaries = [
        python_exec_tool.describe({"code": f"password = '{secret}'"}),
        analyze_image_tool.describe({"img": secret, "prompt": secret}),
        add_long_memory_tool.describe({"note": secret}),
        update_long_memory_tool.describe({"note": secret}),
    ]
    assert all(secret not in summary for summary in summaries)


def test_safe_display_url_hides_credentials_query_values_and_fragments() -> None:
    from uagent.tools.i18n_helper import safe_display_url

    safe = safe_display_url(
        "https://user:password@example.test/private?access_token=secret#fragment"
    )
    assert safe == "https://example.test/private?…"
    assert "password" not in safe
    assert "secret" not in safe
    assert safe_display_url("/items?page=private#details") == "/items?…"
    malformed = safe_display_url("https://user:password@[invalid/path?token=secret")
    assert "password" not in malformed
    assert "secret" not in malformed
    path_token = safe_display_url(
        "https://example.test/api/token/secret-value-123?mode=private"
    )
    assert path_token == "https://example.test/api/token/[redacted]?…"
    assert "secret-value-123" not in path_token
    opaque_id = safe_display_url(
        "https://example.test/items/1234567890abcdef1234567890abcdef"
    )
    assert opaque_id == "https://example.test/items/[redacted]"


def test_tree_display_never_nests_parallel_same_tool_results(monkeypatch) -> None:
    from uagent import core, tools as tools_pkg

    lines: list[str] = []
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": lines.append(line),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS,
        "tree_probe",
        lambda _args: "Reading the file.",
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    # A parallel batch: both traces are emitted before any result, and
    # their order need not match the call order.
    tools_pkg._emit_tool_trace("tree_probe", {"path": "src/a.py"})
    tools_pkg._emit_tool_trace("tree_probe", {"path": "src/b.py"})
    lines.clear()

    # Neither result may nest: nesting would attribute it to whichever
    # trace happened to be printed last.
    tools_pkg.emit_tool_result_tree_line("tree_probe", "success", "a done")
    tools_pkg.emit_tool_result_tree_line("tree_probe", "failed", "b boom")
    assert lines == [
        "└ tree_probe: success: a done",
        "└ tree_probe: failed: b boom",
    ]

    # A later sequential call nests again.
    tools_pkg._emit_tool_trace("tree_probe", {"path": "src/c.py"})
    lines.clear()
    tools_pkg.emit_tool_result_tree_line("tree_probe", "success", "c done")
    assert lines == ["  └ success: c done"]
    tools_pkg._trace._PENDING_TRACES.clear()


def test_bound_display_text_masks_multiline_authorization_header() -> None:
    from uagent.runtime.tool_result_display import bound_display_text

    summary = "request failed\nAuthorization: Bearer abcdef0123456789\nretrying"
    text = bound_display_text(f"failed: {summary}")
    assert "abcdef0123456789" not in text
    assert "Authorization:" in text

    cookie = bound_display_text("ok\nCookie: session=supersecretvalue\nbody")
    assert "supersecretvalue" not in cookie


def test_generic_action_details_sanitize_url_query_values() -> None:
    from uagent.tools._trace import _generic_action_details

    details = _generic_action_details(
        "http_request",
        {
            "url": "https://example.test/cb?code=my-private-oauth-code&email=person@example.test"
        },
    )
    joined = "; ".join(details)
    assert "my-private-oauth-code" not in joined
    assert "person@example.test" not in joined
    assert "example.test" in joined

    listed = _generic_action_details(
        "webhook",
        {"urls": ["https://hooks.test/x?token=abc123secret"]},
    )
    assert "abc123secret" not in "; ".join(listed)


def test_tree_result_line_masks_schemeless_authorization_header(monkeypatch) -> None:
    from uagent import core, tools as tools_pkg

    lines: list[str] = []
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(tools_pkg._trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(
        tools_pkg._trace,
        "_emit_trace_line",
        lambda line, kind="tool": lines.append(line),
    )
    tools_pkg._trace._PENDING_TRACES.clear()

    secret = "abcdef0123456789abcdef0123456789"
    tools_pkg.emit_tool_result_tree_line("probe", "success", f"Authorization: {secret}")
    assert lines and secret not in lines[0]
    assert lines[0].startswith("└ probe: success: ")
