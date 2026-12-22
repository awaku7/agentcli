from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent import core
from uagent import tools as tools_pkg
from uagent.tools import _trace

PATCH = "\n".join(
    [
        "--- a/src/x.py",
        "+++ b/src/x.py",
        "@@ -1,2 +1,3 @@",
        " def f():",
        "-    return 1",
        '+    token = "abc123secret"',
        "+    return 2",
        "",
    ]
)


@pytest.fixture
def shown(monkeypatch):
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.delenv("UAGENT_TOOL_ARGS", raising=False)
    monkeypatch.setattr(core, "_is_web", False, raising=False)
    monkeypatch.setattr(core, "IS_GUI", False, raising=False)
    monkeypatch.setattr(_trace, "_spinner_stop_quietly", lambda: None)
    monkeypatch.setattr(_trace, "_PENDING_TRACES", [])
    lines: list[tuple[str, str]] = []
    monkeypatch.setattr(
        _trace,
        "_emit_trace_line",
        lambda text, kind="tool": lines.extend(
            (kind, line) for line in text.split("\n")
        ),
    )
    monkeypatch.setitem(
        tools_pkg._TOOL_DESCRIBERS, "apply_patch", lambda _args: "Applying the patch."
    )
    return lines


def test_patch_is_shown_as_a_diff_with_secrets_masked(shown):
    tools_pkg._emit_tool_trace("apply_patch", {"patch_text": PATCH})
    assert ("tool", "    --- a/src/x.py") in shown
    assert ("tool", "    +++ b/src/x.py") in shown
    assert ("tool", "     def f():") in shown
    assert ("tool_diff_del", "    -    return 1") in shown
    assert ("tool_diff_add", "    +    return 2") in shown
    assert "abc123secret" not in str(shown)


def test_authorization_header_and_private_key_in_a_patch_are_masked(shown):
    patch = (
        "--- a/x\n+++ b/x\n@@ -0,0 +1,4 @@\n"
        "+Authorization: abcdef1234567890abcdef1234567890\n"
        "+-----BEGIN RSA PRIVATE KEY-----\n+MIIEabc\n+-----END RSA PRIVATE KEY-----\n"
    )
    tools_pkg._emit_tool_trace("apply_patch", {"patch_text": patch})
    assert "abcdef1234567890" not in str(shown)
    assert "MIIEabc" not in str(shown)


def test_tool_without_a_describer_shows_all_its_text_arguments(shown):
    tools_pkg._emit_tool_trace(
        "finish_skill_probe",
        {"message": "Found it.\nThree results.", "skill": "review"},
    )
    lines = [line for _kind, line in shown]
    assert lines[1:] == [
        "└ message:",
        "    Found it.",
        "    Three results.",
        '└ skill="review"',
    ]


def test_long_arguments_are_cut_and_the_rest_is_counted(shown, monkeypatch):
    content = "\n".join(f"line {i}" for i in range(50))
    tools_pkg._emit_tool_trace("probe", {"content": content})
    text = "\n".join(line for _kind, line in shown)
    assert "    line 19" in text and "line 20" not in text
    assert "30" in shown[-1][1]

    shown.clear()
    monkeypatch.setenv("UAGENT_TOOL_ARGS", "full")
    tools_pkg._emit_tool_trace("probe", {"content": content})
    assert ("tool", "    line 49") in shown


def test_unreadable_and_secret_values_stay_hidden(shown):
    tools_pkg._emit_tool_trace(
        "probe",
        {
            "code": "4/0AbCdEf",
            "data": "QUJD" * 100,
            "api_key": "k-123",
            "env": {"GITHUB_PAT": "pat-value"},
            "headers": {"X-Custom": "header-value"},
            "nostr_nsec": "nsec-value",
            "note": "use ghp_" + "a1" * 15,
            "message": "\x1b[2Jhello\x07 world",
        },
    )
    text = str(shown)
    assert "4/0AbCdEf" not in text
    assert "QUJDQUJD" not in text
    assert "k-123" not in text
    for hidden in ("pat-value", "header-value", "nsec-value", "ghp_a1"):
        assert hidden not in text
    assert "hello world" in text and "\\x1b" not in text and "\\x07" not in text


def test_remote_progress_text_does_not_carry_contents(shown):
    sentence = _trace.tool_action_sentence("probe", {"message": "private memo"})
    assert "private memo" not in sentence


def test_web_receives_the_patch_with_its_indentation(shown, monkeypatch):
    received: list[str] = []
    monkeypatch.setattr(core, "_is_web", True, raising=False)
    monkeypatch.setattr(
        _trace,
        "get_callbacks",
        lambda: SimpleNamespace(tool_trace=lambda _name, text: received.append(text)),
    )
    tools_pkg._emit_tool_trace("apply_patch", {"patch_text": PATCH})
    assert "\n-    return 1\n" in received[0]


def test_diff_lines_have_their_own_colours(monkeypatch):
    from uagent.cli_impl.console_view import _kind_style

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("UAGENT_NO_COLOR", raising=False)
    assert _kind_style("tool_diff_add") == "ansigreen"
    assert _kind_style("tool_diff_del") == "ansired"


def test_plain_text_given_to_the_secrets_tool_is_not_shown(shown):
    from uagent.tools import secrets_tool

    name = secrets_tool.TOOL_SPEC["function"]["name"]
    tools_pkg._emit_tool_trace(name, {"action": "encrypt", "text": "plain words"})
    assert "plain words" not in str(shown)


def test_url_credentials_in_a_patch_are_not_shown(shown):
    patch = (
        "--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n"
        "+  url = https://example.test/blob?sig=signed-value&code=oauth-code#fragment\n"
    )
    tools_pkg._emit_tool_trace("apply_patch", {"patch_text": patch})
    text = str(shown)
    assert "+  url = https://example.test/blob" in text
    for hidden in ("signed-value", "oauth-code", "#fragment"):
        assert hidden not in text


def test_hidden_values_stay_hidden_inside_nested_arguments(shown):
    tools_pkg._emit_tool_trace(
        "handle_mcp_v2",
        {
            "args": {
                "headers": {"X-Custom": "private-header-value"},
                "steps": [{"env": {"PAT": "private-env-value"}, "code": "oauth-1"}],
                "pin": 4321,
                "title": "visible title",
            }
        },
    )
    text = str(shown)
    assert "visible title" in text
    for hidden in ("private-header", "private-env", "oauth-1", "4321"):
        assert hidden not in text


@pytest.mark.parametrize("mode", ["0", "1"])
def test_classic_display_modes_send_no_source_to_web(shown, monkeypatch, mode):
    received: list[str] = []
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", mode)
    monkeypatch.setattr(core, "_is_web", True, raising=False)
    monkeypatch.setattr(
        _trace,
        "get_callbacks",
        lambda: SimpleNamespace(tool_trace=lambda _name, text: received.append(text)),
    )
    tools_pkg._emit_tool_trace("python_exec", {"code": "a = 1\nb = 2\n" * 200})
    assert len(received) == 1
    assert "\n" not in received[0] and len(received[0]) <= 400
