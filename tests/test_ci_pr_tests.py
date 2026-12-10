"""scripts/ci_pr_tests.py: PR test selection and full-suite sharding."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def ci():
    spec = importlib.util.spec_from_file_location(
        "ci_pr_tests", _ROOT / "scripts" / "ci_pr_tests.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _repo_cwd(monkeypatch):
    # Mapped tests are checked relative to the repository root.
    monkeypatch.chdir(_ROOT)


# --- plan ------------------------------------------------------------------


def test_mapped_a2a_change_selects_the_a2a_tests(ci):
    tests, reason = ci.plan(["src/uagent/a2a/server.py"])
    assert reason is None
    assert tests == sorted(ci.a2a_server_tests)


def test_locale_change_selects_the_locale_tests(ci):
    tests, reason = ci.plan(["src/uagent/locales/ja/LC_MESSAGES/uag.po"])
    assert reason is None
    assert tests == sorted(ci.locale_tests)


@pytest.mark.parametrize(
    "path",
    [
        "src/uagent/tools/skills_read_file_tool.py",
        "src/uagent/tools/skill_history.py",
        "src/uagent/tools/agent_skills_shared.py",
    ],
)
def test_skill_sources_select_the_skill_tests(ci, path):
    tests, reason = ci.plan([path])
    assert reason is None
    assert tests == sorted(set(ci.skills_tests))


def test_skill_tool_json_adds_the_locale_tests(ci):
    tests, reason = ci.plan(["src/uagent/tools/skills_read_file_tool.json"])
    assert reason is None
    assert set(tests) == set(ci.skills_tests) | set(ci.locale_tests)


@pytest.mark.parametrize(
    "path",
    [
        "src/uagent/util_message.py",
        "src/uagent/util_cmd_session.py",
        "src/uagent/hooks_engine.py",
    ],
)
def test_wide_reaching_modules_run_the_full_suite(ci, path):
    tests, reason = ci.plan([path])
    assert tests is None
    assert "no reviewed test mapping" in reason


def test_unmapped_paths_run_the_full_suite(ci):
    assert ci.plan(["src/uagent/tools/read_file_tool.json"])[1].startswith(
        "unclassified"
    )
    assert ci.plan(["scripts/ci_pr_tests.py"])[1].startswith("unclassified")
    assert ci.plan(["tests/test_missing_file_xyz.py"])[1].startswith(
        "changed test is absent"
    )


def test_documentation_and_ci_only_fall_back_to_the_full_suite(ci):
    tests, reason = ci.plan(["README.md", ".github/workflows/ci.yml"])
    assert tests is None
    assert reason == "no changed-area tests were selected"


def test_changed_tests_are_added_to_the_selection(ci):
    tests, reason = ci.plan(
        ["src/uagent/a2a/server.py", "tests/test_ci_pr_tests.py", "docs/X.md"]
    )
    assert reason is None
    assert "tests/test_ci_pr_tests.py" in tests


def test_every_mapped_test_exists(ci):
    mapped = set(ci.a2a_server_tests) | set(ci.locale_tests) | set(ci.skills_tests)
    for tests in ci.source_tests.values():
        mapped.update(tests)
    missing = sorted(t for t in mapped if not (_ROOT / t).is_file())
    assert missing == []


def test_every_skill_source_exists(ci):
    missing = [p for p in ci._SKILL_SOURCES if not (_ROOT / p).is_file()]
    assert missing == []


# --- collection parsing ------------------------------------------------------


def test_parse_node_ids(ci):
    output = (
        "tests/test_a.py::test_one\n"
        "tests/test_a.py::test_two[x-1]\n"
        "tests/sub/test_b.py::TestC::test_d\n"
        "\n3 tests collected in 0.1s\n"
    )
    assert ci.parse_collection(output) == {
        "tests/test_a.py": 2,
        "tests/sub/test_b.py": 1,
    }


def test_parse_per_file_counts(ci):
    output = "tests/test_a.py: 4\nscripts/x_test.py: 1\n\n5 tests collected\n"
    assert ci.parse_collection(output) == {
        "tests/test_a.py": 4,
        "scripts/x_test.py": 1,
    }


# --- sharding ----------------------------------------------------------------


def test_shards_cover_every_file_exactly_once(ci):
    counts = {f"tests/test_{i:03d}.py": (i * 7) % 23 + 1 for i in range(200)}
    shards = ci.shard_files(counts, 4)
    flat = [path for shard in shards for path in shard]
    assert sorted(flat) == sorted(counts)
    assert len(flat) == len(set(flat))


def test_shards_are_balanced_and_deterministic(ci):
    counts = {f"tests/test_{i:03d}.py": (i * 7) % 23 + 1 for i in range(200)}
    shards = ci.shard_files(counts, 4)
    loads = [sum(counts[p] for p in shard) for shard in shards]
    assert max(loads) - min(loads) <= max(counts.values())
    assert ci.shard_files(dict(reversed(list(counts.items()))), 4) == shards


def test_more_shards_than_files_leaves_some_empty(ci):
    shards = ci.shard_files({"tests/test_a.py": 3}, 4)
    assert shards == [["tests/test_a.py"], [], [], []]
