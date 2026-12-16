from __future__ import annotations

import copy

import pytest


def test_opt_in_projection_replaces_broad_memory_and_adds_current_profile(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime import memory_projection
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp_path / "memory.jsonl"))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION_CHARS", "500")
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {
                "note": "database rule",
                "owner": "alice",
                "project": tmp_path.name,
            }
        ],
    )
    monkeypatch.setattr(memory_projection, "is_profiling_enabled", lambda: True)
    monkeypatch.setattr(
        memory_projection,
        "load_profile",
        lambda: {
            "constraints": ["never expose secrets"],
            "preferences": ["be concise"],
        },
    )

    baseline = "[legacy broad memory]\n- database rule"
    core = type("Core", (), {})()
    core.workdir = str(tmp_path)
    core.memory_owner = "alice"
    core._uagent_memory_system_contents = {"personal": {baseline}}
    messages = [
        {"role": "system", "content": "system instruction"},
        {"role": "system", "content": baseline},
        {"role": "user", "content": "help with the database"},
    ]
    before = copy.deepcopy(messages)

    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    assert messages == before
    contents = [str(message.get("content")) for message in projected]
    assert baseline not in contents
    guidance = [
        content
        for content in contents
        if content.startswith("[APPLICABLE USER GUIDANCE]")
    ]
    assert len(guidance) == 1
    assert "never expose secrets" in guidance[0]
    assert "be concise" in guidance[0]
    evidence = [
        content for content in contents if content.startswith("[MEMORY EVIDENCE]")
    ]
    assert len(evidence) == 1
    assert evidence[0].count("database rule") == 1
    assert len(evidence[0]) <= 500
    diagnostics = snapshot.to_diagnostics()
    assert diagnostics["profile_present"] is True
    assert diagnostics["owner"] == "alice"
    assert diagnostics["project"] == tmp_path.name
    assert diagnostics["session_id"] == "unknown"
    assert diagnostics["source_revision"] == "unknown"
    assert diagnostics["memory_budget_chars"] == 500
    assert diagnostics["memory_budget_used_chars"] <= 500
    assert diagnostics["selection_reasons"]["personal"] == "query_match"
    assert snapshot.evidence_content == evidence[0]
    assert len(snapshot.projection_fingerprint) == 64
    assert diagnostics["projection_fingerprint"] == snapshot.projection_fingerprint
    with pytest.raises(TypeError):
        snapshot.diagnostics["memory_budget_chars"] = 1

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION_CHARS", "1")
    retried = apply_memory_projection(projected, snapshot, core)
    retried_contents = [str(message.get("content")) for message in retried]
    assert (
        sum(content.startswith("[MEMORY EVIDENCE]") for content in retried_contents)
        == 1
    )
    assert (
        sum(
            content.startswith("[APPLICABLE USER GUIDANCE]")
            for content in retried_contents
        )
        == 1
    )
    assert evidence[0] in retried_contents


def test_projection_guidance_excludes_environment_and_ignores_query_match(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime import memory_projection
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(long_memory, "load_long_memory_records", lambda: [])
    monkeypatch.setattr(memory_projection, "is_profiling_enabled", lambda: True)
    monkeypatch.setattr(
        memory_projection,
        "load_profile",
        lambda: {
            "environment": {
                "os": "Windows 11",
                "shell": "PowerShell",
                "editor": "Visual Studio",
            },
            "constraints": ["Always show the complete program"],
            "preferences": ["Use Japanese"],
        },
    )

    messages = [{"role": "user", "content": "What is the weather?"}]
    core = type("Core", (), {"memory_owner": "alice"})()
    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    guidance = next(
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[APPLICABLE USER GUIDANCE]")
    )
    assert "Always show the complete program" in guidance
    assert "Use Japanese" in guidance
    assert "Windows 11" not in guidance
    assert "PowerShell" not in guidance
    assert "Visual Studio" not in guidance
    assert snapshot.diagnostics["guidance_present"] is True
    assert snapshot.diagnostics["guidance_items"] == 2
    assert snapshot.diagnostics["guidance_dropped_items"] == 0


def test_projection_guidance_budget_keeps_whole_items_and_reports_drops(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime import memory_projection
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setenv("UAGENT_MEMORY_GUIDANCE_CHARS", "260")
    monkeypatch.setattr(long_memory, "load_long_memory_records", lambda: [])
    monkeypatch.setattr(memory_projection, "is_profiling_enabled", lambda: True)
    monkeypatch.setattr(
        memory_projection,
        "load_profile",
        lambda: {
            "constraints": [
                "Keep this short constraint intact",
                "X" * 300,
            ],
            "preferences": ["Prefer deterministic tests"],
        },
    )

    messages = [{"role": "user", "content": "unrelated query"}]
    core = type("Core", (), {"memory_owner": "alice"})()
    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    guidance = next(
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[APPLICABLE USER GUIDANCE]")
    )
    assert len(guidance) <= 260
    assert "Keep this short constraint intact" in guidance
    assert "Prefer deterministic tests" in guidance
    assert "X" * 20 not in guidance
    assert snapshot.diagnostics["guidance_items"] == 2
    assert snapshot.diagnostics["guidance_dropped_items"] == 1


def test_snapshot_fingerprint_covers_frozen_budgets(tmp_path, monkeypatch) -> None:
    from uagent.runtime.memory_projection import prepare_memory_projection
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [{"note": "database rule"}],
    )
    messages = [{"role": "user", "content": "database"}]
    core = type("Core", (), {})()

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION_CHARS", "500")
    first = prepare_memory_projection(messages, core)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION_CHARS", "600")
    second = prepare_memory_projection(messages, core)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION_CHARS", "500")
    same_as_first = prepare_memory_projection(messages, core)

    assert first is not None
    assert second is not None
    assert same_as_first is not None
    assert first.evidence_content == second.evidence_content
    assert first.diagnostics["memory_budget_chars"] == 500
    assert second.diagnostics["memory_budget_chars"] == 600
    assert first.projection_fingerprint != second.projection_fingerprint
    assert first.projection_fingerprint == same_as_first.projection_fingerprint
    assert "database rule" not in str(first.to_diagnostics())


def test_projection_is_enabled_by_default_and_can_be_disabled(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime import memory_projection, memory_scope
    from uagent.runtime.memory_projection import prepare_memory_projection
    from uagent.tools import long_memory

    monkeypatch.delenv("UAGENT_MEMORY_PROJECTION", raising=False)
    monkeypatch.delenv("UAGENT_MEMORY_STRICT_SCOPE", raising=False)
    monkeypatch.delenv("UAGENT_MEMORY_OWNER", raising=False)
    monkeypatch.delenv("USERDOMAIN", raising=False)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(memory_scope.getpass, "getuser", lambda: "alice")
    monkeypatch.setattr(long_memory, "load_long_memory_records", lambda: [])
    monkeypatch.setattr(memory_projection, "is_profiling_enabled", lambda: False)

    messages = [{"role": "user", "content": "database"}]
    core = type("Core", (), {})()

    snapshot = prepare_memory_projection(messages, core)
    assert snapshot is not None
    assert snapshot.diagnostics["strict_scope"] is False
    assert snapshot.diagnostics["owner"] == "alice"

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "0")
    assert prepare_memory_projection(messages, core) is None


def test_projection_diagnostics_are_added_to_context_plan_telemetry() -> None:
    from uagent.runtime.memory_projection import MemoryProjectionSnapshot
    from uagent.uagent_llm import _build_round_context_plan

    class Manager:
        def build_context_plan(self, **kwargs):
            return kwargs

    core = type("Core", (), {})()
    core.context_manager = Manager()
    core.memory_projection_snapshot = MemoryProjectionSnapshot(
        profile_content="[USER PROFILE]\nConstraints: ...",
        evidence_items=(),
        diagnostics={"enabled": True, "evidence_count": 0, "memory_budget_chars": 4000},
    )

    plan = _build_round_context_plan(
        provider="test",
        depname="model",
        call_messages=[{"role": "user", "content": "hello"}],
        core=core,
        workspace_id="workspace",
    )

    assert plan["telemetry"]["memory_projection"]["enabled"] is True
    assert plan["telemetry"]["memory_projection"]["memory_budget_chars"] == 4000


def test_projection_excludes_owner_mismatch_but_keeps_legacy_records(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_STRICT_SCOPE", "0")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {
                "note": "allowed database rule",
                "owner": "alice",
                "project": tmp_path.name,
            },
            {
                "note": "other owner database rule",
                "owner": "bob",
                "project": tmp_path.name,
            },
            {"note": "legacy database rule"},
        ],
    )
    core = type("Core", (), {})()
    core.workdir = str(tmp_path)
    core.memory_owner = "alice"
    messages = [{"role": "user", "content": "database rule"}]

    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    evidence = [
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[MEMORY EVIDENCE]")
    ]
    assert len(evidence) == 1
    assert "allowed database rule" in evidence[0]
    assert "other owner database rule" not in evidence[0]
    assert "legacy database rule" in evidence[0]
    diagnostics = snapshot.diagnostics["personal"]["diagnostics"]
    reasons = {item["reason"] for item in diagnostics}
    assert "owner_mismatch" in reasons
    assert any(
        item["scope_status"] == "legacy_unknown"
        for item in diagnostics
        if item["action"] == "candidate"
    )


def test_projection_ranks_current_project_first_and_keeps_other_projects(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.delenv("UAGENT_MEMORY_STRICT_SCOPE", raising=False)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {
                "note": "database rule omega",
                "owner": "alice",
                "project": "other-app",
                "ts": 2000,
            },
            {
                "note": "database rule alpha",
                "owner": "alice",
                "project": tmp_path.name,
                "ts": 1000,
            },
        ],
    )
    core = type("Core", (), {})()
    core.workdir = str(tmp_path)
    core.memory_owner = "alice"
    messages = [{"role": "user", "content": "database rule"}]

    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    evidence = [
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[MEMORY EVIDENCE]")
    ]
    assert len(evidence) == 1
    # Both projects project; the current project's record comes first
    # even though the other project's record is newer.
    assert "database rule alpha" in evidence[0]
    assert "database rule omega" in evidence[0]
    assert evidence[0].index("database rule alpha") < evidence[0].index(
        "database rule omega"
    )


def test_projection_includes_project_unknown_records_by_default(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.delenv("UAGENT_MEMORY_STRICT_SCOPE", raising=False)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {"note": "projectless database rule", "owner": "alice"},
            {
                "note": "other owner database rule",
                "owner": "bob",
                "project": tmp_path.name,
            },
        ],
    )
    core = type("Core", (), {})()
    core.workdir = str(tmp_path)
    core.memory_owner = "alice"
    messages = [{"role": "user", "content": "database rule"}]

    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    evidence = [
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[MEMORY EVIDENCE]")
    ]
    assert len(evidence) == 1
    assert "projectless database rule" in evidence[0]
    assert "other owner database rule" not in evidence[0]


def test_strict_scope_opt_in_excludes_legacy_unknown_records(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setenv("UAGENT_MEMORY_STRICT_SCOPE", "1")
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {
                "note": "scoped rule",
                "owner": "alice",
                "project": tmp_path.name,
            },
            {
                "note": "other owner rule",
                "owner": "bob",
                "project": tmp_path.name,
            },
            {"note": "legacy rule"},
        ],
    )
    core = type("Core", (), {})()
    core.workdir = str(tmp_path)
    core.memory_owner = "alice"

    snapshot = prepare_memory_projection([{"role": "user", "content": "rule"}], core)
    projected = apply_memory_projection(
        [{"role": "user", "content": "rule"}], snapshot, core
    )

    assert snapshot is not None
    evidence = [
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[MEMORY EVIDENCE]")
    ]
    assert len(evidence) == 1
    assert "scoped rule" in evidence[0]
    assert "other owner rule" not in evidence[0]
    assert "legacy rule" not in evidence[0]
    assert snapshot.diagnostics["strict_scope"] is True
    reasons = {
        item["reason"] for item in snapshot.diagnostics["personal"]["diagnostics"]
    }
    assert "scope_unknown" in reasons


def test_projection_uses_same_explicit_project_basis_as_save(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_STRICT_SCOPE", "1")
    monkeypatch.setenv("UAGENT_MEMORY_OWNER", "alice")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", "canonical-app")
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {
                "note": "same project rule",
                "owner": "alice",
                "project": "canonical-app",
            }
        ],
    )
    core = type("Core", (), {})()
    core.workdir = str(tmp_path / "different-workdir")

    messages = [{"role": "user", "content": "project rule"}]
    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    assert snapshot is not None
    assert snapshot.diagnostics["project"] == "canonical-app"
    assert any(
        "same project rule" in str(message.get("content", "")) for message in projected
    )


def test_add_long_memory_keeps_local_snapshot_valid(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.runtime.memory_projection import (
        memory_projection_access_is_current,
        prepare_memory_projection,
    )
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = tmp_path / "memory.sqlite3"
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(db_path))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    core = SimpleNamespace(workdir=str(tmp_path))
    snapshot = prepare_memory_projection(
        [{"role": "user", "content": "work on project A"}], core
    )
    assert snapshot is not None

    store = MemoryStore(db_path)
    try:
        before = store.db.execute(
            "SELECT value FROM memory_metadata WHERE key = 'access_generation'"
        ).fetchone()
        assert before is not None
        assert long_memory.append_long_memory(
            "project A uses Python 3.14", project="project A"
        )
        after = store.db.execute(
            "SELECT value FROM memory_metadata WHERE key = 'access_generation'"
        ).fetchone()
        assert after is not None
        assert int(after["value"]) > int(before["value"])
    finally:
        store.close()

    assert memory_projection_access_is_current(snapshot, core)


def test_memory_read_failure_fails_closed_with_type_only_diagnostic(
    tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from uagent.runtime import memory_projection
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_STRICT_SCOPE", "1")
    monkeypatch.setenv("UAGENT_MEMORY_OWNER", "alice")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    monkeypatch.setattr(memory_projection, "is_profiling_enabled", lambda: False)

    def fail_to_load():
        raise long_memory.MemoryLoadError("OperationalError")

    monkeypatch.setattr(long_memory, "load_long_memory_records", fail_to_load)
    snapshot = memory_projection.prepare_memory_projection(
        [{"role": "user", "content": "database"}],
        SimpleNamespace(workdir=str(tmp_path), memory_owner="alice"),
    )

    assert snapshot is not None
    assert snapshot.evidence_items == ()
    assert snapshot.profile_content == ""
    assert snapshot.diagnostics["error"] == "OperationalError"


@pytest.mark.parametrize("strict", ["0", "1"])
def test_projection_without_owner_never_projects_owned_records(
    strict: str, tmp_path, monkeypatch
) -> None:
    from uagent.runtime import memory_projection
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")
    monkeypatch.setenv("UAGENT_MEMORY_STRICT_SCOPE", strict)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", tmp_path.name)
    # No owner can be resolved (no override, no OS login).
    monkeypatch.setattr(memory_projection, "_memory_owner", lambda core: "")
    monkeypatch.setattr(
        long_memory,
        "load_long_memory_records",
        lambda: [
            {
                "note": "bob database rule",
                "owner": "bob",
                "project": tmp_path.name,
            },
        ],
    )
    core = type("Core", (), {})()
    core.workdir = str(tmp_path)
    messages = [{"role": "user", "content": "database rule"}]

    snapshot = prepare_memory_projection(messages, core)
    projected = apply_memory_projection(messages, snapshot, core)

    evidence = " ".join(
        str(message["content"])
        for message in projected
        if str(message.get("content", "")).startswith("[MEMORY EVIDENCE]")
    )
    assert "bob database rule" not in evidence
