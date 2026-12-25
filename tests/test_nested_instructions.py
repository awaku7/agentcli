"""Instruction files that come with the file a tool uses."""

from __future__ import annotations

import copy
import json
import os
from types import SimpleNamespace

import pytest

from uagent.core import normalize_message_from_log
from uagent.llm_flow_helpers import _execute_tool_calls
from uagent.runtime import nested_instructions as nested
from uagent.runtime import runtime_instructions as ri
from uagent.runtime.instruction_files import matches_paths
from uagent.runtime.provider_context import project_messages_for_provider


@pytest.fixture(autouse=True)
def repo(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    for name in (
        "UAGENT_STATE_DIR",
        "UAGENT_EMBEDDED",
        "UAGENT_LOAD_INSTRUCTIONS",
        "UAGENT_INSTRUCTION_FILES",
        "UAGENT_INSTRUCTION_EXCLUDES",
        "UAGENT_INSTRUCTIONS_SKIP_PROMPT",
        "UAGENT_NON_INTERACTIVE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ri, "_loaded_paths", set())
    path = tmp_path / "repo"
    write(path / "AGENTS.md", "ROOT")
    write(path / "api" / "AGENTS.md", "API")
    write(path / "api" / "v1" / "AGENTS.local.md", "V1")
    write(path / "api" / "v1" / "a.py", "code")
    write(path / "web" / "CLAUDE.md", "WEB")
    write(path / "web" / "a.ts", "code")
    monkeypatch.chdir(path)
    return path


def write(path, text) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def given(name, args, messages=()) -> list[str]:
    added = nested.instructions_for_call(name, args, list(messages))
    return [
        os.path.relpath(path).replace(os.sep, "/")
        for path in (added or {"files": []})["files"]
    ]


def test_folders_between_the_working_directory_and_the_file(repo) -> None:
    added = nested.instructions_for_call("read_file", {"filename": "api/v1/a.py"}, [])
    assert added is not None
    text = added["text"]
    assert f"# Instruction files for {repo / 'api' / 'v1' / 'a.py'}" in text
    assert text.index("API") < text.index("V1")
    assert "ROOT" not in text
    assert "closest to the file wins, whichever was given first" in text
    assert f"Contents of {repo / 'api' / 'AGENTS.md'} (project instructions" in text
    # A folder without AGENTS.md brings its CLAUDE.md.
    assert given("read_file", {"filename": "web/a.ts"}) == ["web/CLAUDE.md"]
    assert given("read_file", {"filename": "AGENTS.md"}) == []
    # Reading the file itself shows its text already.
    assert given("read_file", {"filename": "api/AGENTS.md"}) == []


UNIFIED = "--- {0}\n+++ {1}\n@@ -1 +1 @@\n-code\n+new\n"
UPDATE = "*** Begin Patch\n*** Update File: {0}\n@@\n-code\n+new\n*** End Patch\n"


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("create_file", {"filename": "web/a.ts"}),
        ("replace_in_file", {"path": "web/a.ts"}),
        ("file_grep", {"path": "web/a.ts"}),
        ("apply_patch", {"patch_text": UNIFIED.format("a/web/a.ts", "b/web/a.ts")}),
        ("apply_patch", {"patch_text": UPDATE.format("web/a.ts")}),
        (
            "apply_patch",
            {"patch_text": UNIFIED.format("x/web/a.ts", "x/web/a.ts"), "strip": 1},
        ),
        ("bash_exec", {"command": "cat web/a.ts"}),
        ("bash_exec", {"command": "sed -n 1,5p web/a.ts"}),
        ("cmd_exec_json", {"command": "head a.ts", "cwd": "web"}),
    ],
)
def test_the_ways_to_use_a_file(name, args) -> None:
    assert given(name, args) == ["web/CLAUDE.md"]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("bash_exec", {"command": "sed -i s/a/b/ web/a.ts"}),
        ("bash_exec", {"command": "cat web/a.ts | wc"}),
        ("bash_exec", {"command": "ls web"}),
        ("file_grep", {"path": "web"}),
        ("read_file", {"filename": "web/missing.ts"}),
        ("web_search", {"path": "web/a.ts"}),
        # This patch format has no a/ and b/ prefixes: the file is b/web/a.ts.
        ("apply_patch", {"patch_text": UPDATE.format("b/web/a.ts")}),
        ("apply_patch", {"patch_text": "*** Begin Patch\n"}),
    ],
)
def test_what_does_not_count_as_using_a_file(name, args) -> None:
    assert given(name, args) == []


def test_rules_for_matching_files(repo, tmp_path) -> None:
    rule = '---\npaths: "{0}"\n---\n{1}'
    write(repo / ".uag" / "rules" / "ts.md", rule.format("web/**/*.{ts,tsx}", "TS"))
    write(repo / ".uag" / "rules" / "py.md", rule.format("*.py", "PY"))
    write(repo / ".uag" / "rules" / "all.md", "ALWAYS")
    write(repo / "web" / ".uag" / "rules" / "a.md", rule.format("/a.ts", "NESTED"))
    write(tmp_path / "home" / ".uag" / "rules" / "me.md", rule.format("*.ts", "MINE"))
    added = nested.instructions_for_call("read_file", {"filename": "web/a.ts"}, [])
    assert added is not None
    order = [added["text"].index(word) for word in ("MINE", "TS", "WEB", "NESTED")]
    assert order == sorted(order)
    assert "PY" not in added["text"] and "ALWAYS" not in added["text"]
    assert "for files matching web/**/*.{ts,tsx}" in added["text"]


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("*.md", "a/b.md", True),
        ("/*.md", "a/b.md", False),
        ("/*.md", "b.md", True),
        ("src/*.py", "src/a.py", True),
        ("src/*.py", "src/a/b.py", False),
        ("src/**", "src/a/b.py", True),
        ("src/", "src/a/b.py", True),
        ("**/*.py", "a.py", True),
        ("a[0-9].py", "a1.py", True),
        ("a[!0-9].py", "a1.py", False),
        ("a[.py", "a[.py", True),
        ("{a,b}/{c,d}.py", "b/c.py", True),
        ("../*.py", "a.py", False),
    ],
)
def test_path_patterns(tmp_path, pattern, path, expected) -> None:
    assert matches_paths(str(tmp_path / path), [pattern], str(tmp_path)) is expected


def test_brace_groups_do_not_explode(tmp_path) -> None:
    pattern = "{a,b,c,d}" * 12 + ".py"
    assert not matches_paths(str(tmp_path / ("a" * 12 + ".py")), [pattern], tmp_path)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("UAGENT_LOAD_INSTRUCTIONS", "0"),
        ("UAGENT_NON_INTERACTIVE", "1"),
        ("UAGENT_INSTRUCTIONS_SKIP_PROMPT", "0"),
    ],
)
def test_nothing_is_added_where_loading_is_off_or_asked(
    monkeypatch, name, value
) -> None:
    monkeypatch.setenv(name, value)
    assert given("read_file", {"filename": "web/a.ts"}) == []


def test_a_large_file_is_cut_with_a_note(repo) -> None:
    write(repo / "web" / "CLAUDE.md", "x" * 40_100)
    added = nested.instructions_for_call("read_file", {"filename": "web/a.ts"}, [])
    assert added is not None
    assert "x" * 40_000 in added["text"] and "x" * 40_001 not in added["text"]
    assert f"Read {repo / 'web' / 'CLAUDE.md'} for the rest" in added["text"]


class _Cache:
    def record_file_access(self, filename):
        pass


def _call(monkeypatch, messages, result='{"ok": true}', **core):
    helpers = "uagent.llm_flow_helpers.tools."
    monkeypatch.setattr(helpers + "is_parallel_safe", lambda *_a: False)
    monkeypatch.setattr(helpers + "run_tool", lambda *_a, **_k: result)
    logged: list[dict] = []
    _execute_tool_calls(
        tool_calls_list=[
            {
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"filename": "web/a.ts"}),
                },
            }
        ],
        messages=messages,
        core=SimpleNamespace(
            show_tool_output=False,
            set_status=lambda *_a: None,
            log_message=logged.append,
            **core,
        ),
        cache_mgr=_Cache(),
    )
    return logged


def test_the_model_gets_them_after_the_result_and_once(monkeypatch) -> None:
    messages: list[dict] = []
    _call(monkeypatch, messages)
    # The stored result is still what the tool returned.
    assert json.loads(messages[0]["content"])["ok"] is True

    (sent,) = project_messages_for_provider(messages, provider="openai")
    assert sent["content"].startswith(messages[0]["content"])
    assert sent["content"].count("WEB") == 1
    assert nested.INSTRUCTIONS_KEY not in sent

    _call(monkeypatch, messages)
    assert nested.INSTRUCTIONS_KEY not in messages[1]
    # Also after the conversation was stored and read back.
    restored = normalize_message_from_log(json.loads(json.dumps(messages[0])))
    assert given("read_file", {"filename": "web/a.ts"}, [restored]) == []
    # Once compaction dropped that result, they come again.
    del messages[0]
    _call(monkeypatch, messages)
    assert "WEB" in messages[1][nested.INSTRUCTIONS_KEY]["text"]


def test_a_refused_call_adds_nothing(monkeypatch) -> None:
    messages: list[dict] = []
    _call(monkeypatch, messages, "[tool policy] execution denied: no")
    assert nested.INSTRUCTIONS_KEY not in messages[0]


def test_the_user_sees_which_files_were_added(monkeypatch) -> None:
    from uagent.i18n import set_thread_lang

    set_thread_lang("ja")
    try:
        logged = _call(monkeypatch, [], _is_web=True)
    finally:
        set_thread_lang(None)
    (shown,) = [
        m["content"]
        for m in logged
        if m.get("_uagent_ui_only") and "CLAUDE.md" in str(m["content"])
    ]
    assert os.path.join("web", "CLAUDE.md") in shown and "読み込みます" in shown


def test_files_given_at_startup_are_not_given_again(repo) -> None:
    contents = ri.load_project_instruction_files(
        workdir=str(repo / "web"), skip_prompt=True
    )
    messages = [{"role": "system", "content": text} for text in contents]
    monkey_file = {"filename": "web/a.ts"}
    write(repo / "web" / "AGENTS.md", "NEW")
    assert given("read_file", monkey_file, messages) == ["web/AGENTS.md"]
    (repo / "web" / "AGENTS.md").unlink()
    write(repo / "AGENTS.md", "")
    (repo / "AGENTS.md").unlink()
    contents = ri.load_project_instruction_files(
        workdir=str(repo / "web"), skip_prompt=True
    )
    messages = [{"role": "system", "content": text} for text in contents]
    assert given("read_file", monkey_file, messages) == []


def test_reload_puts_new_and_changed_files_in_order(repo) -> None:
    messages = [
        {"role": "system", "content": "BASE"},
        *(
            {"role": "system", "content": text}
            for text in ri.load_project_instruction_files(skip_prompt=True)
        ),
        {"role": "system", "content": "SKILLS"},
        {"role": "user", "content": "hi"},
    ]
    before = list(messages)
    assert ri.reload_instruction_files(messages) is None
    assert messages == before

    write(repo / "AGENTS.local.md", "LOCAL")
    write(repo / "AGENTS.md", "CHANGED")
    assert ri.reload_instruction_files(messages) == 2
    texts = [m["content"] for m in messages]
    assert texts[0] == "BASE" and texts[3:] == ["SKILLS", "hi"]
    assert "CHANGED" in texts[1] and texts[1].startswith("# Instruction files")
    assert "LOCAL" in texts[2]

    (repo / "AGENTS.local.md").unlink()
    assert ri.reload_instruction_files(messages) == 0
    assert "LOCAL" not in str(messages)


def test_reload_saves_the_conversation_again(repo, monkeypatch) -> None:
    from uagent import util_cmd_session
    from uagent.util_cmd_files import _handle_cmd_reload

    monkeypatch.setattr(
        util_cmd_session, "get_callbacks", lambda: SimpleNamespace(), raising=True
    )
    saved: list[str] = []
    core = SimpleNamespace(
        rewrite_current_log_from_messages=lambda m: saved.append(str(m)),
        clear_responses_continuation=lambda: saved.append("continuation cleared"),
    )
    messages = [
        {"role": "system", "content": text}
        for text in ri.load_project_instruction_files(skip_prompt=True)
    ]
    _handle_cmd_reload("", messages, core=core, tr=str)
    assert saved == []
    # Also when the last file is gone.
    (repo / "AGENTS.md").unlink()
    _handle_cmd_reload("", messages, core=core, tr=str)
    assert saved == ["[]", "continuation cleared"]


@pytest.mark.parametrize("provider", ["openai", "openrouter", "deepseek"])
def test_a_long_result_does_not_push_the_instructions_out(
    monkeypatch, provider
) -> None:
    from uagent.providers.llm_openai_responses import build_responses_request

    monkeypatch.setenv("UAGENT_TOOL_RESULT_MAX_CHARS", "2000")
    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "read_file",
            "content": "r" * 5000,
            nested.INSTRUCTIONS_KEY: {"files": ["x"], "text": "i" * 5000},
        },
    ]
    projected = project_messages_for_provider(
        messages, provider=provider, use_responses_api=True
    )
    # Later steps copy the messages before the adapter sees them.
    request = build_responses_request(
        copy.deepcopy(projected), send_tools_this_round=False, provider=provider
    )
    assert "i" * 5000 in str(request)
    assert "r" * 2001 not in str(request)


def test_reload_also_refreshes_what_tool_calls_added(repo, monkeypatch) -> None:
    write(repo / "web" / "CLAUDE.local.md", "PRIVATE")
    messages: list[dict] = []
    _call(monkeypatch, messages)
    before = copy.deepcopy(messages)
    assert nested.refresh_added_instructions(messages) is None
    assert messages == before

    # The working directory may have changed since.
    monkeypatch.chdir(repo / "api")
    write(repo / "web" / "CLAUDE.md", "EDITED")
    assert nested.refresh_added_instructions(messages) == 1
    text = messages[0][nested.INSTRUCTIONS_KEY]["text"]
    assert "EDITED" in text and "PRIVATE" in text and "WEB" not in text

    (repo / "web" / "CLAUDE.md").unlink()
    assert nested.refresh_added_instructions(messages) == 0
    assert "EDITED" not in str(messages)
    (repo / "web" / "CLAUDE.local.md").unlink()
    nested.refresh_added_instructions(messages)
    assert nested.INSTRUCTIONS_KEY not in messages[0]


def _with_instructions(content: str, text: str) -> dict:
    return {
        "role": "tool",
        "tool_call_id": "c",
        "content": content,
        nested.INSTRUCTIONS_KEY: {"files": ["x"], "text": text},
    }


def test_context_limits_count_the_instructions() -> None:
    from uagent.runtime.active_context import ActiveContextBuilder
    from uagent.runtime.context_budget import ContextBudget

    messages = [
        {"role": "system", "content": "s" * 100},
        _with_instructions("r" * 1000, "i" * 1000),
    ]
    context = ActiveContextBuilder(
        budget=ContextBudget(total_chars=1500)
    ).build_message_context(messages)
    assert context.report.raw_chars == 2100
    assert context.report.active_chars <= 1500
    # The result gives way first, and the system prompt last.
    system, tool = context.messages
    assert system["content"] == "s" * 100
    assert len(tool["content"]) < 1000
    assert tool[nested.INSTRUCTIONS_KEY]["text"] == "i" * 1000
    # The conversation itself is untouched.
    assert messages[1]["content"] == "r" * 1000

    context = ActiveContextBuilder(
        budget=ContextBudget(total_chars=600)
    ).build_message_context(messages)
    assert context.report.active_chars <= 600


def test_an_evicted_result_takes_its_instructions_along() -> None:
    from uagent.llm_turn_context import _apply_context_budget
    from uagent.runtime.context_policy import ContextPolicy

    policy = SimpleNamespace(
        budget_enabled=True, budget_unlimited=False, budget_chars=1000
    )
    assert hasattr(ContextPolicy.from_environment(), "budget_chars")
    messages = [_with_instructions("ok", "i" * 2000), _with_instructions("ok", "n")]
    assert _apply_context_budget(messages, SimpleNamespace(context_policy=policy))
    assert nested.INSTRUCTIONS_KEY not in messages[0]
    assert nested.INSTRUCTIONS_KEY in messages[1]
