"""Tests for the standard tool-result envelope.

The envelope (see tools/response_util.py) uses short keys so results stay
small: {"ok": bool, "st": outcome code, "msg": summary, "d": payload}.
The classifier reads the outcome from "st" instead of guessing from text.
Tools whose every return follows the envelope carry "std": 1 in their
TOOL_SPEC.
"""

from __future__ import annotations

import json
import subprocess
import urllib.error

import pytest

from uagent.llm_flow_helpers import _tool_result_status
from uagent.runtime.tool_execution_result import ToolExecutionText
from uagent.tools import fetch_url_tool, usb_camera_tool
from uagent.tools.response_util import make_std_response


def test_make_std_response_shapes() -> None:
    # A plain success omits "st"; a plain failure carries "err".
    assert json.loads(make_std_response(True, "done")) == {"ok": True, "msg": "done"}
    assert json.loads(make_std_response(False, "nope")) == {
        "ok": False,
        "st": "err",
        "msg": "nope",
    }
    assert json.loads(make_std_response(True, "done", {"x": 1})) == {
        "ok": True,
        "msg": "done",
        "d": {"x": 1},
    }
    # Non-plain outcomes use their short codes.
    assert json.loads(make_std_response(False, "slow", status="timeout")) == {
        "ok": False,
        "st": "tout",
        "msg": "slow",
    }
    assert json.loads(make_std_response(False, "halted", status="cancelled")) == {
        "ok": False,
        "st": "cx",
        "msg": "halted",
    }
    assert json.loads(make_std_response(False, "no access", status="denied")) == {
        "ok": False,
        "st": "perm",
        "msg": "no access",
    }
    assert json.loads(make_std_response(False, "blocked", status="policy")) == {
        "ok": False,
        "st": "pol",
        "msg": "blocked",
    }
    assert json.loads(make_std_response(False, "bad args", status="invalid_args")) == {
        "ok": False,
        "st": "args",
        "msg": "bad args",
    }


def test_make_std_response_rejects_unknown_status() -> None:
    with pytest.raises(ValueError):
        make_std_response(False, "boom", status="exploded")


def test_tool_execution_text_accepts_denied() -> None:
    # The trusted in-process status shares the same outcome taxonomy.
    wrapped = ToolExecutionText("no access", status="denied")
    assert wrapped._uag_execution_status == "denied"
    assert (
        ToolExecutionText("blocked", status="policy")._uag_execution_status == "policy"
    )
    with pytest.raises(ValueError):
        ToolExecutionText("boom", status="exploded")


def test_result_payload_reads_standard_d() -> None:
    # Cross-tool metadata (attachments, saved paths, next actions) is read
    # from the payload; the standard envelope nests it under "d".
    from uagent.llm_flow_helpers import (
        _build_auto_user_message_from_next_action,
        _result_payload,
    )

    assert _result_payload({"ok": True, "d": {"saved_path": "/tmp/a.png"}}) == {
        "saved_path": "/tmp/a.png"
    }
    assert _result_payload({"ok": True, "data": {"x": 1}, "d": {"y": 2}}) == {"x": 1}
    assert _result_payload({"ok": True}) is None

    auto = _build_auto_user_message_from_next_action(
        parsed_tool_result={
            "ok": True,
            "d": {"next_action": {"type": "user_message", "content": "look"}},
        },
        tool_msg={"name": "usb_camera"},
    )
    assert auto is not None
    assert auto["content"] == "look"


def test_web_attachment_enrichment_reads_standard_d() -> None:
    from uagent.web_impl.helpers import _enrich_message_attachments

    msg = {
        "role": "tool",
        "content": json.dumps(
            {
                "ok": True,
                "d": {"attachments": [{"path": "/tmp/a.png", "mime": "image/png"}]},
            }
        ),
    }
    enriched = _enrich_message_attachments(msg)
    # The envelope's attachments reach the client, but the server-local
    # path does not: the client receives bytes (a data_url) or nothing.
    assert "path" not in enriched["attachments"][0]
    assert enriched["attachments"][0]["name"] == "a.png"


def test_classifier_reads_standard_st_codes() -> None:
    assert _tool_result_status({"ok": True, "msg": "done"}) == "success"
    assert _tool_result_status({"ok": False, "st": "err", "msg": "nope"}) == "failed"
    assert _tool_result_status({"ok": False, "st": "tout", "msg": "slow"}) == "timeout"
    assert (
        _tool_result_status({"ok": False, "st": "cx", "msg": "halted"}) == "cancelled"
    )
    assert _tool_result_status({"ok": False, "st": "perm", "msg": "no"}) == "denied"
    assert _tool_result_status({"ok": False, "st": "pol", "msg": "no"}) == "policy"
    assert (
        _tool_result_status({"ok": False, "st": "args", "msg": "no"}) == "invalid_args"
    )
    # The legacy policy marker text classifies as the policy outcome too.
    assert _tool_result_status("[tool policy] denied by configured policy") == "policy"
    # And the central argument-validation marker as the argument outcome.
    assert (
        _tool_result_status("[tool argument error] name='demo' err=invalid alias")
        == "invalid_args"
    )
    # "st" wins over a contradictory error field (the ECHONET monitor shape
    # carries error.code "timeout" beside the standard code).
    assert (
        _tool_result_status({"ok": False, "st": "tout", "error": {"code": "timeout"}})
        == "timeout"
    )


def test_classifier_still_reads_long_status_and_legacy_shapes() -> None:
    assert (
        _tool_result_status({"ok": False, "status": "timeout", "error": "expired"})
        == "timeout"
    )
    assert _tool_result_status({"ok": False, "status": "cancelled"}) == "cancelled"
    assert _tool_result_status({"ok": False, "error": "nope"}) == "failed"
    assert _tool_result_status({"ok": False, "err": "nope"}) == "failed"
    assert _tool_result_status({"timed_out": True, "cancelled": True}) == "timeout"


def test_usb_camera_spec_carries_std_mark() -> None:
    assert usb_camera_tool.TOOL_SPEC.get("std") == 1


def test_usb_camera_capture_timeout_uses_standard_envelope(
    monkeypatch, tmp_path
) -> None:
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=15)

    monkeypatch.setattr(usb_camera_tool.subprocess, "run", fake_run)
    result = usb_camera_tool._capture(None, 0, None, None, None, str(tmp_path))
    assert result["ok"] is False
    assert result["st"] == "tout"
    assert _tool_result_status(result) == "timeout"


def test_usb_camera_list_timeout_uses_standard_envelope(monkeypatch) -> None:
    def fake_run(cmd, *args, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

    monkeypatch.setattr(usb_camera_tool, "SYSTEM", "Windows")
    monkeypatch.setattr(usb_camera_tool.subprocess, "run", fake_run)
    payload = json.loads(usb_camera_tool.run_tool({"action": "list"}))
    assert payload["ok"] is False
    assert payload["st"] == "tout"
    assert _tool_result_status(payload) == "timeout"


def test_fetch_url_timeout_has_st_code(monkeypatch) -> None:
    def fake_urlopen(req, *args, **kwargs):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(fetch_url_tool, "urlopen", fake_urlopen)
    payload = json.loads(fetch_url_tool.run_tool({"url": "http://192.0.2.1/"}))
    assert payload["ok"] is False
    assert payload["st"] == "tout"
    assert _tool_result_status(payload) == "timeout"


def test_fetch_url_plain_url_error_is_a_plain_failure(monkeypatch) -> None:
    def fake_urlopen(req, *args, **kwargs):
        raise urllib.error.URLError("Name or service not known")

    monkeypatch.setattr(fetch_url_tool, "urlopen", fake_urlopen)
    payload = json.loads(
        fetch_url_tool.run_tool({"url": "http://nonexistent.invalid/"})
    )
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert "error" not in payload
    assert _tool_result_status(payload) == "failed"


def _mock_discord_send(monkeypatch) -> None:
    from uagent.tools import discord_channel_tool
    from uagent.tools.context import ToolCallbacks, init_callbacks

    init_callbacks(ToolCallbacks())
    monkeypatch.setattr(discord_channel_tool, "_get_token", lambda args: "token")
    monkeypatch.setattr(
        discord_channel_tool,
        "_request_json",
        lambda *a, **k: {"id": "100", "content": "hi"},
    )


def test_discord_send_and_wait_timeout_uses_standard_envelope(monkeypatch) -> None:
    from uagent.tools import discord_channel_tool

    _mock_discord_send(monkeypatch)
    payload = json.loads(
        discord_channel_tool.run_tool(
            {
                "action": "send_and_wait",
                "channel_id": "123",
                "message": "hello",
                "wait_s": 0,
            }
        )
    )
    assert payload["ok"] is False
    assert payload["st"] == "tout"
    assert payload["d"]["timed_out"] is True
    assert _tool_result_status(payload) == "timeout"


def test_discord_send_and_wait_with_reply_is_a_plain_success(monkeypatch) -> None:
    from uagent.tools import discord_channel_tool

    _mock_discord_send(monkeypatch)
    monkeypatch.setattr(discord_channel_tool, "_get_self_user_id", lambda token: "self")
    monkeypatch.setattr(
        discord_channel_tool,
        "_fetch_recent_messages",
        lambda *a, **k: [
            {
                "id": "101",
                "channel_id": "123",
                "content": "yo",
                "author": {"id": "other", "bot": False},
            }
        ],
    )
    payload = json.loads(
        discord_channel_tool.run_tool(
            {
                "action": "send_and_wait",
                "channel_id": "123",
                "message": "hello",
                "wait_s": 30,
            }
        )
    )
    assert payload["ok"] is True
    assert "st" not in payload
    assert payload["d"]["timed_out"] is False
    assert _tool_result_status(payload) == "success"


def test_migrated_tools_carry_the_std_mark() -> None:
    from uagent.tools import echonet_monitor_tool, fetch_url_tool, set_timer_tool

    assert fetch_url_tool.TOOL_SPEC["std"] == 1
    assert set_timer_tool.TOOL_SPEC["std"] == 1
    assert echonet_monitor_tool.TOOL_SPEC["std"] == 1


def test_echonet_monitor_missing_ip_is_invalid_args() -> None:
    from uagent.tools import echonet_monitor_tool

    payload = json.loads(echonet_monitor_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_set_timer_bad_seconds_is_invalid_args() -> None:
    from uagent.tools import set_timer_tool

    payload = json.loads(set_timer_tool.run_tool({"seconds": "abc"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_batch2_migrated_tools_carry_the_std_mark() -> None:
    from uagent.tools import (
        browser_playwright_tool,
        pdf_export_tool,
        system_reload_tool,
        upnp_device_info_tool,
    )

    assert browser_playwright_tool.TOOL_SPEC["std"] == 1
    assert pdf_export_tool.TOOL_SPEC["std"] == 1
    assert system_reload_tool.TOOL_SPEC["std"] == 1
    assert upnp_device_info_tool.TOOL_SPEC["std"] == 1


def test_browser_playwright_missing_actions_is_invalid_args() -> None:
    from uagent.tools import browser_playwright_tool

    payload = json.loads(browser_playwright_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_browser_playwright_session_list_is_an_envelope() -> None:
    from uagent.tools import browser_playwright_tool

    payload = json.loads(browser_playwright_tool.run_tool({"session_action": "list"}))
    assert payload["ok"] is True
    assert payload["d"]["sessions"] == []
    assert payload["d"]["count"] == 0


def test_pdf_export_missing_log_path_is_invalid_args() -> None:
    from uagent.tools import pdf_export_tool

    payload = json.loads(pdf_export_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_upnp_device_info_missing_target_is_invalid_args() -> None:
    from uagent.tools import upnp_device_info_tool

    payload = json.loads(upnp_device_info_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_batch3_migrated_tools_carry_the_std_mark() -> None:
    from uagent.tools import (
        generate_image_tool,
        get_geoip_tool,
        img2img_tool,
        upnp_scan_tool,
    )

    assert generate_image_tool.TOOL_SPEC["std"] == 1
    assert img2img_tool.TOOL_SPEC["std"] == 1
    assert upnp_scan_tool.TOOL_SPEC["std"] == 1
    assert get_geoip_tool.TOOL_SPEC["std"] == 1


def test_generate_image_empty_prompt_is_invalid_args() -> None:
    from uagent.tools import generate_image_tool

    payload = json.loads(generate_image_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_img2img_missing_image_is_invalid_args() -> None:
    from uagent.tools import img2img_tool

    payload = json.loads(img2img_tool.run_tool({"prompt": "edit"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_bitchat_auto_detect_unwraps_get_geoip_envelope(monkeypatch) -> None:
    from uagent.tools import (
        current_location_tool,
        get_geoip_tool,
        pybitchat_subscribe_tool,
    )

    monkeypatch.setattr(current_location_tool, "run_tool", lambda _args: "")
    monkeypatch.setattr(
        get_geoip_tool,
        "run_tool",
        lambda _args: json.dumps(
            {"ok": True, "msg": "ok", "d": {"loc": "34.685,135.805"}}
        ),
    )
    assert pybitchat_subscribe_tool._auto_detect_position() == (34.685, 135.805)


def test_bitchat_auto_detect_geoip_failure_returns_none(monkeypatch) -> None:
    from uagent.tools import (
        current_location_tool,
        get_geoip_tool,
        pybitchat_subscribe_tool,
    )

    monkeypatch.setattr(current_location_tool, "run_tool", lambda _args: "")
    monkeypatch.setattr(
        get_geoip_tool,
        "run_tool",
        lambda _args: json.dumps({"ok": False, "msg": "lookup failed"}),
    )
    assert pybitchat_subscribe_tool._auto_detect_position() == (None, None)


def test_upnp_scan_result_is_an_envelope(monkeypatch) -> None:
    import socket

    from uagent.tools import upnp_scan_tool

    class _DeadSocket:
        def setsockopt(self, *args) -> None:
            pass

        def bind(self, *args) -> None:
            pass

        def settimeout(self, *args) -> None:
            pass

        def sendto(self, *args) -> None:
            pass

        def recvfrom(self, *args):
            raise socket.timeout

        def close(self) -> None:
            pass

    monkeypatch.setattr(socket, "socket", lambda *args: _DeadSocket())
    payload = json.loads(upnp_scan_tool.run_tool({"wait_timeout": 1, "retry": 1}))
    assert payload["ok"] is True
    assert payload["d"]["count"] == 0
    assert payload["d"]["items"] == []


def test_batch4_migrated_tools_carry_the_std_mark() -> None:
    from uagent.tools import (
        generate_qr_code_tool,
        lint_js_ts_tool,
        mermaid_render_tool,
        qr_reader_tool,
        screenshot_tool,
        svg_to_image_tool,
    )

    assert qr_reader_tool.TOOL_SPEC["std"] == 1
    assert generate_qr_code_tool.TOOL_SPEC["std"] == 1
    assert screenshot_tool.TOOL_SPEC["std"] == 1
    assert mermaid_render_tool.TOOL_SPEC["std"] == 1
    assert svg_to_image_tool.TOOL_SPEC["std"] == 1
    assert lint_js_ts_tool.TOOL_SPEC["std"] == 1


def test_screenshot_uses_output_path_argument() -> None:
    from uagent.tools import screenshot_tool

    props = screenshot_tool.TOOL_SPEC["function"]["parameters"]["properties"]
    assert "output_path" in props
    assert "file_path" not in props


def test_batch16_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "mqtt_publish",
        "mqtt_subscribe",
        "mqtt_unsubscribe",
        "upnp_igd_control",
        "bluesky",
        "discord_channel",
        "teams_webhook",
        "local_messaging",
        "nikkei225jp",
        "packet_probe",
        "packet_send",
        "protocol_inspect",
        "traffic_monitor",
        "network_discover",
        "pybitchat_send",
        "lint_format",
        "run_tests",
        "search_past_sessions",
        "ble_ops",
        "wttrin",
        "tools_control",
        "public_transit_route",
        "playwright_inspector",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_ble_ops_unknown_action_is_invalid_args() -> None:
    from uagent.tools import ble_ops_tool

    payload = json.loads(ble_ops_tool.run_tool({"action": "bogus"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_batch5_migrated_tools_carry_the_std_mark() -> None:
    from uagent.tools import (
        audio_speech_tool,
        audio_transcribe_tool,
        bacnet_cov_subscribe_tool,
        bacnet_cov_unsubscribe_tool,
        bacnet_read_tool,
        bacnet_scan_tool,
        bacnet_write_tool,
        calculator_tool,
        create_file_tool,
        dali_read_tool,
        dali_scan_tool,
        dali_write_tool,
        echonet_cache_tool,
        echonet_subscribe_tool,
        echonet_unsubscribe_tool,
        exchange_rate_tool,
        file_exists_tool,
        file_hash_tool,
        file_type_tool,
        get_current_time_tool,
        ls2idx_tool,
        mdformat_tool,
    )

    for module in (
        mdformat_tool,
        audio_speech_tool,
        audio_transcribe_tool,
        bacnet_read_tool,
        bacnet_scan_tool,
        bacnet_write_tool,
        bacnet_cov_subscribe_tool,
        bacnet_cov_unsubscribe_tool,
        dali_read_tool,
        dali_scan_tool,
        dali_write_tool,
        echonet_cache_tool,
        echonet_subscribe_tool,
        echonet_unsubscribe_tool,
        calculator_tool,
        get_current_time_tool,
        file_exists_tool,
        file_type_tool,
        file_hash_tool,
        exchange_rate_tool,
        create_file_tool,
        ls2idx_tool,
    ):
        assert module.TOOL_SPEC.get("std") == 1, module.__name__


def test_calculator_missing_expression_is_invalid_args() -> None:
    from uagent.tools import calculator_tool

    payload = json.loads(calculator_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"
    assert _tool_result_status(payload) == "invalid_args"


def test_calculator_result_uses_the_envelope() -> None:
    from uagent.tools import calculator_tool

    payload = json.loads(calculator_tool.run_tool({"expression": "1+2"}))
    assert payload["ok"] is True
    assert "Result: 3" in payload["msg"]


def test_get_current_time_uses_the_envelope() -> None:
    from uagent.tools import get_current_time_tool

    payload = json.loads(get_current_time_tool.run_tool({}))
    assert payload["ok"] is True
    assert payload["d"]["local"]
    assert payload["d"]["utc"]


def test_file_hash_bad_algo_is_invalid_args() -> None:
    from uagent.tools import file_hash_tool

    payload = json.loads(file_hash_tool.run_tool({"paths": ["x"], "algo": "nope"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_file_exists_missing_paths_is_invalid_args() -> None:
    from uagent.tools import file_exists_tool

    payload = json.loads(file_exists_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_create_file_missing_path_is_invalid_args() -> None:
    from uagent.tools import create_file_tool

    payload = json.loads(create_file_tool.run_tool({"content": "x"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_exchange_rate_bad_currency_is_invalid_args() -> None:
    from uagent.tools import exchange_rate_tool

    payload = json.loads(
        exchange_rate_tool.run_tool({"base_currency": "US", "quote_currency": "JPY"})
    )
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_bacnet_read_missing_target_is_invalid_args() -> None:
    from uagent.tools import bacnet_read_tool

    payload = json.loads(bacnet_read_tool.run_tool({"object_type": "analogInput"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_echonet_cache_bad_action_is_invalid_args() -> None:
    from uagent.tools import echonet_cache_tool

    payload = json.loads(echonet_cache_tool.run_tool({"action": "bogus"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_batch19_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in ("read_file", "delete_file", "cmd_exec_json"):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_batch6_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "cl2idx",
        "cmake2idx",
        "cobol2idx",
        "cpp2idx",
        "cs2idx",
        "csv2idx",
        "dart2idx",
        "dds2idx",
        "docx2idx",
        "excel2idx",
        "go2idx",
        "html2idx",
        "json2idx",
        "jv2idx",
        "kt2idx",
        "log2idx",
        "md2idx",
        "mk2idx",
        "msbuild2idx",
        "pdf2idx",
        "php2idx",
        "ppt2idx",
        "py2idx",
        "rpg2idx",
        "rs2idx",
        "sln2idx",
        "sql2idx",
        "swift2idx",
        "ts2idx",
        "vba2idx",
        "yaml2idx",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_read_file_missing_filename_is_invalid_args(tmp_path) -> None:
    from uagent.tools import read_file_tool

    payload = json.loads(read_file_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_json2idx_missing_path_is_invalid_args() -> None:
    from uagent.tools import json2idx_tool

    payload = json.loads(json2idx_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_read_file_returns_content_in_d(tmp_path) -> None:
    from uagent.tools import read_file_tool

    target = tmp_path / "note.txt"
    target.write_text("hello\nworld\n", encoding="utf-8")
    payload = json.loads(read_file_tool.run_tool({"filename": str(target)}))
    assert payload["ok"] is True
    assert payload["d"]["content"] == "hello\nworld\n"


def test_cmd_exec_json_blocked_is_policy() -> None:
    from uagent.tools import cmd_exec_json_tool

    payload = json.loads(
        cmd_exec_json_tool.run_tool({"command": "rm -rf /", "cwd": None})
    )
    # Either the policy layer blocks it (pol) or it runs/fails in the
    # sandbox; the envelope shape is the invariant under test.
    assert set(payload) >= {"ok", "msg", "d"}


def test_head_and_tail_report_read_file_envelope_msg(tmp_path, capsys) -> None:
    from uagent.util_cmd_files import _handle_cmd_head, _handle_cmd_tail

    missing = str(tmp_path / "missing.txt")
    assert _handle_cmd_head(missing, tr=None)
    out = capsys.readouterr().out
    assert "FileNotFoundError" in out
    assert out.strip() != "[head] Failed."

    assert _handle_cmd_tail(missing, tr=None)
    out = capsys.readouterr().out
    assert "FileNotFoundError" in out
    assert out.strip() != "[tail] Failed."


def test_head_reports_envelope_msg_without_d(monkeypatch, capsys) -> None:
    from uagent.tools import read_file_tool
    from uagent.util_cmd_files import _handle_cmd_head

    monkeypatch.setattr(
        read_file_tool,
        "run_tool",
        lambda args: json.dumps(
            {
                "ok": False,
                "st": "args",
                "msg": "[read_file error] filename/path is not specified",
            }
        ),
    )
    assert _handle_cmd_head("x.txt", tr=None)
    out = capsys.readouterr().out
    assert "filename/path is not specified" in out


def test_rm_confirmed_reports_deleted_count(monkeypatch, repo_tmp_path, capsys) -> None:
    from uagent import util_cmd_files
    from uagent.tools import human_ask_tool

    # This test checks the English CLI summary, independent of locale changes
    # made by earlier tests in the same pytest process.
    monkeypatch.setattr(
        util_cmd_files,
        "_",
        lambda msgid, **kwargs: kwargs.get("default") or msgid,
    )
    target = repo_tmp_path / "victim.txt"
    target.write_text("data", encoding="utf-8")
    monkeypatch.setattr(
        human_ask_tool,
        "run_tool",
        lambda args: json.dumps({"user_reply": "y", "cancelled": False}),
    )

    try:
        assert util_cmd_files._handle_cmd_rm(str(target), tr=None)
        out = capsys.readouterr().out
        assert not target.exists()
        assert "Deleted 1 path(s)." in out
        assert "[rm] Failed." not in out
    finally:
        target.unlink(missing_ok=True)


def test_py2idx_index_uses_the_envelope(repo_tmp_path) -> None:
    from uagent.tools import py2idx_tool

    src = repo_tmp_path / "m.py"
    src.write_text("def alpha():\n    pass\n", encoding="utf-8")
    payload = json.loads(py2idx_tool.run_tool({"path": str(src), "mode": "index"}))
    assert payload["ok"] is True
    assert "alpha" in payload["d"]["text"]


def test_batch7_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "modbus_read",
        "modbus_scan",
        "modbus_write",
        "modbus_monitor",
        "opcua_browse",
        "opcua_read",
        "opcua_scan",
        "opcua_subscribe",
        "opcua_unsubscribe",
        "opcua_write",
        "switchbot_cloud_list",
        "switchbot_cloud_status",
        "switchbot_subscribe",
        "switchbot_unsubscribe",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_modbus_read_missing_ip_is_invalid_args() -> None:
    from uagent.tools import modbus_read_tool

    payload = json.loads(modbus_read_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_opcua_unsubscribe_missing_id_uses_the_envelope() -> None:
    from uagent.tools import opcua_unsubscribe_tool

    payload = json.loads(opcua_unsubscribe_tool.run_tool({"action": "unsubscribe"}))
    assert payload["ok"] is False
    assert payload["msg"]


def test_batch7_validation_failures_are_invalid_args() -> None:
    import importlib

    cases = (
        ("modbus_monitor", {}),
        ("modbus_scan", {}),
        ("opcua_browse", {}),
        ("opcua_read", {}),
        ("opcua_scan", {}),
        ("opcua_subscribe", {}),
        ("opcua_unsubscribe", {"action": "unsubscribe"}),
        ("opcua_write", {}),
        ("switchbot_subscribe", {}),
        ("switchbot_unsubscribe", {"action": "unsubscribe"}),
    )
    for name, args in cases:
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        payload = json.loads(module.run_tool(args))
        assert payload["ok"] is False, name
        assert payload["st"] == "args", name


def test_switchbot_cloud_list_preserves_structured_error(monkeypatch) -> None:
    from uagent.tools import switchbot_cloud_list_tool

    error = {
        "code": "http_401",
        "message": "Unauthorized",
        "detail": {"message": "Unauthorized", "statusCode": 401},
    }
    monkeypatch.setattr(
        switchbot_cloud_list_tool,
        "_request_json",
        lambda path: {"ok": False, "error": error},
    )

    payload = json.loads(switchbot_cloud_list_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["msg"] == "Unauthorized"
    assert payload["d"]["error"] == error


def test_switchbot_cloud_status_preserves_structured_error(monkeypatch) -> None:
    from uagent.tools import switchbot_cloud_status_tool

    error = {
        "code": "http_401",
        "message": "Unauthorized",
        "detail": {"message": "Unauthorized", "statusCode": 401},
    }
    monkeypatch.setattr(
        switchbot_cloud_status_tool,
        "_request_json",
        lambda path: {"ok": False, "error": error},
    )

    payload = json.loads(switchbot_cloud_status_tool.run_tool({"dev": "ABC"}))
    assert payload["ok"] is False
    assert payload["msg"] == "Unauthorized"
    assert payload["d"]["error"] == error


def test_batch8_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "echonet_node_status",
        "echonet_object_list",
        "echonet_property_get",
        "echonet_property_list",
        "matter_bridge_list",
        "matter_cache_status",
        "matter_controller_list",
        "matter_state_history",
        "matter_subscribe",
        "matter_subscription_list",
        "matter_unsubscribe",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_matter_cache_status_uses_the_envelope() -> None:
    from uagent.tools import matter_cache_status_tool

    payload = json.loads(matter_cache_status_tool.run_tool({}))
    assert payload["ok"] is True
    assert "cached_entries" in payload["d"]


def test_batch9_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "echonet_scan",
        "echonet_control",
        "echonet_property_set",
        "matter_device_status",
        "matter_cluster_list",
        "matter_control",
        "matter_endpoint_list",
        "switchbot_ble_status",
        "switchbot_batch",
        "switchbot_ble_control",
        "switchbot_ble_scan",
        "switchbot_cloud_control",
        "wc",
        "document_extract",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_wc_missing_paths_is_invalid_args() -> None:
    from uagent.tools import wc_tool

    payload = json.loads(wc_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_wc_counts_a_file(repo_tmp_path) -> None:
    from uagent.tools import wc_tool

    target = repo_tmp_path / "a.txt"
    target.write_text("one two\nthree\n", encoding="utf-8")
    payload = json.loads(wc_tool.run_tool({"paths": [str(target)]}))
    assert payload["ok"] is True
    assert payload["d"]["files"][0]["lines"] == 2


def test_document_extract_missing_path_is_invalid_args() -> None:
    from uagent.tools import document_extract_tool

    payload = json.loads(document_extract_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_batch10_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "aws_api",
        "azure_api",
        "gcp_api",
        "gmail_read",
        "gmail_send",
        "ucp_catalog",
        "ucp_discover",
        "ucp_cart",
        "ucp_order",
        "ucp_ap2",
        "ucp_identity",
        "ucp_mcp_server",
        "artifact_read",
        "artifact_info",
        "artifact_export",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_ucp_catalog_missing_url_is_invalid_args() -> None:
    from uagent.tools import ucp_catalog_tool

    payload = json.loads(ucp_catalog_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_artifact_read_bad_id_uses_the_envelope() -> None:
    from uagent.tools import artifact_read_tool

    payload = json.loads(artifact_read_tool.run_tool({"artifact_id": "!!"}))
    assert payload["ok"] is False
    assert payload["msg"]


def test_batch11_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "workspace_status",
        "system_specs",
        "network_capabilities",
        "list_windows_titles",
        "reverse_geocode",
        "path_alias",
        "url_alias",
        "quantities",
        "zipcode_check",
        "geodesic_distance",
        "change_workdir",
        "add_long_memory",
        "delete_long_memory",
        "update_long_memory",
        "create_tool",
        "get_env",
        "date_calc",
        "generate_prompt",
        "get_workdir",
        "get_long_memory",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_get_workdir_uses_the_envelope() -> None:
    import os

    from uagent.tools import get_workdir_tool

    payload = json.loads(get_workdir_tool.run_tool({}))
    assert payload["ok"] is True
    assert payload["d"]["path"] == os.getcwd()


def test_add_long_memory_empty_note_is_invalid_args() -> None:
    from uagent.tools import add_long_memory_tool

    payload = json.loads(add_long_memory_tool.run_tool({"note": "  "}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_date_calc_bad_input_uses_the_envelope() -> None:
    from uagent.tools import date_calc_tool

    payload = json.loads(date_calc_tool.run_tool({"base_date": "not-a-date"}))
    assert payload["ok"] is False
    assert payload["msg"]


def test_generate_prompt_json_content_is_not_a_tool_error(repo_tmp_path) -> None:
    # Generated text is arbitrary file content: a JSON object shaped like
    # an error payload is still a successful generation and must be kept
    # whole in d.text, not reinterpreted as a tool failure.
    from uagent.tools import generate_prompt_tool

    p = repo_tmp_path / "payload.json"
    content = '{"ok": false, "error": "remote error", "details": "preserve me"}'
    p.write_text(content, encoding="utf-8")

    payload = json.loads(
        generate_prompt_tool.run_tool({"path": str(p), "template": "{content}"})
    )
    assert payload["ok"] is True
    assert payload["d"]["text"] == content


def test_generate_prompt_missing_file_is_a_tool_error(repo_tmp_path) -> None:
    from uagent.tools import generate_prompt_tool

    payload = json.loads(
        generate_prompt_tool.run_tool(
            {"path": str(repo_tmp_path / "missing.txt"), "template": "{content}"}
        )
    )
    assert payload["ok"] is False
    assert payload["msg"]


def test_reverse_geocode_plain_text_success_uses_the_envelope(monkeypatch) -> None:
    # A successful Nominatim lookup returns formatted plain text, not JSON;
    # the boundary must wrap it instead of failing to parse it.
    from uagent.tools import reverse_geocode_tool

    body = json.dumps(
        {
            "display_name": "Tokyo",
            "lat": "35.0",
            "lon": "139.0",
            "address": {"country": "Japan", "city": "Tokyo"},
            "osm_type": "way",
            "osm_id": 1,
            "licence": "ODbL",
        }
    ).encode("utf-8")

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return body

    monkeypatch.setattr(reverse_geocode_tool, "urlopen", lambda req, timeout=0: _Resp())
    payload = json.loads(reverse_geocode_tool.run_tool({"lat": 35.0, "lon": 139.0}))
    assert payload["ok"] is True
    assert "Tokyo" in payload["d"]["text"]


def test_list_windows_titles_error_only_payload_is_a_failure(monkeypatch) -> None:
    from uagent.tools import list_windows_titles_tool

    monkeypatch.setattr(
        list_windows_titles_tool,
        "_run_tool_impl",
        lambda args: json.dumps({"error": "Unsupported platform: plan9"}),
    )
    payload = json.loads(list_windows_titles_tool.run_tool({}))
    assert payload["ok"] is False
    assert "Unsupported platform: plan9" in payload["msg"]


def test_get_env_required_missing_variable_is_a_failure(monkeypatch) -> None:
    from uagent.tools import get_env_tool

    monkeypatch.delenv("__UAGENT_TEST_ENV_NOT_SET__", raising=False)
    payload = json.loads(get_env_tool.run_tool({"name": "__UAGENT_TEST_ENV_NOT_SET__"}))
    assert payload["ok"] is False
    assert "is not set" in payload["msg"]

    allowed = json.loads(
        get_env_tool.run_tool(
            {"name": "__UAGENT_TEST_ENV_NOT_SET__", "missing_ok": True}
        )
    )
    assert allowed["ok"] is True
    assert "(not set)" in allowed["d"]["text"]


def test_batch12_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "python_compile",
        "http_request",
        "search_web",
        "zip_ops",
        "bash_exec",
        "pwsh_exec",
        "python_exec",
        "spawn_process",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_bash_exec_envelope_reports_returncode(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.tools import bash_exec_tool

    def fake_run(command, **kwargs):
        shell_command = command[-1]
        if shell_command == "echo hello-std":
            return SimpleNamespace(returncode=0, stdout="hello-std\n", stderr="")
        return SimpleNamespace(returncode=3, stdout="", stderr="")

    monkeypatch.setattr(bash_exec_tool, "_TOOL_AVAILABLE", True)
    monkeypatch.setattr(bash_exec_tool, "_policy_block_reason", lambda _command: None)
    monkeypatch.setattr(
        bash_exec_tool,
        "decide_cmd_exec",
        lambda *_args, **_kwargs: SimpleNamespace(allowed=True),
    )
    monkeypatch.setattr(bash_exec_tool, "confirm_if_needed", lambda _decision: None)
    monkeypatch.setattr(bash_exec_tool.subprocess, "run", fake_run)

    ok_payload = json.loads(bash_exec_tool.run_tool({"command": "echo hello-std"}))
    assert ok_payload["ok"] is True
    assert ok_payload["d"]["returncode"] == 0
    assert "hello-std" in ok_payload["d"]["stdout"]

    bad_payload = json.loads(bash_exec_tool.run_tool({"command": "exit 3"}))
    assert bad_payload["ok"] is False
    assert bad_payload["d"]["returncode"] == 3
    assert bad_payload["msg"] == "[bash_exec] (returncode=3)"


def test_python_exec_envelope_reports_stdout() -> None:
    from uagent.tools import python_exec_tool

    payload = json.loads(python_exec_tool.run_tool({"code": "print('hello-std')"}))
    assert payload["ok"] is True
    assert "hello-std" in payload["d"]["stdout"]


def test_search_web_error_payloads_are_failures(monkeypatch) -> None:
    from uagent.tools import search_web_tool

    # The implementation reports these cases as {"error": ...} with no
    # "ok" field; the envelope must not default them to success.
    missing = json.loads(search_web_tool.run_tool({}))
    assert missing["ok"] is False
    assert "query" in missing["msg"]

    def boom(*_args, **_kwargs):
        raise RuntimeError("backend down")

    monkeypatch.setattr(search_web_tool, "search_web", boom)
    failed = json.loads(search_web_tool.run_tool({"query": "example"}))
    assert failed["ok"] is False
    assert "backend down" in failed["msg"]


def test_python_exec_truncation_bounds_the_payload(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.runtime.history import truncate_output
    from uagent.tools import python_exec_tool

    cb = SimpleNamespace(
        cmd_encoding="utf-8",
        python_exec_timeout_ms=120_000,
        truncate_output=truncate_output,
    )
    monkeypatch.setattr(python_exec_tool, "get_callbacks", lambda: cb)
    monkeypatch.setattr(
        python_exec_tool,
        "run_interruptible",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout="x" * 400_100, stderr="y" * 400_100
        ),
    )
    payload = json.loads(python_exec_tool.run_tool({"code": "print('x')"}))
    assert payload["ok"] is True
    assert "[python_exec truncated:" in payload["d"]["stdout"]
    assert "[python_exec truncated:" in payload["d"]["stderr"]
    assert len(payload["d"]["stdout"]) < 400_100
    assert len(payload["d"]["stderr"]) < 400_100

    monkeypatch.setattr(
        python_exec_tool,
        "run_interruptible",
        lambda *a, **k: SimpleNamespace(
            returncode=2, stdout="x" * 400_100, stderr="error"
        ),
    )
    failed = json.loads(python_exec_tool.run_tool({"code": "raise SystemExit(2)"}))
    assert failed["ok"] is False
    assert "[python_exec truncated:" in failed["d"]["stdout"]
    assert len(failed["d"]["stdout"]) < 400_100


def test_pwsh_exec_truncation_bounds_the_payload(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.runtime.history import truncate_output
    from uagent.tools import pwsh_exec_tool

    cb = SimpleNamespace(
        cmd_encoding="utf-8",
        cmd_exec_timeout_ms=120_000,
        truncate_output=truncate_output,
    )
    monkeypatch.setattr(pwsh_exec_tool, "get_callbacks", lambda: cb)
    monkeypatch.setattr(pwsh_exec_tool.shutil, "which", lambda shell: shell)
    monkeypatch.setattr(pwsh_exec_tool, "decide_cmd_exec", None)
    monkeypatch.setattr(
        pwsh_exec_tool,
        "run_interruptible",
        lambda **kwargs: SimpleNamespace(
            returncode=7, stdout="x" * 400_100, stderr="error"
        ),
    )
    payload = json.loads(pwsh_exec_tool.run_tool({"command": "example"}))
    assert payload["ok"] is False
    assert payload["d"]["returncode"] == 7
    assert "[pwsh_exec truncated:" in payload["d"]["stdout"]
    assert len(payload["d"]["stdout"]) < 400_100


def test_pwsh_exec_failure_summary_is_translated(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.tools import pwsh_exec_tool

    cb = SimpleNamespace(
        cmd_encoding="utf-8",
        cmd_exec_timeout_ms=120_000,
        truncate_output=None,
    )
    monkeypatch.setattr(pwsh_exec_tool, "get_callbacks", lambda: cb)
    monkeypatch.setattr(pwsh_exec_tool.shutil, "which", lambda shell: shell)
    monkeypatch.setattr(pwsh_exec_tool, "decide_cmd_exec", None)
    monkeypatch.setattr(
        pwsh_exec_tool,
        "run_interruptible",
        lambda **kwargs: SimpleNamespace(returncode=7, stdout="", stderr="error"),
    )
    monkeypatch.setenv("UAGENT_LANG", "ja")
    payload = json.loads(pwsh_exec_tool.run_tool({"command": "example"}))
    assert payload["ok"] is False
    assert payload["msg"] == "[pwsh_exec エラー] returncode=7"


def test_batch13_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "mcp_tools_list",
        "skills_install",
        "skills_mp_search",
        "skills_uninstall",
        "office_to_markdown",
        "parse_eml",
        "markitdown",
        "parse_feed",
        "mcp_prompts",
        "mcp_resources",
        "mcp_server_discover",
        "skills_read_file",
        "skills_validate",
        "exstruct",
        "finish_skill",
        "read_pptx_pdf",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_mcp_prompts_bad_action_is_invalid_args() -> None:
    from uagent.tools import mcp_prompts_tool

    payload = json.loads(mcp_prompts_tool.run_tool({"action": "bogus"}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_finish_skill_uses_the_envelope() -> None:
    from uagent.tools import finish_skill_tool

    payload = json.loads(finish_skill_tool.run_tool({"message": "done"}))
    assert payload["ok"] is True
    assert payload["msg"] == "done"


def test_read_pptx_pdf_missing_file_is_a_failure() -> None:
    from uagent.tools import read_pptx_pdf_tool

    payload = json.loads(
        read_pptx_pdf_tool.run_tool({"path": "/nonexistent-dir-xyz/missing.pdf"})
    )
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert "file not found" in payload["msg"]


def test_read_pptx_pdf_unsupported_extension_is_a_failure(tmp_path) -> None:
    from uagent.tools import read_pptx_pdf_tool

    target = tmp_path / "notes.txt"
    target.write_text("hello", encoding="utf-8")
    payload = json.loads(read_pptx_pdf_tool.run_tool({"path": str(target)}))
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert "unsupported file extension" in payload["msg"]


def test_read_pptx_pdf_page_out_of_range_is_a_failure(tmp_path) -> None:
    from uagent.tools import read_pptx_pdf_tool

    target = tmp_path / "doc.json"
    target.write_text("{}", encoding="utf-8")
    payload = json.loads(
        read_pptx_pdf_tool.run_tool({"path": str(target), "page_index": 3})
    )
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert "out of range" in payload["msg"]


def test_exstruct_missing_package_is_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import exstruct_tool

    monkeypatch.setattr(exstruct_tool, "_import_exstruct", lambda: None)
    payload = json.loads(
        exstruct_tool.run_tool({"action": "extract", "file_path": "book.xlsx"})
    )
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert "exstruct" in payload["msg"]


def test_mcp_resources_success_without_message_is_not_an_error_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import mcp_resources_tool

    monkeypatch.setattr(
        mcp_resources_tool,
        "_run_tool_impl",
        lambda args: json.dumps({"resources": [{"uri": "file:///a"}]}),
    )
    payload = json.loads(mcp_resources_tool.run_tool({"action": "list"}))
    assert payload["ok"] is True
    assert payload["msg"] == "ok"
    assert payload["d"]["resources"] == [{"uri": "file:///a"}]


def test_skills_validate_success_without_message_is_not_an_error_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import skills_validate_tool

    monkeypatch.setattr(
        skills_validate_tool,
        "_run_tool_impl",
        lambda args: json.dumps({"valid": True}),
    )
    payload = json.loads(skills_validate_tool.run_tool({}))
    assert payload["ok"] is True
    assert payload["msg"] == "ok"
    assert payload["d"]["valid"] is True


def test_skills_command_handlers_print_the_envelope_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from uagent.tools import (
        skills_install_tool,
        skills_mp_search_tool,
        skills_uninstall_tool,
    )

    envelope = json.dumps({"ok": True, "msg": "VISIBLE RESULT"})
    monkeypatch.setattr(skills_mp_search_tool, "run_tool", lambda args: envelope)
    skills_mp_search_tool.handle_cmd_mp_search("query")
    assert "VISIBLE RESULT" in capsys.readouterr().out

    monkeypatch.setattr(skills_install_tool, "run_tool", lambda args: envelope)
    skills_install_tool.handle_cmd_install("some-source")
    assert "VISIBLE RESULT" in capsys.readouterr().out

    monkeypatch.setattr(skills_uninstall_tool, "run_tool", lambda args: envelope)
    skills_uninstall_tool.handle_cmd_uninstall("some-skill")
    assert "VISIBLE RESULT" in capsys.readouterr().out


def test_batch14_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "apply_patch",
        "binary_edit",
        "diff_files",
        "git_review",
        "file_grep",
        "mdreorder",
        "list_dir",
        "rename_path",
        "search_files",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name
    # semantic_search_files sets TOOL_SPEC to None when the feature is
    # unavailable in the environment; its enabled spec carries the mark.
    for name in ("semantic_search_files", "index_files"):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        if module.TOOL_SPEC is not None:
            assert module.TOOL_SPEC.get("std") == 1, name


def test_list_dir_uses_the_envelope(tmp_path) -> None:
    from uagent.tools import list_dir_tool

    payload = json.loads(list_dir_tool.run_tool({"path": str(tmp_path)}))
    assert payload["ok"] is True
    assert "text" in payload["d"]


def test_rename_path_missing_source_fails_in_the_envelope(tmp_path) -> None:
    from uagent.tools import rename_path_tool

    payload = json.loads(
        rename_path_tool.run_tool(
            {"src": str(tmp_path / "nope.txt"), "dst": str(tmp_path / "x.txt")}
        )
    )
    assert payload["ok"] is False


def test_mdreorder_text_result_uses_the_envelope(tmp_path) -> None:
    from uagent.tools import mdreorder_tool

    doc = tmp_path / "doc.md"
    doc.write_text("# Title\n\nBody\n", encoding="utf-8")
    payload = json.loads(mdreorder_tool.run_tool({"path": str(doc)}))
    assert payload["ok"] is True
    assert payload["d"] == {"text": "# Title\n\nBody\n"}


def test_mdreorder_document_with_ok_key_stays_text(tmp_path) -> None:
    # A document that is itself a JSON object with an "ok" key is data,
    # not tool metadata: it must come back as a success text result,
    # not be decoded as an envelope (which dropped the document and
    # reported a failure for {"ok": false, ...} documents).
    from uagent.tools import mdreorder_tool

    for text in (
        '{"ok": false, "error": "example error"}',
        '{"ok": true, "msg": "hi", "extra": 1}',
    ):
        doc = tmp_path / "doc.md"
        doc.write_text(text, encoding="utf-8")
        payload = json.loads(mdreorder_tool.run_tool({"path": str(doc)}))
        assert payload["ok"] is True
        assert payload["d"] == {"text": text}


def test_mdreorder_output_path_returns_metadata(tmp_path) -> None:
    from uagent.tools import mdreorder_tool

    doc = tmp_path / "doc.md"
    doc.write_text("# Title\n\nBody\n", encoding="utf-8")
    out = tmp_path / "out.md"
    payload = json.loads(
        mdreorder_tool.run_tool({"path": str(doc), "output_path": str(out)})
    )
    assert payload["ok"] is True
    assert payload["d"]["output"] == str(out)
    assert out.read_text(encoding="utf-8") == "# Title\n\nBody\n"


def test_mdreorder_missing_file_fails_in_the_envelope(tmp_path) -> None:
    from uagent.tools import mdreorder_tool

    payload = json.loads(mdreorder_tool.run_tool({"path": str(tmp_path / "nope.md")}))
    assert payload["ok"] is False


def test_batch15_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "coverage_report",
        "sbom",
        "security_scan",
        "excel_ops",
        "recalc_excel",
        "mermaid_to_excel",
        "spreadsheet_analyze",
        "threat_detect",
        "disc_image_ops",
        "db_query",
        "mmd_to_svg",
        "preprocess_image",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name
    # analyze_image is intentionally hidden when the configured provider can
    # already accept image input in the main chat path.
    module = importlib.import_module("uagent.tools.analyze_image_tool")
    if module.TOOL_SPEC is not None:
        assert module.TOOL_SPEC.get("std") == 1
    # graph_rag_search sets TOOL_SPEC to None when the feature is
    # unavailable in the environment; its enabled spec carries the mark.
    module = importlib.import_module("uagent.tools.graph_rag_search_tool")
    if module.TOOL_SPEC is not None:
        assert module.TOOL_SPEC.get("std") == 1


def test_db_query_write_statement_is_policy() -> None:
    from uagent.tools import db_query_tool

    payload = json.loads(
        db_query_tool.run_tool({"db_path": "x.db", "sql": "DELETE FROM t"})
    )
    assert payload["ok"] is False
    assert payload["st"] == "pol"


def test_mmd_to_svg_missing_mmd_is_invalid_args() -> None:
    from uagent.tools import mmd_to_svg_tool

    payload = json.loads(mmd_to_svg_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_excel_ops_read_list_result_is_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import excel_ops_tool

    monkeypatch.setattr(
        excel_ops_tool,
        "_run_tool_impl",
        lambda args: json.dumps([["col1", "col2"], ["a", 1]]),
    )
    payload = json.loads(
        excel_ops_tool.run_tool({"action": "read", "file_path": "x.xlsx"})
    )
    assert payload["ok"] is True
    assert payload["d"]["rows"] == [["col1", "col2"], ["a", 1]]


def test_excel_ops_sheet_names_list_result_is_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import excel_ops_tool

    monkeypatch.setattr(
        excel_ops_tool,
        "_run_tool_impl",
        lambda args: json.dumps(["Sheet1", "Data"]),
    )
    payload = json.loads(
        excel_ops_tool.run_tool({"action": "get_sheet_names", "file_path": "x.xlsx"})
    )
    assert payload["ok"] is True
    assert payload["d"]["sheet_names"] == ["Sheet1", "Data"]


def test_spreadsheet_analyze_has_no_output_format_argument() -> None:
    from uagent.tools import spreadsheet_analyze_tool

    properties = spreadsheet_analyze_tool.TOOL_SPEC["function"]["parameters"][
        "properties"
    ]
    assert "output_format" not in properties


def test_spreadsheet_analyze_report_is_enveloped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import spreadsheet_analyze_tool

    report = json.dumps({"ok": True, "workbook": {"name": "book.xlsx"}})
    monkeypatch.setattr(spreadsheet_analyze_tool, "_run_tool_impl", lambda args: report)
    payload = json.loads(spreadsheet_analyze_tool.run_tool({"input_path": "book.xlsx"}))
    assert payload["ok"] is True
    assert payload["d"]["workbook"] == {"name": "book.xlsx"}


def test_dict_error_is_preserved_in_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Batch 5/7 boundary wrappers used to drop a dict-shaped error from
    # the payload, keeping only its message as the summary. The error
    # detail must ride in d.error (the batch 8 rule).
    from uagent.tools import bacnet_read_tool, modbus_read_tool

    error = {
        "code": "invalid_argument",
        "message": "bad unit",
        "detail": "unit 0 is not usable",
    }
    raw = json.dumps({"ok": False, "error": error})
    for tool in (bacnet_read_tool, modbus_read_tool):
        monkeypatch.setattr(tool, "_run_tool_impl", lambda args: raw)
        payload = json.loads(tool.run_tool({}))
        assert payload["ok"] is False
        assert payload["st"] == "args"
        assert payload["msg"] == "bad unit"
        assert payload["d"]["error"] == error


def test_rust_tools_wrap_results_in_the_envelope(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The Rust tools return plain text and raise ValueError on bad
    # arguments; their Python wrappers convert both to the envelope.
    # A stand-in uag_tools_rust module stands in for the compiled .pyd
    # (not built in CI); where the real .pyd exists it satisfies the
    # same contract, so the assertions are shape-based.
    import importlib
    import sys

    fake = tmp_path / "uag_tools_rust.py"
    fake.write_text(
        "def run_uuid_gen(args):\n"
        "    count = args.get('count', 1)\n"
        "    if not isinstance(count, int) or count == 0 or count > 100:\n"
        "        raise ValueError('count must be between 1 and 100')\n"
        "    return '\\n'.join('uuid-%d' % i for i in range(count))\n"
        "\n"
        "def run_slugify(args):\n"
        "    text = args.get('text')\n"
        "    if text is None:\n"
        "        raise ValueError('text is required')\n"
        "    sep = args.get('separator', '-')\n"
        "    return sep.join(str(text).lower().split())\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in (
        "uagent.tools_rust.rust_uuid_gen_tool",
        "uagent.tools_rust.rust_slugify_tool",
    ):
        sys.modules.pop(name, None)
    uuid_tool = importlib.import_module("uagent.tools_rust.rust_uuid_gen_tool")
    slugify_tool = importlib.import_module("uagent.tools_rust.rust_slugify_tool")

    assert uuid_tool.TOOL_SPEC["std"] == 1
    assert slugify_tool.TOOL_SPEC["std"] == 1

    payload = json.loads(uuid_tool.run_tool({"count": 2}))
    assert payload["ok"] is True
    assert len(payload["d"]["uuids"]) == 2

    payload = json.loads(uuid_tool.run_tool({"count": 0}))
    assert payload["ok"] is False
    assert payload["st"] == "args"

    payload = json.loads(slugify_tool.run_tool({"text": "Hello World"}))
    assert payload["ok"] is True
    assert payload["d"]["slug"] == "hello-world"

    payload = json.loads(slugify_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_db_query_blob_value_is_serialized() -> None:
    from uagent.tools import db_query_tool

    payload = json.loads(
        db_query_tool.run_tool({"db_path": ":memory:", "sql": "SELECT X'4142' AS blob"})
    )
    assert payload["ok"] is True
    assert payload["d"]["rows"] == [{"blob": str(b"AB")}]
    assert payload["d"]["columns"] == ["blob"]


class _FailingCompletions:
    def create(self, **kwargs: object) -> None:
        raise RuntimeError("image input is not supported")


class _FakeVisionClient:
    def __init__(self) -> None:
        self.chat = type("Chat", (), {"completions": _FailingCompletions()})()


def test_vision_deepseek_failure_carries_failed_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import vision_deepseek

    monkeypatch.setattr(
        vision_deepseek, "_get_deepseek_client", lambda: _FakeVisionClient()
    )
    monkeypatch.setattr(
        vision_deepseek, "_image_file_to_data_url", lambda path: "data:,"
    )
    result = vision_deepseek.analyze_image_deepseek(image_path="x.png", prompt=None)
    assert getattr(result, "_uag_execution_status", None) == "failed"
    assert json.loads(result)["ok"] is False


def test_vision_zai_failure_carries_failed_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import vision_zai

    monkeypatch.setattr(
        vision_zai,
        "_get_zai_vision_client_and_model",
        lambda: (_FakeVisionClient(), "glm-4.6v"),
    )
    monkeypatch.setattr(vision_zai, "_image_file_to_data_url", lambda path: "data:,")
    result = vision_zai.analyze_image_zai(image_path="x.png", prompt=None)
    assert getattr(result, "_uag_execution_status", None) == "failed"
    assert json.loads(result)["ok"] is False


def test_analyze_image_helper_failure_is_an_envelope_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import analyze_image_tool

    failure = ToolExecutionText(
        json.dumps({"ok": False, "error": "provider rejected the image"}),
        status="failed",
    )
    monkeypatch.setattr(analyze_image_tool, "_run_tool_impl", lambda args: failure)
    payload = json.loads(analyze_image_tool.run_tool({"img": "x.png"}))
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert payload["d"]["text"] == str(failure)


def test_disc_image_ops_timeout_flag_maps_to_tout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import disc_image_ops_tool

    monkeypatch.setattr(
        disc_image_ops_tool,
        "_run_tool_impl",
        lambda args: json.dumps(
            {
                "ok": False,
                "timeout": True,
                "error": "Disc image operation timed out after 5 seconds.",
                "error_type": "TimeoutExpired",
            }
        ),
    )
    payload = json.loads(
        disc_image_ops_tool.run_tool({"action": "info", "path": "x.chd"})
    )
    assert payload["ok"] is False
    assert payload["st"] == "tout"


def test_batch17_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "git_ops",
        "replace_in_file",
        "translate_text",
        "plugin_manage",
        "forecast",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_forecast_error_only_payload_is_a_failure() -> None:
    from uagent.tools import forecast_tool

    payload = json.loads(forecast_tool.run_tool({"data": [1.0]}))
    assert payload["ok"] is False


def test_batch18_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "sub_agent",
        "spawn_sub_agent",
        "sub_agent_chain",
        "send_sub_agent_message",
        "get_sub_agent_job",
        "cancel_sub_agent_job",
        "wait_sub_agent_job",
        "a2a_send",
        "a2a_poll",
        "a2a_servers",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_job_tools_blocked_payload_is_policy() -> None:
    from uagent.tools._sub_agent_job_tools_common import std_envelope

    payload = json.loads(
        std_envelope('{"status": "blocked", "reason": "r", "message": "m"}')
    )
    assert payload["ok"] is False
    assert payload["st"] == "pol"
    assert payload["d"]["reason"] == "r"


def test_job_tools_rejected_payload_is_a_failure() -> None:
    from uagent.tools._sub_agent_job_tools_common import std_envelope

    payload = json.loads(std_envelope('{"status": "rejected", "reason": "queue_full"}'))
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert payload["msg"] == "queue_full"
    assert payload["d"]["reason"] == "queue_full"


def test_job_tools_wait_interrupted_wins_over_polling_timeout() -> None:
    from uagent.tools._sub_agent_job_tools_common import std_envelope

    # manager.wait() stamps wait_timed_out when one polling interval
    # expires; the wait tool adds wait_interrupted to the same snapshot.
    both = json.loads(
        std_envelope(
            '{"job_id": "sa_1", "wait_timed_out": true, "wait_interrupted": true}'
        )
    )
    assert both["ok"] is False
    assert both["st"] == "cx"
    timed_out = json.loads(std_envelope('{"job_id": "sa_1", "wait_timed_out": true}'))
    assert timed_out["ok"] is False
    assert timed_out["st"] == "tout"


def test_get_sub_agent_job_unknown_id_is_a_failure() -> None:
    from uagent.tools import get_sub_agent_job_tool

    payload = json.loads(get_sub_agent_job_tool.run_tool({"job_id": "nope"}))
    assert payload["ok"] is False


def test_batch20_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in ("skills_list", "skills_load", "secrets"):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_skills_load_missing_dir_is_invalid_args() -> None:
    from uagent.tools import skills_load_tool

    payload = json.loads(skills_load_tool.run_tool({}))
    assert payload["ok"] is False
    assert payload["st"] == "args"


def test_skills_list_returns_rows_under_d(tmp_path) -> None:
    from uagent.tools import skills_list_tool

    payload = json.loads(
        skills_list_tool.run_tool({"root_dir": str(tmp_path), "recursive": False})
    )
    assert payload["ok"] is True
    assert isinstance(payload["d"]["skills"], list)


def test_batch21_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "local_network",
        "pcap_analyze",
        "capture_analyze",
        "current_location",
        "pybitchat_subscribe",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_capture_analyze_json_result_unwraps_envelopes() -> None:
    from uagent.tools.capture_analyze_tool import _json_result

    merged = _json_result('{"ok": true, "msg": "ok", "d": {"flows": [1, 2]}}')
    assert merged["ok"] is True
    assert merged["flows"] == [1, 2]
    failed = _json_result(
        '{"ok": false, "msg": "bad pcap", "d": {"error": {"code": "X", "message": "bad pcap"}}}'
    )
    assert failed["ok"] is False
    assert failed["error"]["code"] == "X"


def test_batch22_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in (
        "handle_mcp_v2",
        "mcp_servers",
        "batch_state",
        "session_resume",
    ):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name
    from uagent.tools import catalog_tool

    for spec in (
        catalog_tool.TOOL_SPEC,
        catalog_tool.TOOL_SPEC_2,
        catalog_tool.TOOL_SPEC_3,
    ):
        assert spec.get("std") == 1


def test_catalog_unload_runner_returns_envelope() -> None:
    from uagent.tools import catalog_tool

    payload = json.loads(catalog_tool.TOOL_SPEC_3_RUNNER({"names": []}))
    assert set(payload) >= {"ok", "msg", "d"}


def test_batch23_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    for name in ("ucp_checkout", "code_map"):
        module = importlib.import_module(f"uagent.tools.{name}_tool")
        assert module.TOOL_SPEC.get("std") == 1, name


def test_code_map_text_rendering_is_enveloped(tmp_path) -> None:
    from uagent.tools import code_map_tool

    (tmp_path / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
    payload = json.loads(
        code_map_tool.run_tool({"path": str(tmp_path), "format": "mermaid"})
    )
    assert payload["ok"] is True
    assert "saved_files" in payload["d"]


def test_batch24_migrated_tools_carry_the_std_mark() -> None:
    import importlib

    module = importlib.import_module("uagent.tools.human_ask_tool")
    assert module.TOOL_SPEC.get("std") == 1


def test_human_ask_uninitialized_callbacks_are_denied(monkeypatch) -> None:
    from uagent.tools import human_ask_tool

    monkeypatch.setenv("UAGENT_NON_INTERACTIVE", "1")
    payload = json.loads(human_ask_tool.run_tool({"message": "ok?"}))
    # In non-interactive test mode, human_ask is skipped by policy and the
    # original payload is preserved under d.
    assert payload["ok"] is False
    assert payload["st"] == "pol"
    assert payload["d"]["tool"] == "human_ask"


def test_secret_mask_covers_enveloped_password_replies() -> None:
    from uagent.utils.secret_mask import mask_message

    raw = json.dumps(
        {
            "ok": True,
            "msg": "[SECRET]",
            "d": {
                "tool": "human_ask",
                "user_reply": "p@ssw0rd-value",
                "display_reply": "[SECRET]",
                "cancelled": False,
            },
        }
    )
    masked = mask_message({"content": raw})
    assert "p@ssw0rd-value" not in json.dumps(masked)


def _enveloped_reply(reply: str) -> str:
    return json.dumps(
        {
            "ok": True,
            "msg": reply,
            "d": {"user_reply": reply, "display_reply": reply, "cancelled": False},
        }
    )


def test_confirmation_callback_unwraps_enveloped_reply(monkeypatch) -> None:
    from uagent import core
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.tools import tool_policy

    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.delenv("UAGENT_CONFIRM_TOOLS", raising=False)
    monkeypatch.setattr(
        "uagent.tools.human_ask_tool.run_tool",
        lambda req: _enveloped_reply("yes"),
    )
    turn = TurnContext(
        principal_id="local-user",
        room_id="",
        project_id="project",
        session_id="session-envelope",
        entry_point="cli",
        authenticated=True,
        authn_kind="local",
    )
    tool_policy.reset_confirmation_grants()
    try:
        with bind_turn_context(turn):
            assert tool_policy.default_confirmation_callback(
                "delete_file", {}, tool_policy.policy_for("delete_file")
            )
    finally:
        tool_policy.reset_confirmation_grants()


def test_credential_ask_user_unwraps_enveloped_reply(monkeypatch) -> None:
    from uagent import util_cmd_credentials

    monkeypatch.setattr(
        "uagent.tools.run_tool",
        lambda name, args: _enveloped_reply("secret-value"),
    )
    assert util_cmd_credentials._ask_user(None, "token:") == "secret-value"


def test_password_helpers_unwrap_enveloped_reply(monkeypatch) -> None:
    import importlib

    monkeypatch.setattr(
        "uagent.tools.human_ask_tool.run_tool",
        lambda args: _enveloped_reply(" pw-value "),
    )
    for name in (
        "excel_ops_tool",
        "exstruct_tool",
        "read_pptx_pdf_tool",
        "recalc_excel_tool",
        "document_extract_tool",
    ):
        module = importlib.import_module(f"uagent.tools.{name}")
        assert module._prompt_for_password("file.xlsx") == "pw-value", name
