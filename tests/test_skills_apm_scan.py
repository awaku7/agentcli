"""Tests for APM skill discovery in skills_apm_tool.

APM materializes packages below apm_modules/ at different depths
depending on the dependency kind: aliased packages flat, git packages
as <owner>/<repo>, Azure DevOps as <org>/<project>/<repo>, and local
packages under _local/. Discovery must find every layout.
"""

from __future__ import annotations

import os

from uagent.tools.skills_apm_tool import _scan_apm_skills


def _write_skill(base: str, package_parts: list[str], skill: str, name: str) -> str:
    skill_dir = os.path.join(
        base, "apm_modules", *package_parts, ".apm", "skills", skill
    )
    os.makedirs(skill_dir)
    with open(os.path.join(skill_dir, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write(f"---\nname: {name}\ndescription: Test skill {name}.\n---\n\nBody.\n")
    return skill_dir


def test_scan_finds_flat_package(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["pkg-a"], "skill-one", "skill-one")

    found = _scan_apm_skills(root)

    assert len(found) == 1
    assert found[0]["name"] == "skill-one"
    assert found[0]["package"] == "pkg-a"


def test_scan_finds_nested_github_package(tmp_path):
    root = str(tmp_path)
    skill_dir = _write_skill(
        root, ["awaku7", "uag-skills"], "apk-analysis", "apk-analysis"
    )

    found = _scan_apm_skills(root)

    assert len(found) == 1
    assert found[0]["name"] == "apk-analysis"
    assert found[0]["package"] == "awaku7/uag-skills"
    assert found[0]["path"] == skill_dir


def test_scan_finds_mixed_layouts(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["pkg-a"], "skill-one", "skill-one")
    _write_skill(root, ["owner", "repo"], "skill-two", "skill-two")

    found = _scan_apm_skills(root)

    # Results are ordered by package name across layouts.
    assert [s["name"] for s in found] == ["skill-two", "skill-one"]
    assert [s["package"] for s in found] == ["owner/repo", "pkg-a"]


def test_scan_skips_owner_dir_without_packages(tmp_path):
    root = str(tmp_path)
    os.makedirs(os.path.join(root, "apm_modules", "someone", "empty"))

    assert _scan_apm_skills(root) == []


def test_scan_skips_skill_dir_without_skill_md(tmp_path):
    root = str(tmp_path)
    os.makedirs(
        os.path.join(root, "apm_modules", "owner", "repo", ".apm", "skills", "bare")
    )

    assert _scan_apm_skills(root) == []


def test_scan_flat_package_wins_over_nested(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["pkg-a"], "skill-one", "skill-one")
    _write_skill(root, ["pkg-a", "sub"], "skill-two", "skill-two")

    found = _scan_apm_skills(root)

    assert [s["name"] for s in found] == ["skill-one"]
    assert found[0]["package"] == "pkg-a"


def test_scan_missing_apm_modules(tmp_path):
    assert _scan_apm_skills(str(tmp_path)) == []


def test_scan_finds_local_package(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["_local", "my-pkg"], "skill-one", "skill-one")

    found = _scan_apm_skills(root)

    assert len(found) == 1
    assert found[0]["package"] == "_local/my-pkg"


def test_scan_finds_transitive_local_package(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["_local", "0123abcd4567", "my-pkg"], "skill-one", "skill-one")

    found = _scan_apm_skills(root)

    assert len(found) == 1
    assert found[0]["package"] == "_local/0123abcd4567/my-pkg"


def test_scan_finds_azure_devops_package(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["org", "project", "repo"], "skill-one", "skill-one")

    found = _scan_apm_skills(root)

    assert len(found) == 1
    assert found[0]["package"] == "org/project/repo"


def test_scan_ignores_packages_deeper_than_apm_placements(tmp_path):
    root = str(tmp_path)
    _write_skill(root, ["a", "b", "c", "d"], "skill-one", "skill-one")

    assert _scan_apm_skills(root) == []
