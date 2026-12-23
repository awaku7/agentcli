"""Explicit skill invocation as a user message (#665).

Design: docs/archive/SKILL_INVOCATION_MESSAGE_DESIGN.md (S1-S7, all option A).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS, is_tool_pinned
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.util_message import (
    SKILL_NOTE_KEY,
    SKILL_RECORD_KEY,
    build_skill_user_message,
    is_active_skill_user_message,
    skill_injection_mode,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("UAGENT_SKILL_INJECTION", raising=False)
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    yield
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    init_callbacks(ToolCallbacks())


def _write_skill(base: Path, name: str = "demo", allowed: str = "tool_a") -> Path:
    skill_dir = base / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\nallowed-tools: {allowed}\n---\nDo the thing.\n",
        encoding="utf-8",
    )
    return skill_dir


def _skills(monkeypatch, messages, skill_dir: Path, arg: str = "1"):
    """Run ``:skills <arg>`` with the selection/confirmation stubbed."""
    from uagent import tools as tools_pkg
    from uagent import util_cmd_session
    from uagent.tools import human_ask_tool, skills_list_tool

    init_callbacks(
        ToolCallbacks(rewrite_current_log_from_messages=lambda messages: "dummy.log")
    )
    monkeypatch.setattr(util_cmd_session, "_load_skill_tools", lambda: None)
    monkeypatch.setattr(tools_pkg, "handle_dynamic_command", lambda *a, **k: None)
    row = {"name": skill_dir.name, "path": str(skill_dir), "description": "d"}
    monkeypatch.setattr(skills_list_tool, "run_tool", lambda args: json.dumps([row]))
    asked: list[str] = []

    def _ask(args):
        asked.append(args["message"])
        return json.dumps({"user_reply": "y"})

    monkeypatch.setattr(human_ask_tool, "run_tool", _ask)
    core = SimpleNamespace(
        rewrite_current_log_from_messages=lambda messages: "dummy.log",
        responses_state={},
    )
    result = util_cmd_session._handle_cmd_skills(
        arg, messages, None, "dep", core=core, tr=lambda text: text
    )
    return result, asked


def _base_messages():
    return [
        {"role": "system", "content": "SYSTEM PROMPT"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]


# --- message shape (S1, S2) -----------------------------------------------------


def test_user_message_shape(tmp_path):
    skill_dir = _write_skill(tmp_path)
    message = build_skill_user_message(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {"allowed-tools": ["Read"]}, "body_markdown": "Body."},
        include_finish_skill=True,
    )
    assert message["role"] == "user"
    first, rest = message["content"].split("\n", 1)
    assert first == f"[Skill] demo ({skill_dir})"
    assert "Body." in rest
    assert "[Skill execution]" in rest and "finish_skill" in rest
    assert "[Skill files]" in rest
    assert "path=" not in first and "hooks_sha256" not in message["content"]
    record = message[SKILL_RECORD_KEY]
    assert record["name"] == "demo"
    assert record["path"] == str(skill_dir)
    assert record["allowed_tools"] == "Read"
    assert len(record["hooks_sha256"]) == 64
    assert isinstance(record["seq"], int) and record["seq"] > 0
    assert record["active"] is True
    assert is_active_skill_user_message(message)


@pytest.mark.parametrize(
    ("value", "mode"),
    [
        (None, "user"),
        ("", "user"),
        ("user", "user"),
        ("system", "system"),
        ("SYSTEM", "system"),
        ("bogus", "user"),
    ],
)
def test_injection_mode(monkeypatch, value, mode):
    if value is None:
        monkeypatch.delenv("UAGENT_SKILL_INJECTION", raising=False)
    else:
        monkeypatch.setenv("UAGENT_SKILL_INJECTION", value)
    assert skill_injection_mode() == mode


# --- :skills (S1, S6) -------------------------------------------------------------


def test_skills_appends_a_user_message_by_default(tmp_path, monkeypatch):
    from uagent import core as core_module

    cleared = []
    monkeypatch.setattr(
        core_module, "clear_responses_continuation", lambda: cleared.append(1)
    )
    skill_dir = _write_skill(tmp_path)
    messages = _base_messages()
    result, asked = _skills(monkeypatch, messages, skill_dir)

    assert result.run_llm is True
    assert asked[0].startswith("Run this skill and keep it active in this session?")
    assert messages[:3] == _base_messages()  # history before it untouched
    assert len(messages) == 4
    assert is_active_skill_user_message(messages[-1])
    assert not any(
        m["role"] == "system" and m["content"].startswith("[SKILL] ") for m in messages
    )
    assert cleared == []  # prefix unchanged: no continuation reset
    assert is_tool_pinned("tool_a")
    assert skill_history.active_skill_message_contents() == [messages[-1]["content"]]


def test_system_mode_keeps_the_old_insertion(tmp_path, monkeypatch):
    from uagent import core as core_module

    monkeypatch.setenv("UAGENT_SKILL_INJECTION", "system")
    cleared = []
    monkeypatch.setattr(
        core_module, "clear_responses_continuation", lambda: cleared.append(1)
    )
    skill_dir = _write_skill(tmp_path)
    messages = _base_messages()
    result, asked = _skills(monkeypatch, messages, skill_dir)

    assert result.run_llm is True
    assert asked[0].startswith("Run this skill as a system-level instruction")
    assert messages[1]["role"] == "system"
    assert messages[1]["content"].startswith("[SKILL] name=demo path=")
    assert not any(is_active_skill_user_message(m) for m in messages)
    assert cleared == [1]


def test_selecting_an_active_user_form_skill_again_is_a_duplicate(
    tmp_path, monkeypatch
):
    skill_dir = _write_skill(tmp_path)
    messages = _base_messages()
    _skills(monkeypatch, messages, skill_dir)
    result, asked = _skills(monkeypatch, messages, skill_dir)
    assert result.run_llm is False
    assert asked == []
    assert sum(is_active_skill_user_message(m) for m in messages) == 1


# --- finishing and clearing (S5) --------------------------------------------------


def test_skills_clear_marks_finished_and_appends_one_note(tmp_path, monkeypatch):
    skill_dir = _write_skill(tmp_path)
    messages = _base_messages()
    _skills(monkeypatch, messages, skill_dir)
    activation = messages[-1]

    _skills(monkeypatch, messages, skill_dir, arg="clear")
    assert activation in messages  # not deleted
    assert activation[SKILL_RECORD_KEY]["active"] is False
    note = messages[-1]
    assert note["role"] == "user" and note[SKILL_NOTE_KEY] is True
    assert "demo" in note["content"] and "[Skill finished]" in note["content"]
    assert not is_tool_pinned("tool_a")
    assert skill_history.active_skill_message_contents() == []


def test_skills_clear_removes_system_form_without_a_note(tmp_path, monkeypatch):
    messages = _base_messages() + [
        {"role": "system", "content": f"[SKILL] name=old path={tmp_path}\n\nbody"}
    ]
    _skills(monkeypatch, messages, _write_skill(tmp_path), arg="clear")
    assert messages == _base_messages()


def test_skills_active_lists_user_form_skills(tmp_path, monkeypatch, capsys):
    skill_dir = _write_skill(tmp_path)
    messages = _base_messages()
    _skills(monkeypatch, messages, skill_dir)
    capsys.readouterr()
    _skills(monkeypatch, messages, skill_dir, arg="active")
    out = capsys.readouterr().out
    assert f"name=demo path={skill_dir}" in out


def test_finish_skill_keeps_the_message_and_says_so_in_the_result(
    tmp_path, monkeypatch
):
    skill_dir = _write_skill(tmp_path)
    messages = _base_messages()
    _skills(monkeypatch, messages, skill_dir)
    before = len(messages)
    core = SimpleNamespace(rewrite_current_log_from_messages=lambda m: "x.log")
    finish = skill_history.make_finish_skill_handler(messages, core)
    payload = json.loads(finish("done", "demo"))

    assert payload["status"] == "ok"
    assert "The skill demo is finished" in payload["message"]
    assert len(messages) == before  # nothing inserted mid tool call
    assert messages[-1][SKILL_RECORD_KEY]["active"] is False
    assert not is_tool_pinned("tool_a")


# --- reading both forms (S7) ------------------------------------------------------


def test_reconcile_derives_a_user_form_activation(tmp_path):
    skill_dir = _write_skill(tmp_path)
    message = build_skill_user_message(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {"allowed-tools": "tool_a"}, "body_markdown": "B"},
    )
    active = skill_history.reconcile_active_skills_from_messages(
        _base_messages() + [message]
    )
    assert len(active) == 1
    assert is_tool_pinned("tool_a")
    assert skill_history.active_skill_message_contents() == [message["content"]]


def test_reconcile_ignores_a_finished_user_form_activation(tmp_path):
    skill_dir = _write_skill(tmp_path)
    message = build_skill_user_message(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {"allowed-tools": "tool_a"}, "body_markdown": "B"},
    )
    message[SKILL_RECORD_KEY]["active"] = False
    assert skill_history.reconcile_active_skills_from_messages([message]) == []
    assert not is_tool_pinned("tool_a")


def test_system_form_history_still_activates(tmp_path):
    skill_dir = _write_skill(tmp_path)
    active = skill_history.reconcile_active_skills_from_messages(
        [{"role": "system", "content": f"[SKILL] name=demo path={skill_dir}\n\nb"}]
    )
    assert len(active) == 1 and is_tool_pinned("tool_a")


def test_log_reload_keeps_the_record_and_providers_never_see_it(tmp_path):
    from uagent.core_impl.history import normalize_message_from_log
    from uagent.runtime.provider_context import project_messages_for_provider

    message = build_skill_user_message(
        skill={"name": "demo", "path": str(tmp_path)},
        doc={"frontmatter": {}, "body_markdown": "B"},
    )
    reloaded = normalize_message_from_log(json.loads(json.dumps(message)))
    assert reloaded[SKILL_RECORD_KEY] == message[SKILL_RECORD_KEY]
    note = normalize_message_from_log(
        {"role": "user", "content": "n", SKILL_NOTE_KEY: True}
    )
    assert note[SKILL_NOTE_KEY] is True
    projected = project_messages_for_provider(
        [reloaded, note], provider="openai", model="gpt-5"
    )
    assert all(SKILL_RECORD_KEY not in m and SKILL_NOTE_KEY not in m for m in projected)


# --- local shrink (S3) ------------------------------------------------------------


def _long_history(skill_message):
    history = [{"role": "system", "content": "SYSTEM PROMPT"}, skill_message]
    for i in range(30):
        history.append({"role": "user", "content": f"q{i}"})
        history.append({"role": "assistant", "content": f"a{i}"})
    return history


def test_shrink_keeps_an_active_skill_message(tmp_path):
    from uagent.core_impl.history import shrink_messages

    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(tmp_path)},
        doc={"frontmatter": {}, "body_markdown": "B"},
    )
    result = shrink_messages(_long_history(skill), keep_last=4)
    assert result[0]["content"] == "SYSTEM PROMPT"
    assert result[1] is skill
    assert [m["content"] for m in result[2:]] == ["q28", "a28", "q29", "a29"]


def test_shrink_drops_a_finished_skill_message(tmp_path):
    from uagent.core_impl.history import shrink_messages

    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(tmp_path)},
        doc={"frontmatter": {}, "body_markdown": "B"},
    )
    skill[SKILL_RECORD_KEY]["active"] = False
    result = shrink_messages(_long_history(skill), keep_last=4)
    assert skill not in result


def test_llm_compression_keeps_an_active_skill_after_the_summary(tmp_path, monkeypatch):
    from uagent.core_impl import history

    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(tmp_path)},
        doc={"frontmatter": {}, "body_markdown": "B"},
    )
    messages = _long_history(skill)
    summary = {"role": "system", "content": "Summary"}

    def _impl(client, depname, msgs, **kwargs):
        out = [msgs[0], summary] + msgs[-2:]
        if kwargs.get("return_outcome"):
            return history.HistoryCompressionOutcome(messages=out)
        return out

    monkeypatch.setattr(history, "_compress_history_with_llm_impl", _impl)
    result = history.compress_history_with_llm(None, "dep", messages)
    assert result[:3] == [messages[0], summary, skill]
    outcome = history.compress_history_with_llm(
        None, "dep", messages, return_outcome=True
    )
    assert outcome.messages[:3] == [messages[0], summary, skill]


# --- server compaction (S4) -------------------------------------------------------


def test_xai_resends_an_active_skill_after_the_item(tmp_path, monkeypatch):
    from uagent import llmcapa_util
    from uagent.providers import xai_compaction as xc

    skill_dir = _write_skill(tmp_path)
    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {"allowed-tools": "tool_a"}, "body_markdown": "B"},
    )
    history = [{"role": "system", "content": "SP"}, skill] + [
        {"role": r, "content": f"{r} {i} " + "x" * 300}
        for i in range(6)
        for r in ("user", "assistant")
    ]
    skill_history.reconcile_active_skills_from_messages(history)
    # The provider-bound copy no longer carries the record.
    bound = [
        {k: v for k, v in m.items() if not k.startswith("_uagent_")} for m in history
    ]

    monkeypatch.setenv("UAGENT_XAI_COMPACTION_MIN_TOKENS", "10")
    monkeypatch.setattr(xc, "_item_message", lambda block: ("ITEM", block["id"]))
    monkeypatch.setattr(
        llmcapa_util,
        "server_compaction_forms",
        lambda model, provider: frozenset({"on_demand"}),
    )
    monkeypatch.setattr(
        llmcapa_util, "long_context_threshold_tokens", lambda model, provider: None
    )

    class _Store:
        rows = {
            ("s1", "grok"): {
                "block": None,
                "prefix_sha256": "",
                "prefix_count": 0,
                "last_turn_at": 1.0,
            }
        }

        def get_server_compaction_state(self, sid, provider):
            return self.rows.get((sid, provider))

        def save_server_compaction_state(self, sid, provider, **row):
            self.rows[(sid, provider)] = row

    response = SimpleNamespace(id="cmp", encrypted_content="ENC", usage=None)
    client = SimpleNamespace(
        chat=SimpleNamespace(compact_context=lambda **kw: response)
    )
    core = SimpleNamespace(session_id="s1", session_store=_Store(), log_message=print)

    def _build(msgs):
        return None, [("msg", m["role"], m["content"][:12]) for m in msgs]

    turn = bound + [{"role": "user", "content": "new question"}]
    result = xc.prepare_xai_messages(
        turn,
        core=core,
        client=client,
        model="grok-4.7",
        build=_build,
        now=lambda: 10_000.0,
    )
    assert result.compaction_active
    assert result.messages == [
        ("msg", "system", "SP"),
        ("ITEM", "cmp"),
        ("msg", "user", skill["content"][:12]),
        ("msg", "user", "new question"),
    ]


def test_claude_resends_active_skill_messages_from_the_covered_prefix(tmp_path):
    from uagent.providers.llm_claude import _claude_active_skill_messages_in

    skill_dir = _write_skill(tmp_path)
    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {"allowed-tools": "tool_a"}, "body_markdown": "B"},
    )
    skill_history.reconcile_active_skills_from_messages([skill])
    covered = [
        {"role": "user", "content": [{"type": "text", "text": skill["content"]}]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "other"},
    ]
    assert _claude_active_skill_messages_in(covered) == [covered[0]]
    skill_history.clear_all_active_skills()
    assert _claude_active_skill_messages_in(covered) == []


def test_claude_finds_an_activation_merged_with_a_preceding_note(tmp_path):
    from uagent.providers.llm_claude import _claude_active_skill_messages_in

    skill_dir = _write_skill(tmp_path)
    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {"allowed-tools": "tool_a"}, "body_markdown": "B"},
    )
    skill_history.reconcile_active_skills_from_messages([skill])
    # ``:skills clear`` note + new activation: consecutive user messages
    # that the Anthropic conversion merges into one message.
    merged = {
        "role": "user",
        "content": [
            {"type": "text", "text": "[Skill finished] old. Stop following ..."},
            {"type": "text", "text": skill["content"]},
        ],
    }
    assert _claude_active_skill_messages_in([merged]) == [
        {"role": "user", "content": [{"type": "text", "text": skill["content"]}]}
    ]


def test_bounded_context_protects_an_active_skill_like_system(tmp_path):
    from uagent.runtime.active_context import _history_priority

    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(tmp_path)},
        doc={"frontmatter": {}, "body_markdown": "B"},
    )
    plain = {"role": "user", "content": "hello"}
    system = {"role": "system", "content": "SP"}
    total = 10
    assert _history_priority(skill, 1, total)[0] == 1
    assert (
        _history_priority(skill, 1, total)[:3]
        == _history_priority(system, 1, total)[:3]
    )
    assert _history_priority(plain, 1, total)[0] == 0
    skill[SKILL_RECORD_KEY]["active"] = False
    assert _history_priority(skill, 1, total)[0] == 0


def test_bounded_context_keeps_the_skill_text_while_trimming_history(tmp_path):
    from uagent.runtime.active_context import ActiveContextBuilder
    from uagent.runtime.context_budget import ContextBudget

    skill = build_skill_user_message(
        skill={"name": "demo", "path": str(tmp_path)},
        doc={"frontmatter": {}, "body_markdown": "SKILL BODY " * 20},
    )
    history = [{"role": "system", "content": "SP"}, skill] + [
        {"role": "user", "content": "chatter " * 200} for _ in range(6)
    ]
    budget = ContextBudget(total_chars=len(skill["content"]) + 3000)
    result = ActiveContextBuilder(budget=budget).build_message_context(history)
    contents = [m.get("content") for m in result.messages]
    assert skill["content"] in contents  # untouched
    assert any(c != "chatter " * 200 for c in contents[2:])  # history trimmed


# --- translations -------------------------------------------------------------------


def test_new_strings_are_translated():
    import gettext

    root = Path(__file__).resolve().parents[1] / "src" / "uagent"
    confirm = (
        "Run this skill and keep it active in this session?\n\n"
        "Name: %(name)s\n"
        "Path: %(path)s\n\n"
        "Proceed? Enter y to run, or c to cancel."
    )
    note = (
        "[Skill finished] %(names)s. Stop following the instructions of these skills."
    )
    locales = sorted(
        p.name
        for p in (root / "locales").iterdir()
        if (p / "LC_MESSAGES" / "uag.mo").exists()
    )
    assert len(locales) >= 38
    for lang in locales:
        catalog = gettext.translation("uag", str(root / "locales"), [lang])
        for msgid, field in ((confirm, "%(path)s"), (note, "%(names)s")):
            text = catalog.gettext(msgid)
            assert field in text, lang
            if lang != "en":
                assert text != msgid, lang
    data = json.loads((root / "tools" / "skill_history.json").read_text("utf-8"))
    for lang, entries in data.items():
        assert "{names}" in entries["skill.finished_note"], lang
