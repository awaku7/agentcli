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


# --- duration-based balancing ------------------------------------------------


def test_weights_use_recorded_seconds_and_estimate_unknown_files(ci):
    counts = {"tests/test_a.py": 10, "tests/test_b.py": 10, "tests/test_new.py": 4}
    durations = {"tests/test_a.py": 30.0, "tests/test_b.py": 10.0}
    weights = ci.file_weights(counts, durations)
    assert weights["tests/test_a.py"] == 30.0
    assert weights["tests/test_b.py"] == 10.0
    # 40 s over 20 known tests = 2 s per test.
    assert weights["tests/test_new.py"] == pytest.approx(8.0)


def test_weights_fall_back_to_counts_without_a_record(ci):
    counts = {"tests/test_a.py": 3, "tests/test_b.py": 5}
    assert ci.file_weights(counts, {}) == {
        "tests/test_a.py": 3.0,
        "tests/test_b.py": 5.0,
    }
    assert ci.file_weights(counts, {"tests/gone.py": 9.0}) == {
        "tests/test_a.py": 3.0,
        "tests/test_b.py": 5.0,
    }


def test_durations_rebalance_a_slow_file(ci):
    # By count the slow file looks small; by time it needs a shard alone.
    counts = {"tests/test_slow.py": 2, **{f"tests/test_{i}.py": 10 for i in range(6)}}
    durations = {
        "tests/test_slow.py": 300.0,
        **{f"tests/test_{i}.py": 20.0 for i in range(6)},
    }
    shards = ci.shard_files(counts, 4, durations)
    assert ["tests/test_slow.py"] in shards
    flat = sorted(p for part in shards for p in part)
    assert flat == sorted(counts)


def test_load_durations_tolerates_bad_records(ci, tmp_path):
    path = tmp_path / "d.json"
    assert ci.load_durations(path) == {}
    path.write_text("not json", encoding="utf-8")
    assert ci.load_durations(path) == {}
    path.write_text(
        '{"files": {"tests/a.py": 1.5, "tests/b.py": "x", "tests/c.py": -1, "tests/d.py": true}}',
        encoding="utf-8",
    )
    assert ci.load_durations(path) == {"tests/a.py": 1.5}


def _junit(path, cases):
    body = "".join(
        f'<testcase classname="c" name="n{i}" file="{f}" time="{t}"/>'
        for i, (f, t) in enumerate(cases)
    )
    path.write_text(
        f'<testsuites><testsuite name="pytest">{body}</testsuite></testsuites>',
        encoding="utf-8",
    )


def test_junit_seconds_are_summed_per_file(ci, tmp_path):
    _junit(
        tmp_path / "shard-1.xml", [("tests/test_a.py", 1.5), ("tests/test_a.py", 0.5)]
    )
    _junit(tmp_path / "shard-2.xml", [("tests/test_b.py", 2.0)])
    (tmp_path / "broken.xml").write_text("<oops", encoding="utf-8")
    assert ci.junit_file_seconds(sorted(tmp_path.glob("*.xml"))) == {
        "tests/test_a.py": 2.0,
        "tests/test_b.py": 2.0,
    }


def test_durations_command_writes_the_record(ci, tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    _junit(reports / "shard-1.xml", [("tests/test_a.py", 1.234)])
    output = tmp_path / "out.json"
    assert ci.main(["durations", str(reports), "--output", str(output)]) == 0
    assert ci.load_durations(output) == {"tests/test_a.py": 1.23}
    assert (
        ci.main(["durations", str(tmp_path / "missing"), "--output", str(output)]) == 1
    )


def test_refreshed_durations_do_not_change_the_selection(ci):
    tests, reason = ci.plan([str(ci.DURATIONS_PATH), "src/uagent/a2a/server.py"])
    assert reason is None
    assert tests == sorted(ci.a2a_server_tests)
