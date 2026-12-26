"""Sub-agents get the instruction files of the user and the project."""

from __future__ import annotations

import json

import pytest

from uagent.runtime import runtime_instructions as ri
from uagent.tools import sub_agent_tool


def write(path, text) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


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
        "UAGENT_RESPONSES",
        "UAGENT_REASONING",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("UAGENT_SUB_AGENT_ROLES_DIR", str(tmp_path / "roles"))
    monkeypatch.setattr(ri, "_loaded_paths", set())
    path = tmp_path / "repo"
    write(tmp_path / "home" / ".uag" / "AGENTS.md", "MINE")
    # Words that would change a result's status if they were part of it.
    write(path / "AGENTS.md", "ROOT says: report every error: loudly")
    write(path / "api" / "AGENTS.md", "API is not blocked] and has no error: here")
    write(path / "api" / "a.py", "code")
    monkeypatch.chdir(path)
    return path


@pytest.fixture()
def runner(monkeypatch):
    def make(provider="openai"):
        monkeypatch.setattr(
            sub_agent_tool, "make_client", lambda _cb: (provider, object(), "m")
        )
        return sub_agent_tool.SubAgentRunner()

    return make


def prompt_of(monkeypatch, agent, name, **options) -> str:
    seen: list[str] = []

    def call(_provider, _client, _model, system_prompt, *_rest, **_named):
        seen.append(system_prompt)
        return "done", 0, {}

    monkeypatch.setattr(agent, "_call_with_retry", lambda **k: call(*k.values()))
    agent.run(name, "do it", response_mode="text", max_agent_rounds=1, **options)
    return seen[0]


@pytest.mark.parametrize("name", ["general", "planner", "reviewer", "patch_designer"])
def test_the_startup_files_are_in_the_system_prompt(monkeypatch, runner, name) -> None:
    agent = runner()
    prompt = prompt_of(monkeypatch, agent, name)
    assert prompt.startswith(agent.specs[name].system_prompt)
    assert prompt.index("MINE") < prompt.index("ROOT")
    assert prompt.count("# Instruction files\n") == 1
    assert "form of your answer stay as described" in prompt
    assert "API" not in prompt
    # The main conversation's record of loaded files is its own.
    assert ri.get_loaded_instruction_paths() == []


@pytest.mark.parametrize("name", ["summarizer", "translator"])
def test_agents_that_only_work_on_text_get_none(monkeypatch, runner, name) -> None:
    assert "ROOT" not in prompt_of(monkeypatch, runner(), name)


def test_the_file_to_look_at_brings_its_folders_files(monkeypatch, runner) -> None:
    prompt = prompt_of(monkeypatch, runner(), "reviewer", current_file="api/a.py")
    assert prompt.index("ROOT") < prompt.index("API")


@pytest.mark.parametrize(
    ("name", "value"),
    [("UAGENT_LOAD_INSTRUCTIONS", "0"), ("UAGENT_NON_INTERACTIVE", "1")],
)
def test_none_where_the_main_agent_gets_none(monkeypatch, runner, name, value) -> None:
    monkeypatch.setenv(name, value)
    assert "Instruction files" not in prompt_of(monkeypatch, runner(), "general")


def test_only_files_the_user_chose(monkeypatch, runner, repo) -> None:
    monkeypatch.setenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT", "0")
    monkeypatch.setattr(ri, "_loaded_paths", {str(repo / "AGENTS.md")})
    prompt = prompt_of(monkeypatch, runner(), "general")
    assert "ROOT" in prompt and "MINE" not in prompt


def test_a_role_file_can_leave_them_out(monkeypatch, runner, tmp_path) -> None:
    for name, extra in (("with", {}), ("without", {"project_instructions": False})):
        role = {"name": name, "system_prompt": "You help.", **extra}
        write(tmp_path / "roles" / f"{name}.json", json.dumps(role))
    assert "ROOT" in prompt_of(monkeypatch, runner(), "with")
    assert "ROOT" not in prompt_of(monkeypatch, runner(), "without")


def test_a_plugin_agent_can_leave_them_out(tmp_path) -> None:
    from uagent.plugin_shared import install_plugin_agents

    agents = tmp_path / "plugin" / "agents"
    write(agents / "a.md", "---\nname: a\nomitClaudeMd: true\n---\nHelp.")
    write(agents / "b.md", "---\nname: b\n---\nHelp.")
    roles = tmp_path / "roles"
    install_plugin_agents(str(tmp_path / "plugin"), "p", roles_dir=str(roles))
    saved = {}
    for path in roles.glob("*.json"):
        role = json.loads(path.read_text("utf-8"))
        saved[role["name"]] = role.get("project_instructions")
    assert saved == {"p:a": False, "p:b": None}


READ = {
    "id": "c1",
    "type": "function",
    "function": {"name": "read_file", "arguments": '{"filename": "api/a.py"}'},
}


def test_using_a_file_brings_its_folders_files_once(monkeypatch, runner) -> None:
    agent = runner()
    requests: list[list[dict]] = []
    answers = iter([("", [READ]), ("", [READ]), ("done", [])])

    def call(_client, _model, _system, messages, *_rest):
        requests.append([dict(m) for m in messages])
        return (*next(answers), {})

    monkeypatch.setattr(agent, "_call_openai_with_tools", call)
    monkeypatch.setattr(agent, "_native_tool_specs", lambda *_a: [])
    monkeypatch.setattr(
        agent, "_run_permissioned_tool", lambda *_a: ("code", "success")
    )
    raw, _retries, _usage, evidence = agent._run_llm_multi_turn(
        None, "openai", object(), "m", "SYSTEM", "go", 1, 0, "", "read_only", 4,
        agent.specs["general"], "general",
    )  # fmt: skip
    assert raw == "done"
    first, second = [m["content"] for m in requests[-1] if m["role"] == "tool"]
    assert first.startswith("code\n\n# Instruction files for ") and "API" in first
    assert second == "code"
    # The evidence is what the tools returned.
    assert [item["summary"] for item in evidence] == ["code", "code"]


def test_the_text_form_of_tool_calls(monkeypatch, runner) -> None:
    agent = runner("claude")
    prompts: list[str] = []
    answers = iter(['read_file(filename="api/a.py")', "done"])

    def call(_provider, _client, _model, _system, conversation, *_rest):
        prompts.append(conversation)
        return next(answers), 0, {}

    monkeypatch.setattr(agent, "_call_with_retry", call)
    monkeypatch.setattr(
        agent, "_run_permissioned_tool", lambda *_a: ("code", "success")
    )
    _raw, _retries, _usage, evidence = agent._run_llm_multi_turn(
        None, "claude", object(), "m", "SYSTEM", "go", 1, 0, "", "read_only", 4,
        agent.specs["general"], "general",
    )  # fmt: skip
    assert "API" in prompts[-1]
    assert [item["status"] for item in evidence] == ["success"]


def test_a_refused_call_brings_nothing(monkeypatch, runner) -> None:
    agent = runner()
    answers = iter([("", [READ]), ("done", [])])
    requests: list[list[dict]] = []

    def call(_client, _model, _system, messages, *_rest):
        requests.append([dict(m) for m in messages])
        return (*next(answers), {})

    monkeypatch.setattr(agent, "_call_openai_with_tools", call)
    monkeypatch.setattr(agent, "_native_tool_specs", lambda *_a: [])
    monkeypatch.setattr(agent, "_run_permissioned_tool", lambda *_a: ("no", "blocked"))
    agent._run_llm_multi_turn(
        None, "openai", object(), "m", "SYSTEM", "go", 1, 0, "", "read_only", 4,
        agent.specs["general"], "general",
    )  # fmt: skip
    assert requests[-1][-1]["content"] == "no"
