"""Agent Skills client-guide behaviour: discovery, trust, catalog, loading."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


def _write_skill(root: Path, dirname: str, frontmatter: str, body: str = "Body\n"):
    skill_dir = root / dirname
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{frontmatter}---\n\n{body}", encoding="utf-8"
    )
    return skill_dir


@pytest.fixture(autouse=True)
def _no_global_tool_loading(request, monkeypatch) -> None:
    """Keep the global tool registry untouched by catalog tests.

    Sending a catalog loads skills_load / skills_read_file; tests that are
    not about that must not leave those tools loaded for later tests.
    """
    if request.node.get_closest_marker("loads_tools"):
        return
    from uagent.runtime import skills_catalog

    monkeypatch.setattr(skills_catalog, "ensure_skill_tools", lambda: [])


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    """An empty home directory, so user skill roots start empty."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.delenv("UAGENT_SKILLS_DIRS", raising=False)
    return h


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    p = tmp_path / "project"
    p.mkdir()
    return p


def _resolved(paths):
    return [os.path.realpath(p) for p in paths]


# --- discovery roots ------------------------------------------------------


def test_agents_skills_roots_are_searched(home: Path, project: Path) -> None:
    from uagent.tools.agent_skills_shared import get_skill_roots, trust_project

    trust_project(str(project))
    roots = get_skill_roots(str(project))
    by_path = {os.path.realpath(r.path): r.scope for r in roots}

    assert by_path[os.path.realpath(project / ".agents" / "skills")] == "project"
    assert by_path[os.path.realpath(home / ".agents" / "skills")] == "user"


def test_project_roots_come_before_user_roots(home: Path, project: Path) -> None:
    from uagent.tools.agent_skills_shared import get_skill_roots, trust_project

    trust_project(str(project))
    scopes = [r.scope for r in get_skill_roots(str(project))]
    assert scopes.index("project") < scopes.index("user")
    assert scopes == sorted(scopes, key=["configured", "project", "user"].index)


def test_untrusted_project_roots_are_left_out(home: Path, project: Path) -> None:
    from uagent.tools.agent_skills_shared import (
        get_default_skill_roots,
        untrusted_project_skill_roots,
    )

    (project / ".agents" / "skills").mkdir(parents=True)
    roots = _resolved(get_default_skill_roots(str(project)))
    assert os.path.realpath(project / ".agents" / "skills") not in roots
    assert _resolved(untrusted_project_skill_roots(str(project))) == [
        os.path.realpath(project / ".agents" / "skills")
    ]

    with_untrusted = _resolved(
        get_default_skill_roots(str(project), include_untrusted=True)
    )
    assert os.path.realpath(project / ".agents" / "skills") in with_untrusted


def test_trust_covers_subdirectories_and_untrust(home: Path, project: Path) -> None:
    from uagent.tools.agent_skills_shared import (
        is_project_trusted,
        load_trusted_projects,
        trust_project,
        untrust_project,
    )

    sub = project / "pkg"
    sub.mkdir()
    assert not is_project_trusted(str(project))

    path, added = trust_project(str(project))
    assert added and os.path.realpath(path) == os.path.realpath(project)
    assert trust_project(str(project))[1] is False
    assert is_project_trusted(str(sub))
    assert len(load_trusted_projects()) == 1

    assert untrust_project(str(project))[1] is True
    assert not is_project_trusted(str(sub))
    assert untrust_project(str(project))[1] is False


def test_home_directory_counts_as_trusted(home: Path) -> None:
    from uagent.tools.agent_skills_shared import is_project_trusted

    assert is_project_trusted(str(home))


# --- scanning -------------------------------------------------------------


def test_scan_is_depth_bounded_and_skips_vcs(tmp_path: Path) -> None:
    from uagent.tools.agent_skills_shared import iter_skill_dirs

    root = tmp_path / "root"
    _write_skill(root, "a", "name: a\ndescription: d\n")
    _write_skill(root / "x" / "y", "b", "name: b\ndescription: d\n")
    _write_skill(root / ".git", "hidden", "name: hidden\ndescription: d\n")
    _write_skill(root / "node_modules", "dep", "name: dep\ndescription: d\n")

    found = {Path(p).name for p in iter_skill_dirs(str(root))}
    assert found == {"a", "b"}

    shallow = {Path(p).name for p in iter_skill_dirs(str(root), max_depth=1)}
    assert shallow == {"a"}


# --- lenient loading ------------------------------------------------------


def test_lenient_parse_quotes_values_with_colons() -> None:
    from uagent.tools.agent_skills_shared import parse_frontmatter_yaml

    text = "name: pdf\ndescription: Use when: the user has a PDF\n"
    with pytest.raises(ValueError):
        parse_frontmatter_yaml(text)
    fm = parse_frontmatter_yaml(text, lenient=True)
    assert fm == {"name": "pdf", "description": "Use when: the user has a PDF"}


def test_skills_load_is_lenient_and_lists_resources(tmp_path: Path) -> None:
    from uagent.tools.skills_load_tool import run_tool

    skill_dir = _write_skill(
        tmp_path, "pdf", "name: pdf\ndescription: Use when: PDFs\n", "Run it.\n"
    )
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "extract.py").write_text("print(1)\n", encoding="utf-8")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "REF.md").write_text("ref\n", encoding="utf-8")

    out = json.loads(run_tool({"skill_dir": str(skill_dir)}))
    data = out.get("d", out)
    assert data["frontmatter"]["description"] == "Use when: PDFs"
    assert data["resources"] == ["references/REF.md", "scripts/extract.py"]
    assert "resources_truncated" not in data


def test_resource_listing_is_capped(tmp_path: Path) -> None:
    from uagent.tools.agent_skills_shared import list_skill_resources

    skill_dir = _write_skill(tmp_path, "many", "name: many\ndescription: d\n")
    for i in range(5):
        (skill_dir / f"f{i}.txt").write_text("x", encoding="utf-8")

    files, truncated = list_skill_resources(str(skill_dir), limit=3)
    assert files == ["f0.txt", "f1.txt", "f2.txt"]
    assert truncated is True


def test_validation_stays_strict_for_malformed_yaml(tmp_path: Path) -> None:
    from uagent.tools.skills_validate_tool import run_tool

    skill_dir = _write_skill(tmp_path, "pdf", "name: pdf\ndescription: a: b\n")
    out = json.loads(run_tool({"skill_dir": str(skill_dir)}))
    data = out.get("d", out)
    assert data.get("ok") is False or out.get("ok") is False


# --- skills_list ----------------------------------------------------------


def test_skills_list_marks_shadowed_skills(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent.tools.agent_skills_shared import trust_project
    from uagent.tools.skills_list_tool import run_tool

    proj_skill = _write_skill(
        project / ".agents" / "skills", "dup", "name: dup\ndescription: project\n"
    )
    _write_skill(home / ".agents" / "skills", "dup", "name: dup\ndescription: user\n")
    trust_project(str(project))
    monkeypatch.chdir(project)

    out = json.loads(run_tool({}))
    rows = [r for r in out["d"]["skills"] if r["name"] == "dup"]
    assert len(rows) == 2
    winner = next(r for r in rows if "shadowed_by" not in r)
    loser = next(r for r in rows if "shadowed_by" in r)
    assert winner["scope"] == "project"
    assert loser["scope"] == "user"
    assert os.path.realpath(loser["shadowed_by"]) == os.path.realpath(
        proj_skill / "SKILL.md"
    )


# --- catalog --------------------------------------------------------------


def test_catalog_lists_name_description_location(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    skill_dir = _write_skill(
        home / ".agents" / "skills",
        "pdf-tools",
        "name: pdf-tools\ndescription: PDF <x>\n",
    )

    msg = skills_catalog.build_catalog_message(str(project))
    assert msg is not None and msg["role"] == "system"
    content = msg["content"]
    assert content.startswith("[SKILL CATALOG]")
    assert "<name>pdf-tools</name>" in content
    assert "<description>PDF &lt;x&gt;</description>" in content
    assert f"<location>{os.path.abspath(skill_dir / 'SKILL.md')}</location>" in content
    assert skills_catalog.is_catalog_message(msg)


def test_catalog_omitted_when_disabled_or_empty(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    assert skills_catalog.build_catalog_message(str(project)) is None

    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")
    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "0")
    assert skills_catalog.build_catalog_message(str(project)) is None

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    assert (
        skills_catalog.build_catalog_message(str(project), tools_enabled=False) is None
    )


def test_catalog_follows_the_resolved_tool_setting(
    home: Path, project: Path, monkeypatch
) -> None:
    """--use-tool / --no-use-tool win over UAGENT_USE_TOOL (core.tools_enabled)."""
    from uagent import core as core_module
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")

    monkeypatch.setenv("UAGENT_USE_TOOL", "0")
    monkeypatch.setattr(core_module, "tools_enabled", True, raising=False)
    assert skills_catalog.build_catalog_message(str(project)) is not None

    monkeypatch.delenv("UAGENT_USE_TOOL", raising=False)
    monkeypatch.setattr(core_module, "tools_enabled", False, raising=False)
    assert skills_catalog.build_catalog_message(str(project)) is None


def test_catalog_lenient_rules(home: Path, project: Path, monkeypatch) -> None:
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    root = home / ".agents" / "skills"
    _write_skill(root, "mismatch", "name: other-name\ndescription: kept\n")
    _write_skill(root, "nodesc", "name: nodesc\n")
    _write_skill(root, "colon", "name: colon\ndescription: Use when: needed\n")
    _write_skill(root, "broken", "name: [unclosed\ndescription: x\n")

    entries = {e.name: e for e in skills_catalog.collect_catalog_entries(str(project))}
    assert set(entries) == {"other-name", "colon"}
    assert entries["colon"].description == "Use when: needed"


def test_catalog_project_overrides_user_and_hides_untrusted(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent.runtime import skills_catalog
    from uagent.tools.agent_skills_shared import trust_project

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    notices: list[str] = []
    monkeypatch.setattr(
        "uagent.runtime.display_channel.post_notice",
        lambda text, source, wait_for_stream=False: notices.append(text),
    )
    monkeypatch.setattr(skills_catalog, "_notified_projects", set())
    _write_skill(project / ".agents" / "skills", "dup", "name: dup\ndescription: P\n")
    _write_skill(home / ".agents" / "skills", "dup", "name: dup\ndescription: U\n")

    entries = skills_catalog.collect_catalog_entries(str(project))
    assert [(e.name, e.description, e.scope) for e in entries] == [("dup", "U", "user")]
    skills_catalog.build_catalog_message(str(project))
    skills_catalog.build_catalog_message(str(project))
    assert len(notices) == 1 and ":skills trust" in notices[0]

    trust_project(str(project))
    entries = skills_catalog.collect_catalog_entries(str(project))
    assert [(e.name, e.description, e.scope) for e in entries] == [
        ("dup", "P", "project")
    ]


def test_build_initial_messages_includes_catalog(
    home: Path, project: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from uagent.util_message import build_initial_messages

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setenv("UAGENT_LOAD_INSTRUCTIONS", "0")
    monkeypatch.chdir(project)
    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")
    logged: list[dict] = []
    core = SimpleNamespace(SYSTEM_PROMPT="base", log_message=logged.append)

    messages = build_initial_messages(core=core)
    catalog = [
        m for m in messages if str(m.get("content", "")).startswith("[SKILL CATALOG]")
    ]
    assert len(catalog) == 1
    assert catalog[0] in logged


def test_trust_command_refreshes_catalog(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent import util_cmd_session
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setattr(
        skills_catalog, "_notify_hidden_project_skills", lambda cwd: None
    )
    monkeypatch.chdir(project)
    _write_skill(project / ".agents" / "skills", "p", "name: p\ndescription: d\n")
    messages = [
        {"role": "system", "content": "base"},
        {"role": "user", "content": "hi"},
    ]

    util_cmd_session._handle_cmd_skills_trust("trust", messages)
    assert skills_catalog.is_catalog_message(messages[1])
    assert "<name>p</name>" in messages[1]["content"]

    util_cmd_session._handle_cmd_skills_trust("untrust", messages)
    assert not any(skills_catalog.is_catalog_message(m) for m in messages)
    assert messages[-1] == {"role": "user", "content": "hi"}


# --- lenient parsing in the confirmation paths -----------------------------

_REPAIRABLE_WITH_HOOKS = """name: hooked
description: Use when: hooks are needed
hooks:
  Stop:
    - type: command
      command: echo stop
"""


def test_policy_confirms_hooks_of_a_leniently_loaded_skill(tmp_path: Path) -> None:
    from uagent.tools.tool_policy import policy_for

    skill_dir = _write_skill(tmp_path, "hooked", _REPAIRABLE_WITH_HOOKS)
    policy = policy_for("skills_load", {"skill_dir": str(skill_dir)})
    assert policy.requires_confirmation


def test_hooks_snapshot_reads_a_leniently_loaded_skill(tmp_path: Path) -> None:
    from uagent.util_cmd_session import _skill_hooks_snapshot
    from uagent.util_message import _skill_hooks_digest

    plain = _write_skill(tmp_path, "plain", "name: plain\ndescription: Use when: x\n")
    hooks, digest = _skill_hooks_snapshot(str(plain))
    assert hooks is None and digest == _skill_hooks_digest(None)

    hooked = _write_skill(tmp_path, "hooked", _REPAIRABLE_WITH_HOOKS)
    hooks, digest = _skill_hooks_snapshot(str(hooked))
    assert hooks == {"Stop": [{"type": "command", "command": "echo stop"}]}
    assert digest == _skill_hooks_digest(hooks)


def test_trust_change_resets_responses_continuation(
    home: Path, project: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from uagent import core as core_module
    from uagent import util_cmd_session
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setattr(
        skills_catalog, "_notify_hidden_project_skills", lambda cwd: None
    )
    cleared: list[bool] = []
    monkeypatch.setattr(
        core_module, "clear_responses_continuation", lambda: cleared.append(True)
    )
    persisted: list[int] = []
    monkeypatch.setattr(
        util_cmd_session,
        "_persist_messages_with_warn",
        lambda messages, core, label: persisted.append(len(messages)),
    )
    monkeypatch.chdir(project)
    core = SimpleNamespace(responses_state={"provider": "openai"})
    messages = [{"role": "system", "content": "base"}]

    # No project skills: trusting changes nothing in the history.
    util_cmd_session._handle_cmd_skills_trust("trust", messages, None, "d", core=core)
    assert cleared == [] and persisted == []

    util_cmd_session._handle_cmd_skills_trust("untrust", messages, None, "d", core=core)
    _write_skill(project / ".agents" / "skills", "p", "name: p\ndescription: d\n")
    util_cmd_session._handle_cmd_skills_trust("trust", messages, None, "d", core=core)
    assert cleared == [True] and persisted == [2]


def test_trust_uses_the_bound_web_room_directory(
    home: Path, project: Path, tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from uagent import util_cmd_session
    from uagent.runtime import skills_catalog
    from uagent.tools.agent_skills_shared import is_project_trusted

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setattr(
        skills_catalog, "_notify_hidden_project_skills", lambda cwd: None
    )
    server_dir = tmp_path / "server"
    server_dir.mkdir()
    _write_skill(
        server_dir / ".agents" / "skills", "srv", "name: srv\ndescription: d\n"
    )
    _write_skill(project / ".agents" / "skills", "room", "name: room\ndescription: d\n")
    monkeypatch.chdir(server_dir)
    room = SimpleNamespace(room_id="r1", base_dir=str(project))
    messages = [{"role": "system", "content": "base"}]

    with util_cmd_session.bind_session_selection_context(room):
        util_cmd_session._handle_cmd_skills_trust("trust", messages)

    assert is_project_trusted(str(project))
    assert not is_project_trusted(str(server_dir))
    catalog = next(m for m in messages if skills_catalog.is_catalog_message(m))
    assert "<name>room</name>" in catalog["content"]
    assert "<name>srv</name>" not in catalog["content"]

    with util_cmd_session.bind_session_selection_context(room):
        util_cmd_session._handle_cmd_skills_trust("untrust", messages)
    assert not is_project_trusted(str(project))


def test_tools_toggle_drops_and_restores_the_catalog(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent import core as core_module
    from uagent import util_cmd_session, util_tools
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setattr(core_module, "tools_enabled", True, raising=False)
    cleared: list[bool] = []
    monkeypatch.setattr(
        core_module, "clear_responses_continuation", lambda: cleared.append(True)
    )
    monkeypatch.setattr(
        util_cmd_session, "_persist_messages_with_warn", lambda *a, **k: None
    )
    monkeypatch.chdir(project)
    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")
    messages = [
        {"role": "system", "content": "base"},
        skills_catalog.build_catalog_message(),
        {"role": "user", "content": "hi"},
    ]

    util_tools.handle_command(":tools off", messages, None, "d", core=core_module)
    assert core_module.tools_enabled is False
    assert not any(skills_catalog.is_catalog_message(m) for m in messages)

    util_tools.handle_command(":tools on", messages, None, "d", core=core_module)
    assert skills_catalog.is_catalog_message(messages[1])
    assert messages[-1] == {"role": "user", "content": "hi"}
    assert cleared == [True, True]


def test_web_tool_toggle_refreshes_each_room(
    home: Path, project: Path, monkeypatch
) -> None:
    import threading
    from types import SimpleNamespace

    from uagent import core as core_module
    from uagent.runtime import skills_catalog

    routes_api = pytest.importorskip("uagent.web_impl.routes_api")

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setattr(core_module, "tools_enabled", True, raising=False)
    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")
    room = SimpleNamespace(
        history=[
            {"role": "system", "content": "base"},
            skills_catalog.build_catalog_message(str(project)),
        ],
        base_dir=str(project),
        responses_state={"previous_response_id": "resp_1", "provider": "openai"},
    )
    manager = SimpleNamespace(rooms={"r": room}, rooms_lock=threading.Lock())
    monkeypatch.setattr(routes_api, "web_manager", manager)

    core_module.tools_enabled = False
    routes_api._refresh_room_skill_catalogs()
    assert not any(skills_catalog.is_catalog_message(m) for m in room.history)
    assert "previous_response_id" not in room.responses_state

    core_module.tools_enabled = True
    routes_api._refresh_room_skill_catalogs()
    assert skills_catalog.is_catalog_message(room.history[1])


def test_catalog_is_omitted_in_sandbox_mode(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent.runtime import skills_catalog
    from uagent.runtime.execution_broker import SecurityProfile, execution_profile

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")
    assert skills_catalog.build_catalog_message(str(project), tools_enabled=True)

    with execution_profile(SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True):
        assert (
            skills_catalog.build_catalog_message(str(project), tools_enabled=True)
            is None
        )


def test_catalog_is_omitted_on_a_sandboxed_web_server(
    home: Path, project: Path, monkeypatch
) -> None:
    import sys
    from types import ModuleType, SimpleNamespace

    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    _write_skill(home / ".agents" / "skills", "a", "name: a\ndescription: d\n")
    fake_rooms = ModuleType("uagent.web_impl.rooms")
    fake_rooms.web_manager = SimpleNamespace(sandbox_enabled=True)
    monkeypatch.setitem(sys.modules, "uagent.web_impl.rooms", fake_rooms)
    assert (
        skills_catalog.build_catalog_message(str(project), tools_enabled=True) is None
    )

    fake_rooms.web_manager.sandbox_enabled = False
    assert skills_catalog.build_catalog_message(str(project), tools_enabled=True)


def test_room_catalog_refresh_stays_on_the_room(
    home: Path, project: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from uagent import core as core_module
    from uagent import util_cmd_session
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    monkeypatch.setattr(
        skills_catalog, "_notify_hidden_project_skills", lambda cwd: None
    )
    global_cleared: list[bool] = []
    monkeypatch.setattr(
        core_module,
        "clear_responses_continuation",
        lambda: global_cleared.append(True),
    )
    persisted: list[bool] = []
    monkeypatch.setattr(
        util_cmd_session,
        "_persist_messages_with_warn",
        lambda *a, **k: persisted.append(True),
    )
    _write_skill(project / ".agents" / "skills", "p", "name: p\ndescription: d\n")
    room = SimpleNamespace(
        room_id="r1",
        base_dir=str(project),
        responses_state={"previous_response_id": "resp_room"},
    )
    messages = [{"role": "system", "content": "base"}]

    with util_cmd_session.bind_session_selection_context(room):
        util_cmd_session._handle_cmd_skills_trust(
            "trust", messages, None, "d", core=core_module
        )

    assert skills_catalog.is_catalog_message(messages[1])
    assert "previous_response_id" not in room.responses_state
    assert global_cleared == [] and persisted == []


def test_catalog_helpers_drop_only_the_catalog() -> None:
    from uagent.runtime import skills_catalog

    catalog = {"role": "system", "content": "[SKILL CATALOG]\n## Agent Skills"}
    messages = [{"role": "system", "content": "base"}, catalog, {"role": "user"}]
    assert skills_catalog.without_catalog(messages) == [messages[0], messages[2]]
    assert len(messages) == 3
    assert skills_catalog.drop_catalog(messages) is True
    assert messages == [{"role": "system", "content": "base"}, {"role": "user"}]
    assert skills_catalog.drop_catalog(messages) is False


def test_deepseek_tool_auto_disable_drops_the_catalog(monkeypatch) -> None:
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    from types import SimpleNamespace

    from uagent.providers import llm_deepseek

    sent: list[list[dict]] = []

    def create(**kwargs):
        sent.append(kwargs["messages"])
        if len(sent) == 1:
            raise openai.BadRequestError(
                "This model does not support tools",
                response=httpx.Response(
                    400, request=httpx.Request("POST", "https://example.invalid")
                ),
                body=None,
            )
        raise RuntimeError("context window exceeded")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    core = SimpleNamespace(tools_enabled=True, set_status=lambda *a, **k: None)
    messages = [
        {"role": "system", "content": "base"},
        {"role": "system", "content": "[SKILL CATALOG]\n## Agent Skills"},
        {"role": "user", "content": "hi"},
    ]
    llm_deepseek.deepseek_chat_with_tools(
        client,
        "deepseek-chat",
        messages,
        core=core,
        make_client_fn=lambda *a, **k: client,
        call_maybe_thread_fn=lambda fn, **k: fn(),
        send_tools_this_round=True,
        max_retries_429=0,
        retry_base=1.0,
        retry_cap=1.0,
        stream=False,
    )

    assert core.tools_enabled is False
    assert len(sent) == 2
    assert any("[SKILL CATALOG]" in str(m.get("content")) for m in sent[0])
    assert not any("[SKILL CATALOG]" in str(m.get("content")) for m in sent[1])


# --- embedded mode -----------------------------------------------------------


def test_embedded_mode_trusts_the_project(
    home: Path, project: Path, monkeypatch
) -> None:
    from uagent.runtime import skills_catalog
    from uagent.tools.agent_skills_shared import (
        get_default_skill_roots,
        is_project_trusted,
    )

    assert not is_project_trusted(str(project))
    monkeypatch.setenv("UAGENT_EMBEDDED", "1")
    assert is_project_trusted(str(project))
    roots = _resolved(get_default_skill_roots(str(project)))
    assert os.path.realpath(project / ".agents" / "skills") in roots

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    _write_skill(project / "skills", "local", "name: local\ndescription: d\n")
    entries = skills_catalog.collect_catalog_entries(str(project))
    assert [e.name for e in entries] == ["local"]


def _reset_tool_registry() -> None:
    from uagent import tools as T
    from uagent.tools import _tool_load_util as G

    with T._INIT_LOCK:
        T._INITIALIZED = False
        T.TOOL_SPECS.clear()
        T._RUNNERS.clear()
        T._TOOL_SPECS_CACHE = None
        T._TOOL_SPECS_DIRTY = True
        G._LOADED_SINGLE_TOOLS.clear()
        G._TOOL_DYNAMIC_THRESHOLDS.clear()
        for name in ("skills_load", "skills_read_file", "human_ask"):
            G._PINNED_TOOLS.pop(name, None)
        T._load_plugins()
        T._INITIALIZED = True


@pytest.mark.loads_tools
def test_catalog_loads_skill_tools_after_the_users_tools(monkeypatch) -> None:
    from uagent import tools as T
    from uagent.runtime import skills_catalog
    from uagent.tools import _tool_load_util as G

    monkeypatch.setenv("UAGENT_EMBEDDED", "1")
    _reset_tool_registry()
    try:
        names = [s["function"]["name"] for s in T.TOOL_SPECS]
        assert "skills_load" not in names and "tool_load" not in names

        assert G.enable_single_tool("human_ask")
        assert skills_catalog.ensure_skill_tools() == list(skills_catalog.SKILL_TOOLS)
        assert skills_catalog.ensure_skill_tools() == []

        names = [s["function"]["name"] for s in T.get_tool_specs()]
        assert names.index("human_ask") < names.index("skills_load")
        assert names.index("skills_load") < names.index("skills_read_file")
        assert "skills_load" in G._PINNED_TOOLS
    finally:
        monkeypatch.delenv("UAGENT_EMBEDDED", raising=False)
        _reset_tool_registry()


@pytest.mark.loads_tools
def test_skill_tools_load_after_registry_initialization(monkeypatch) -> None:
    from uagent import tools as T
    from uagent.runtime import skills_catalog
    from uagent.tools import _tool_load_util as G

    calls: list[str] = []
    monkeypatch.setattr(T, "_ensure_loaded", lambda: calls.append("init"))
    monkeypatch.setattr(T, "TOOL_SPECS", [{"function": {"name": "skills_load"}}])
    monkeypatch.setattr(
        G,
        "enable_single_tool",
        lambda name, append=False: calls.append(f"load:{name}:{append}") or True,
    )
    monkeypatch.setattr(G, "pin_tool", lambda name, reason="": True)

    assert skills_catalog.ensure_skill_tools() == ["skills_read_file"]
    assert calls == ["init", "load:skills_read_file:True"]
