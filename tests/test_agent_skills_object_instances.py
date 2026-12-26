"""PR2 of the object-oriented skills design: SkillInstance + state.

Covers instance creation with a pinned definition snapshot (design
6.1, including the Markdown-link closure PR1 deferred), initial
state validation before persistence, optimistic locking, the
lifecycle rules of 6.2, restart restore, and session isolation.
Method execution is PR3 and intentionally not exercised here.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from uagent.runtime.session_store import SessionStore
from uagent.runtime.session_store_common import SessionStoreError
from uagent.runtime.skill_object_runtime import (
    ERROR_DEFINITION_CHANGED,
    ERROR_INSTANCE_NOT_FOUND,
    ERROR_INSTANCE_NOT_WRITABLE,
    ERROR_OBJECT_SPEC_INVALID,
    ERROR_OBJECT_SPEC_NOT_DECLARED,
    ERROR_REVISION_CONFLICT,
    ERROR_STATE_TOO_LARGE,
    SkillObjectError,
    SkillObjectRuntime,
)

# ------------------------------
# Fixture helpers
# ------------------------------


def _object_schema(properties: dict | None = None, **extra) -> str:
    schema: dict = {"type": "object", "properties": properties or {}}
    schema.update(extra)
    return json.dumps(schema)


def _write_skill(
    root: Path,
    name: str,
    *,
    manifest: dict | None = None,
    marker: bool = True,
    body: str = "# Body\n",
    files: dict | None = None,
) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: test skill {name}\n"
    if marker:
        fm += 'metadata:\n  uag-object-spec: "uag-object.json"\n'
    fm += f"---\n{body}"
    (skill_dir / "SKILL.md").write_text(fm, encoding="utf-8")
    if manifest is not None:
        (skill_dir / "uag-object.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
    for rel, text in (files or {}).items():
        path = skill_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return skill_dir


def _basic_manifest(*, initial: dict | None = None, **extra) -> dict:
    manifest: dict = {
        "schema": "uag-object-skill/v1",
        "state": {
            "schema": "references/state.schema.json",
            "initial": {"count": 0, "note": None} if initial is None else initial,
        },
        "methods": {
            "run": {
                "kind": "prompt",
                "source": "references/run.md",
                "input_schema": "references/run.input.schema.json",
                "output_schema": "references/run.output.schema.json",
            }
        },
    }
    manifest.update(extra)
    return manifest


def _basic_files(**overrides) -> dict:
    files = {
        "references/state.schema.json": _object_schema(
            {"count": {"type": "integer"}, "note": {"type": ["string", "null"]}},
            required=["count"],
            additionalProperties=False,
        ),
        "references/run.md": "# Run\n",
        "references/run.input.schema.json": _object_schema(
            {}, additionalProperties=False
        ),
        "references/run.output.schema.json": _object_schema(
            {"result": {"type": "string"}}
        ),
    }
    files.update(overrides)
    return files


def _runtime(tmp_path: Path) -> tuple[SessionStore, SkillObjectRuntime, str]:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    return store, SkillObjectRuntime(store), session.session_id


def _snapshot_keys(store: SessionStore, instance_id: str) -> set[str]:
    row = store.get_skill_object_instance(instance_id)
    assert row is not None
    return {entry["key"] for entry in row["snapshot"]["files"]}


# ------------------------------
# Create / get_state
# ------------------------------


def test_create_and_get_state_round_trip(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        assert instance.skill_name == "demo"
        assert instance.status == "created"
        assert instance.state_revision == 1
        assert instance.state == {"count": 0, "note": None}
        assert len(instance.definition_hash) == 64

        restored = runtime.get_state(instance.instance_id)
        assert restored.instance_id == instance.instance_id
        assert restored.state == {"count": 0, "note": None}
        assert restored.state_revision == 1


def test_create_validates_initial_state_and_creates_no_record(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills",
        "demo",
        manifest=_basic_manifest(initial={"count": "zero", "note": None}),
        files=_basic_files(),
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_create_with_state_ref_to_extensionless_schema_file(tmp_path) -> None:
    # Regression: the PR1 validator registers a referenced schema
    # file whatever its name, but the runtime's initial-state
    # registry used to keep only ``.json`` files, so a valid
    # ``{"$ref": "count.schema"}`` failed create() as Unresolvable.
    # Registration now follows the reference closure instead.
    files = _basic_files(
        **{
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "count": {"$ref": "count.schema"},
                        "note": {"type": ["string", "null"]},
                    },
                    "required": ["count"],
                    "additionalProperties": False,
                }
            ),
            "references/count.schema": json.dumps({"type": "integer"}),
        }
    )
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=files
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        assert instance.state == {"count": 0, "note": None}

    # The extensionless target is really applied, not skipped: an
    # initial state that violates it is rejected and creates nothing.
    bad_dir = _write_skill(
        tmp_path / "skills",
        "demo-bad",
        manifest=_basic_manifest(initial={"count": "zero", "note": None}),
        files=files,
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(bad_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_file_uri_path_decodes_windows_drive_paths() -> None:
    # Regression: a Windows file URI (``file:///C:/...``) parses to
    # ``/C:/...``; the runtime kept that leading slash, so on Windows
    # the registry lookup missed the pinned file's snapshot key and
    # create() reported an Unresolvable reference for a child skill's
    # ``state.add.schema`` target. The conversion must strip the
    # slash on any host OS, matching url2pathname on Windows.
    import os

    from uagent.runtime.skill_object_runtime import _file_uri_path

    assert _file_uri_path("file:///C:/skills/child/count.schema") == (
        os.path.normcase(os.path.realpath("C:/skills/child/count.schema"))
    )
    assert _file_uri_path("file:///c:/skills/child/count.schema") == (
        os.path.normcase(os.path.realpath("c:/skills/child/count.schema"))
    )
    # Ordinary POSIX paths and UNC URIs keep their shape.
    assert _file_uri_path("file:///home/demo/count.schema") == (
        os.path.normcase(os.path.realpath("/home/demo/count.schema"))
    )
    assert _file_uri_path("file://server/share/count.schema") == (
        os.path.normcase(os.path.realpath("//server/share/count.schema"))
    )
    assert _file_uri_path("https://example.com/count.schema") is None


def test_create_rejects_plain_skill_without_marker(tmp_path) -> None:
    skill_dir = _write_skill(tmp_path / "skills", "plain", marker=False)
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_NOT_DECLARED
        assert store.list_skill_object_instances(session_id) == []


def test_create_unknown_session_raises_store_error(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, _session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SessionStoreError):
            runtime.create(str(skill_dir), session_id="no-such-session")


def test_create_redacts_secret_shaped_state_values(tmp_path) -> None:
    token = "stored" + "-token-value"
    files = _basic_files(
        **{
            "references/state.schema.json": _object_schema(
                {"api_token": {"type": "string"}, "count": {"type": "integer"}},
                required=["count"],
                additionalProperties=False,
            )
        }
    )
    skill_dir = _write_skill(
        tmp_path / "skills",
        "demo",
        manifest=_basic_manifest(initial={"count": 1, "api_token": token}),
        files=files,
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        assert instance.state["count"] == 1
        assert instance.state["api_token"] != token

        # The pinned snapshot must not smuggle the credential back:
        # its manifest entry carries the redacted initial state too,
        # so decoding every persisted file recovers no token.
        row = store.get_skill_object_instance(instance.instance_id)
        assert row is not None
        for entry in row["snapshot"]["files"]:
            decoded = base64.b64decode(entry["content_b64"])
            assert token.encode() not in decoded
        manifest_entry = next(
            entry
            for entry in row["snapshot"]["files"]
            if entry["key"] == "uag-object.json"
        )
        assert manifest_entry["content_redacted"] is True

        # Definition-change detection still describes the original
        # on-disk bytes: an untouched definition verifies (the state
        # write re-verifies it), and editing the manifest afterwards
        # is still detected.
        updated = runtime.update_state(
            instance.instance_id,
            {"count": 2, "api_token": token},
            expected_revision=instance.state_revision,
        )
        assert updated.state["api_token"] != token
        manifest_path = skill_dir / "uag-object.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["state"]["initial"]["count"] = 99
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.verify_definition(instance.instance_id)
        assert excinfo.value.code == ERROR_DEFINITION_CHANGED


def test_shipped_pr_watch_example_creates_instance(tmp_path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "pr-watch"
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(
            str(example), session_id=session_id, roots=[str(repo_root / "skills")]
        )
        assert instance.skill_name == "pr-watch"
        assert instance.state == {"items": [], "prs": []}
        methods = runtime.list_methods(instance.instance_id)
        assert [m.name for m in methods] == [
            "add_watch",
            "check",
            "report",
            "handle_findings",
        ]
        assert methods[0].kind == "prompt"
        by_name = {m.name: m for m in methods}
        # report declares no state_update_schema (it must not mutate state).
        assert by_name["report"].state_update_schema_path is None
        assert by_name["report"].state_update_schema is None
        assert by_name["add_watch"].state_update_schema is not None
        # The check override keeps the base's I/O schemas: its output
        # schema comes from watch-base, its source from pr-watch.
        assert "watch-base" in str(by_name["check"].output_schema_path)
        assert "pr-watch" in str(by_name["check"].source_path)


def test_shipped_vup_example_creates_instance(tmp_path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "vup-build-release-whl"
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(
            str(example), session_id=session_id, roots=[str(repo_root / "skills")]
        )
        assert instance.state["status"] == "in_progress"
        assert instance.state["completed_steps"] == []
        assert {m.name for m in runtime.list_methods(instance.instance_id)} == {
            "prepare",
            "bump",
            "push",
            "build",
            "publish",
            "verify",
        }
        # ``prepare`` records the skipped changelog for ``bump``.
        updated = runtime.update_state(
            instance.instance_id,
            {**instance.state, "changelog_skipped": True},
            expected_revision=1,
        )
        assert updated.state["changelog_skipped"] is True


# ------------------------------
# Persistence / lifecycle
# ------------------------------


def test_instance_state_survives_store_restart(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    db_path = tmp_path / "sessions.sqlite3"
    store = SessionStore(db_path)
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store)
    instance = runtime.create(str(skill_dir), session_id=session.session_id)
    runtime.update_state(
        instance.instance_id, {"count": 7, "note": "kept"}, expected_revision=1
    )
    store.close()

    with SessionStore(db_path) as reopened:
        runtime2 = SkillObjectRuntime(reopened)
        restored = runtime2.get_state(instance.instance_id)
        assert restored.state == {"count": 7, "note": "kept"}
        assert restored.state_revision == 2
        assert restored.status == "created"
        assert [m.name for m in runtime2.list_methods(instance.instance_id)] == ["run"]


def test_finish_is_idempotent(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        finished = runtime.finish(instance.instance_id)
        assert finished.status == "finished"
        assert finished.closed_at is not None
        again = runtime.finish(instance.instance_id)
        assert again.status == "finished"
        assert again.closed_at == finished.closed_at
        assert again.state_revision == finished.state_revision


def test_finished_instance_rejects_writes_but_allows_reads(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        runtime.finish(instance.instance_id)
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.update_state(
                instance.instance_id,
                {"count": 1, "note": None},
                expected_revision=1,
            )
        assert excinfo.value.code == ERROR_INSTANCE_NOT_WRITABLE
        view = runtime.get_state(instance.instance_id)
        assert view.status == "finished"
        assert view.state == {"count": 0, "note": None}
        assert [m.name for m in runtime.list_methods(instance.instance_id)] == ["run"]


def test_update_state_racing_finish_is_rejected(tmp_path, monkeypatch) -> None:
    # Regression: the terminal check in update_state() runs before the
    # store save, and finish() does not move state_revision, so a
    # finish landing in between used to let the write through on the
    # revision CAS alone. The store now re-checks the status inside
    # its save transaction.
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        original_verify = runtime.verify_definition
        raced = False

        def verify_then_finish(instance_id: str) -> None:
            nonlocal raced
            original_verify(instance_id)
            if not raced:
                raced = True
                runtime.finish(instance_id)

        # update_state() verifies the definition after its own
        # terminal check and before the save: finish there to land a
        # finalization exactly in the race window.
        monkeypatch.setattr(runtime, "verify_definition", verify_then_finish)
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.update_state(
                instance.instance_id,
                {"count": 1, "note": None},
                expected_revision=1,
            )
        assert excinfo.value.code == ERROR_INSTANCE_NOT_WRITABLE
        view = runtime.get_state(instance.instance_id)
        assert view.status == "finished"
        assert view.state == {"count": 0, "note": None}
        assert view.state_revision == 1


def test_unknown_instance_raises_not_found(tmp_path) -> None:
    store, runtime, _session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.get_state("missing-instance")
        assert excinfo.value.code == ERROR_INSTANCE_NOT_FOUND


# ------------------------------
# Optimistic locking / isolation
# ------------------------------


def test_state_revision_conflict_between_two_writers(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    db_path = tmp_path / "sessions.sqlite3"
    store_a = SessionStore(db_path)
    session = store_a.create_session(project="demo", entry_point="test")
    runtime_a = SkillObjectRuntime(store_a)
    instance = runtime_a.create(str(skill_dir), session_id=session.session_id)

    store_b = SessionStore(db_path)
    try:
        runtime_b = SkillObjectRuntime(store_b)
        updated = runtime_b.update_state(
            instance.instance_id,
            {"count": 1, "note": "from B"},
            expected_revision=1,
        )
        assert updated.state_revision == 2
        with pytest.raises(SkillObjectError) as excinfo:
            runtime_a.update_state(
                instance.instance_id,
                {"count": 2, "note": "from A"},
                expected_revision=1,
            )
        assert excinfo.value.code == ERROR_REVISION_CONFLICT
        # The losing write never overwrote the winner's state.
        assert runtime_a.get_state(instance.instance_id).state == {
            "count": 1,
            "note": "from B",
        }
    finally:
        store_a.close()
        store_b.close()


def test_two_instances_of_same_skill_in_one_session_stay_separate(
    tmp_path,
) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        first = runtime.create(str(skill_dir), session_id=session_id)
        second = runtime.create(str(skill_dir), session_id=session_id)
        assert first.instance_id != second.instance_id
        runtime.update_state(
            first.instance_id, {"count": 5, "note": None}, expected_revision=1
        )
        assert runtime.get_state(first.instance_id).state["count"] == 5
        assert runtime.get_state(second.instance_id).state["count"] == 0
        assert len(store.list_skill_object_instances(session_id)) == 2


def test_parallel_sessions_do_not_interfere(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store = SessionStore(tmp_path / "sessions.sqlite3")
    runtime = SkillObjectRuntime(store)
    with store:
        session_a = store.create_session(project="demo", entry_point="test")
        session_b = store.create_session(project="demo", entry_point="test")
        inst_a = runtime.create(str(skill_dir), session_id=session_a.session_id)
        inst_b = runtime.create(str(skill_dir), session_id=session_b.session_id)
        runtime.update_state(
            inst_a.instance_id, {"count": 9, "note": "a"}, expected_revision=1
        )
        runtime.finish(inst_b.instance_id)
        view_a = runtime.get_state(inst_a.instance_id)
        view_b = runtime.get_state(inst_b.instance_id)
        assert view_a.state == {"count": 9, "note": "a"}
        assert view_a.status == "created"
        assert view_b.state == {"count": 0, "note": None}
        assert view_b.status == "finished"


def test_session_deletion_cascades_instance_rows(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        store.delete_session(session_id)
        assert store.get_skill_object_instance(instance.instance_id) is None
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.get_state(instance.instance_id)
        assert excinfo.value.code == ERROR_INSTANCE_NOT_FOUND


# ------------------------------
# State size cap
# ------------------------------


def _blob_files() -> dict:
    return _basic_files(
        **{
            "references/state.schema.json": _object_schema(
                {"blob": {"type": "string"}}, additionalProperties=False
            )
        }
    )


def test_state_size_cap_rejects_oversized_initial_state(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills",
        "demo",
        manifest=_basic_manifest(initial={"blob": "x" * 70_000}),
        files=_blob_files(),
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_STATE_TOO_LARGE
        assert store.list_skill_object_instances(session_id) == []


def test_state_size_cap_rejects_oversized_update(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills",
        "demo",
        manifest=_basic_manifest(initial={"blob": "small"}),
        files=_blob_files(),
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.update_state(
                instance.instance_id,
                {"blob": "x" * 70_000},
                expected_revision=1,
            )
        assert excinfo.value.code == ERROR_STATE_TOO_LARGE
        assert runtime.get_state(instance.instance_id).state == {"blob": "small"}


# ------------------------------
# Definition closure (design 6.1)
# ------------------------------


def test_closure_includes_transitive_schema_ref_target(tmp_path) -> None:
    files = _basic_files(
        **{
            "references/run.input.schema.json": json.dumps(
                {"$ref": "shared.schema.json"}
            ),
            "references/shared.schema.json": _object_schema(
                {"arg": {"type": "string"}}, additionalProperties=False
            ),
        }
    )
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=files
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        assert "references/shared.schema.json" in _snapshot_keys(
            store, instance.instance_id
        )
        # The method's input schema is rebuilt from the pinned bytes.
        method = runtime.list_methods(instance.instance_id)[0]
        assert method.input_schema == {"$ref": "shared.schema.json"}

        (skill_dir / "references" / "shared.schema.json").write_text(
            _object_schema({"arg": {"type": "integer"}}), encoding="utf-8"
        )
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.verify_definition(instance.instance_id)
        assert excinfo.value.code == ERROR_DEFINITION_CHANGED


def test_closure_includes_transitive_markdown_links(tmp_path) -> None:
    files = _basic_files(
        **{
            "references/guide.md": "# Guide\n\nSee [the deep page](deep.md).\n",
            "references/deep.md": "# Deep\n",
        }
    )
    skill_dir = _write_skill(
        tmp_path / "skills",
        "demo",
        manifest=_basic_manifest(),
        body="# Body\n\nRead [the guide](references/guide.md) first.\n",
        files=files,
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        keys = _snapshot_keys(store, instance.instance_id)
        assert "references/guide.md" in keys
        assert "references/deep.md" in keys

        (skill_dir / "references" / "deep.md").write_text(
            "# Deep, edited\n", encoding="utf-8"
        )
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.verify_definition(instance.instance_id)
        assert excinfo.value.code == ERROR_DEFINITION_CHANGED


def test_closure_missing_markdown_link_target_fails_create(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills",
        "demo",
        manifest=_basic_manifest(),
        body="# Body\n\nSee [missing](references/not-there.md).\n",
        files=_basic_files(),
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_closure_markdown_link_escape_fails_create(tmp_path) -> None:
    skills_root = tmp_path / "skills"
    (tmp_path / "outside.md").write_text("# Outside\n", encoding="utf-8")
    skill_dir = _write_skill(
        skills_root,
        "demo",
        manifest=_basic_manifest(),
        body="# Body\n\nSee [outside](../../outside.md).\n",
        files=_basic_files(),
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_update_state_blocked_when_definition_changed(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        (skill_dir / "references" / "run.md").write_text(
            "# Run, edited\n", encoding="utf-8"
        )
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.update_state(
                instance.instance_id,
                {"count": 3, "note": None},
                expected_revision=1,
            )
        assert excinfo.value.code == ERROR_DEFINITION_CHANGED
        # The blocked write left the stored state untouched.
        assert runtime.get_state(instance.instance_id).state == {
            "count": 0,
            "note": None,
        }


def test_list_methods_comes_from_snapshot_not_disk(tmp_path) -> None:
    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(str(skill_dir), session_id=session_id)
        # Editing the source on disk must not change what the pinned
        # snapshot reports (and reads do not re-verify the closure).
        (skill_dir / "references" / "run.md").write_text(
            "# Run, edited\n", encoding="utf-8"
        )
        methods = runtime.list_methods(instance.instance_id)
        assert [m.name for m in methods] == ["run"]
        assert methods[0].input_schema == {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }


# ------------------------------
# Pinned-schema initial-state validation
# ------------------------------


def test_create_validates_initial_state_against_pinned_schema(
    tmp_path, monkeypatch
) -> None:
    # Regression (Codex P2 on PR #618): create() validated
    # state.initial against definition.state_schema_validation --
    # the schema PR1 resolved during its own earlier read of the
    # files -- while the definition snapshot pinned a separate,
    # later read. If the state schema file changed between the two
    # reads, the initial state was checked against a different root
    # schema than the pinned one, contrary to design 6/6.1. The
    # validation schema is now derived from the pinned snapshot
    # bytes, so the pinned schema governs: here the file is
    # rewritten right after PR1 validation (the basic schema accepts
    # the initial state) with a schema the initial state violates,
    # and create() must reject it and create no record.
    import uagent.runtime.skill_object_runtime as runtime_module

    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    pinned_schema = _object_schema(
        {"count": {"type": "string"}, "note": {"type": ["string", "null"]}},
        required=["count"],
        additionalProperties=False,
    )
    real_validate = runtime_module.validate_object_skill

    def validate_then_rewrite(skill_dir_arg, *, roots=None):
        result = real_validate(skill_dir_arg, roots=roots)
        (Path(skill_dir_arg) / "references" / "state.schema.json").write_text(
            pinned_schema, encoding="utf-8"
        )
        return result

    monkeypatch.setattr(runtime_module, "validate_object_skill", validate_then_rewrite)
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert any(
            issue.code == "initial_state_invalid" for issue in excinfo.value.issues
        )
        assert store.list_skill_object_instances(session_id) == []


def test_create_rejects_state_key_redeclared_after_validation(
    tmp_path, monkeypatch
) -> None:
    # Regression (Codex P2 on PR #620): the pinned derivation
    # reproduced PR1's state.add merge result but not PR1's
    # inheritance-conflict checks, reasoning they had already run
    # at validation time. That fails for exactly the case the
    # pinned derivation exists for -- content that changed after
    # validation: here the child's additions schema is rewritten
    # right after PR1 validation to redeclare the parent's integer
    # "count" property in weakened form ("count": {}), and the
    # unchecked pinned merge silently let it overwrite the parent's
    # constraint, so creation succeeded with a weakened persisted
    # validation schema. The pinned derivation now reapplies PR1's
    # checks to the pinned documents, so create() must fail with
    # state_key_redeclared and create no record.
    import uagent.runtime.skill_object_runtime as runtime_module

    skills_root = tmp_path / "skills"
    _state_parent(skills_root)
    child = _state_child(
        skills_root, "state-child", add_initial={"label": "x", "count": 5}
    )
    weakened_additions = _object_schema(
        {"label": {"type": "string"}, "count": {}},
        additionalProperties=False,
    )
    real_validate = runtime_module.validate_object_skill

    def validate_then_rewrite(skill_dir_arg, *, roots=None):
        result = real_validate(skill_dir_arg, roots=roots)
        (Path(skill_dir_arg) / "references" / "state-add.schema.json").write_text(
            weakened_additions, encoding="utf-8"
        )
        return result

    monkeypatch.setattr(runtime_module, "validate_object_skill", validate_then_rewrite)
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(child), session_id=session_id, roots=[str(skills_root)])
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert any(
            issue.code == "state_key_redeclared" for issue in excinfo.value.issues
        )
        assert store.list_skill_object_instances(session_id) == []


def test_create_rejects_state_add_without_parent_after_validation(
    tmp_path, monkeypatch
) -> None:
    # Regression (same class as the state_key_redeclared fix above):
    # PR1 reports state_add_without_parent when a skill with no
    # parent declares a bare state.add, but the pinned derivation
    # did not mirror that root-level check. Here a root manifest is
    # rewritten right after PR1 validation to replace its state
    # block with a bare state.add; the unmirrored derivation read
    # that as "no state schema" and creation succeeded, where PR1
    # would have rejected the same pinned manifest outright. The
    # pinned derivation now reapplies the check to the pinned
    # manifest, so create() must fail with
    # state_add_without_parent and create no record.
    import uagent.runtime.skill_object_runtime as runtime_module

    skill_dir = _write_skill(
        tmp_path / "skills", "demo", manifest=_basic_manifest(), files=_basic_files()
    )
    rewritten = _basic_manifest()
    rewritten["state"] = {
        "add": {
            "schema": "references/state.schema.json",
            "initial": {"count": 0, "note": None},
        }
    }
    real_validate = runtime_module.validate_object_skill

    def validate_then_rewrite(skill_dir_arg, *, roots=None):
        result = real_validate(skill_dir_arg, roots=roots)
        (Path(skill_dir_arg) / "uag-object.json").write_text(
            json.dumps(rewritten), encoding="utf-8"
        )
        return result

    monkeypatch.setattr(runtime_module, "validate_object_skill", validate_then_rewrite)
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(str(skill_dir), session_id=session_id)
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert any(
            issue.code == "state_add_without_parent" for issue in excinfo.value.issues
        )
        assert store.list_skill_object_instances(session_id) == []


def _state_parent(root: Path, *, delegating: bool = False) -> Path:
    files = {
        "references/state.schema.json": _object_schema(
            {"count": {"type": "integer"}},
            required=["count"],
            additionalProperties=False,
        )
    }
    if delegating:
        files = {
            "references/state.schema.json": json.dumps(
                {"$ref": "state-body.schema.json"}
            ),
            "references/state-body.schema.json": files["references/state.schema.json"],
        }
    return _write_skill(
        root,
        "state-parent",
        manifest={
            "schema": "uag-object-skill/v1",
            "state": {
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            },
        },
        files=files,
    )


def _state_child(root: Path, name: str, *, add_initial: dict) -> Path:
    return _write_skill(
        root,
        name,
        manifest={
            "schema": "uag-object-skill/v1",
            "extends": "state-parent",
            "state": {
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": add_initial,
                }
            },
        },
        files={
            "references/state-add.schema.json": _object_schema(
                {"label": {"type": "string"}}, additionalProperties=False
            )
        },
    )


def test_create_with_state_add_inheritance_uses_merged_pinned_schema(
    tmp_path,
) -> None:
    # The pinned derivation must reproduce PR1's state.add merge:
    # the merged initial state below is valid only under the merged
    # schema (the parent alone rejects "label" as an additional
    # property; the additions alone reject "count").
    skills_root = tmp_path / "skills"
    _state_parent(skills_root)
    child = _state_child(
        skills_root, "state-child", add_initial={"label": "x", "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(
            str(child), session_id=session_id, roots=[str(skills_root)]
        )
        assert instance.state == {"count": 5, "label": "x"}

    bad_child = _state_child(
        skills_root, "state-child-bad", add_initial={"label": 3, "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(
                str(bad_child), session_id=session_id, roots=[str(skills_root)]
            )
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_create_with_symlinked_parent_skill_md_uses_pinned_schema(
    tmp_path,
) -> None:
    # Regression: a parent skill whose SKILL.md is an in-root
    # symlink pins the resolved target path in the snapshot (PR1's
    # containment resolution), so the entry key is
    # ``state-parent:description.md``, not ``state-parent:SKILL.md``.
    # The pinned chain derivation used to require the literal key
    # and rejected the otherwise valid definition with "the pinned
    # snapshot has no SKILL.md"; it now follows the resolved
    # document identity the snapshot builder records on the entry.
    skills_root = tmp_path / "skills"
    parent = _state_parent(skills_root)
    skill_md = parent / "SKILL.md"
    description = parent / "description.md"
    description.write_bytes(skill_md.read_bytes())
    skill_md.unlink()
    try:
        os.symlink("description.md", skill_md)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    child = _state_child(
        skills_root, "state-child", add_initial={"label": "x", "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(
            str(child), session_id=session_id, roots=[str(skills_root)]
        )
        assert instance.state == {"count": 5, "label": "x"}

    # The merged pinned schema is really applied, not skipped: an
    # initial state that violates it is rejected and creates nothing.
    bad_child = _state_child(
        skills_root, "state-child-bad", add_initial={"label": 3, "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(
                str(bad_child), session_id=session_id, roots=[str(skills_root)]
            )
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_create_with_non_utf8_parent_skill_md_body_uses_pinned_schema(
    tmp_path,
) -> None:
    # Regression: a parent skill whose SKILL.md body contains a
    # non-UTF-8 byte is accepted by PR1 validation, because the
    # skill loader decodes Markdown with UTF-8 replacement
    # (_read_text_file). The pinned chain derivation decoded the
    # pinned bytes strictly and rejected the same definition in
    # create() with state_schema_invalid; it now uses the same
    # replacement policy, so only the frontmatter has to parse.
    skills_root = tmp_path / "skills"
    parent = _state_parent(skills_root)
    with open(parent / "SKILL.md", "ab") as f:
        f.write(b"caf\xe9\n")
    child = _state_child(
        skills_root, "state-child", add_initial={"label": "x", "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(
            str(child), session_id=session_id, roots=[str(skills_root)]
        )
        assert instance.state == {"count": 5, "label": "x"}

    # The merged pinned schema is really applied, not skipped: an
    # initial state that violates it is rejected and creates nothing.
    bad_child = _state_child(
        skills_root, "state-child-bad", add_initial={"label": 3, "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        with pytest.raises(SkillObjectError) as excinfo:
            runtime.create(
                str(bad_child), session_id=session_id, roots=[str(skills_root)]
            )
        assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
        assert store.list_skill_object_instances(session_id) == []


def test_create_with_delegating_parent_state_schema_and_additions(
    tmp_path,
) -> None:
    # The parent state schema delegates wholesale to a $ref; PR1
    # resolves the delegation before merging state.add additions
    # (otherwise the additions stay invisible to the referenced
    # schema's additionalProperties and a valid merged initial state
    # is rejected). The pinned derivation must resolve it the same
    # way from the pinned bytes.
    skills_root = tmp_path / "skills"
    _state_parent(skills_root, delegating=True)
    child = _state_child(
        skills_root, "state-child", add_initial={"label": "x", "count": 5}
    )
    store, runtime, session_id = _runtime(tmp_path)
    with store:
        instance = runtime.create(
            str(child), session_id=session_id, roots=[str(skills_root)]
        )
        assert instance.state == {"count": 5, "label": "x"}
