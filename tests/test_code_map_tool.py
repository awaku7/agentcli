from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from uagent.tools.code_map_tool import _tree_to_mermaid, run_tool


def _json_result(raw: str, *, load_saved: bool = True) -> dict:
    result = json.loads(raw)
    if load_saved and result.get("saved_files"):
        return json.loads(Path(result["saved_files"][0]).read_text(encoding="utf-8"))
    return result


def test_code_map_reports_progress_through_shared_status_callback(
    monkeypatch, tmp_path: Path
) -> None:
    import uagent.tools.context as tool_context
    import uagent.tools.code_map_impl.runner as code_map_runner

    class FakeClock:
        now = 0.0

        def monotonic(self) -> float:
            self.now += 0.5
            return self.now

    monkeypatch.setattr(
        code_map_runner, "time", SimpleNamespace(monotonic=FakeClock().monotonic)
    )
    statuses: list[tuple[bool, str]] = []
    monkeypatch.setattr(
        tool_context,
        "get_callbacks",
        lambda: SimpleNamespace(
            set_status=lambda busy, label: statuses.append((busy, label))
        ),
    )
    project = tmp_path / "project"
    project.mkdir()
    for index in range(25):
        (project / f"module_{index}.py").write_text(
            f"def function_{index}():\n    return {index}\n", encoding="utf-8"
        )

    run_tool(
        {
            "path": str(project),
            "format": "json",
            "include_relations": False,
            "output_dir": str(tmp_path / "output"),
        }
    )

    labels = [label for busy, label in statuses if busy]
    assert labels[0] == "tool:code_map:Discovering project files"
    assert "tool:code_map:Collecting source files" in labels
    symbol_updates = [label for label in labels if "Extracting symbols" in label]
    assert symbol_updates
    assert any("25/25 (100%)" in label for label in symbol_updates)
    assert len(symbol_updates) == 13
    assert labels[-1] == "tool:code_map:Saving output"


def test_python_relative_imports_and_source_lines(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    (project / "pkg" / "sub").mkdir(parents=True)
    (project / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (project / "pkg" / "sub" / "__init__.py").write_text("", encoding="utf-8")
    (project / "pkg" / "a.py").write_text("from . import b\n", encoding="utf-8")
    (project / "pkg" / "b.py").write_text("def target():\n    pass\n", encoding="utf-8")
    (project / "pkg" / "sub" / "c.py").write_text(
        "from .. import b\n", encoding="utf-8"
    )

    result = _json_result(
        run_tool(
            {
                "path": str(project),
                "format": "json",
                "include_relations": True,
            }
        )
    )

    relations = result["relations"]
    a_path = str((project / "pkg" / "a.py").resolve())
    c_path = str((project / "pkg" / "sub" / "c.py").resolve())
    b_path = str((project / "pkg" / "b.py").resolve())
    assert {r["source"] for r in relations if r["target"] == b_path} == {
        a_path,
        c_path,
    }
    assert all(r["source_line"] == 1 for r in relations)


def test_python_src_layout_absolute_import(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    package = project / "src" / "pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "a.py").write_text("import pkg.b\n", encoding="utf-8")
    (package / "b.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )

    assert any(
        relation["target"] == str((package / "b.py").resolve())
        for relation in result["relations"]
    )


def test_project_only_does_not_fallback_to_full_scan(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\nname='demo'\n", encoding="utf-8"
    )
    (project / "src.py").write_text("def source():\n    pass\n", encoding="utf-8")
    (project / "unrelated.py").write_text(
        "def unrelated():\n    pass\n", encoding="utf-8"
    )

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "project_only": True})
    )

    assert result["files"] == []
    assert result["total_files"] == 0


def test_mixed_project_types_are_combined(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    (project / "py").mkdir(parents=True)
    (project / "js" / "src").mkdir(parents=True)
    (project / "py" / "pyproject.toml").write_text(
        "[project]\nname='demo'\n", encoding="utf-8"
    )
    (project / "py" / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "js" / "package.json").write_text("{}\n", encoding="utf-8")
    (project / "js" / "src" / "module.js").write_text(
        "const value = 1;\n", encoding="utf-8"
    )

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "project_only": True})
    )
    paths = {entry["relative_path"].replace("\\", "/") for entry in result["files"]}
    assert "py/module.py" in paths
    assert "js/src/module.js" in paths


def test_vcxproj_project_only_collects_native_sources_and_references(
    repo_tmp_path: Path,
) -> None:
    project = repo_tmp_path / "native"
    (project / "src").mkdir(parents=True)
    (project / "include").mkdir()
    (project / "src" / "main.cpp").write_text(
        '#include "../include/main.h"\nint main() { return 0; }\n', encoding="utf-8"
    )
    (project / "include" / "main.h").write_text("int main();\n", encoding="utf-8")
    (project / "unrelated.cs").write_text("class Unrelated {}\n", encoding="utf-8")
    (project / "Native.vcxproj").write_text(
        '<Project DefaultTargets="Build" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">\n'
        "  <ItemGroup>\n"
        '    <ClCompile Include="src\\main.cpp" />\n'
        '    <ClInclude Include="include\\main.h" />\n'
        "  </ItemGroup>\n"
        "  <PropertyGroup><PlatformToolset>v143</PlatformToolset></PropertyGroup>\n"
        "</Project>\n",
        encoding="utf-8",
    )

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "project_only": True})
    )
    paths = {entry["relative_path"].replace("\\", "/") for entry in result["files"]}
    assert result["project"]["type"] == "visual-cpp"
    assert any(
        Path(value).name == "Native.vcxproj" for value in result["project"]["files"]
    )
    assert {"src/main.cpp", "include/main.h"}.issubset(paths)
    assert "unrelated.cs" not in paths


def test_solution_discovers_vcxproj_and_slnx_projects(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "solution"
    (project / "cpp").mkdir(parents=True)
    (project / "cpp" / "app.cpp").write_text(
        "int app() { return 0; }\n", encoding="utf-8"
    )
    (project / "cpp" / "app.vcxproj").write_text(
        '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">'
        '<ItemGroup><ClCompile Include="app.cpp" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    (project / "app.sln").write_text(
        "Microsoft Visual Studio Solution File, Format Version 12.00\n"
        'Project("{TYPE}") = "App", "cpp\\app.vcxproj", "{APP}"\n'
        "EndProject\n",
        encoding="utf-8",
    )
    result = _json_result(
        run_tool({"path": str(project), "format": "json", "project_only": True})
    )
    assert any(value.endswith("app.vcxproj") for value in result["project"]["files"])
    assert any(
        entry["relative_path"].replace("\\", "/") == "cpp/app.cpp"
        for entry in result["files"]
    )

    (project / "app.sln").unlink()
    (project / "app.slnx").write_text(
        '<Solution><Project Path="cpp\\app.vcxproj" Name="App" /></Solution>',
        encoding="utf-8",
    )
    result = _json_result(
        run_tool({"path": str(project), "format": "json", "project_only": True})
    )
    assert any(value.endswith("app.slnx") for value in result["project"]["files"])
    assert any(
        entry["relative_path"].replace("\\", "/") == "cpp/app.cpp"
        for entry in result["files"]
    )


def test_go_module_relation_and_line_number(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    (project / "cmd").mkdir(parents=True)
    (project / "lib").mkdir()
    (project / "go.mod").write_text("module example.com/demo\n", encoding="utf-8")
    (project / "cmd" / "main.go").write_text(
        'package main\n\nimport "example.com/demo/lib"\n', encoding="utf-8"
    )
    (project / "lib" / "lib.go").write_text("package lib\n", encoding="utf-8")

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )
    assert result["relations"] == [
        {
            "type": "import",
            "source": str((project / "cmd" / "main.go").resolve()),
            "target": str((project / "lib" / "lib.go").resolve()),
            "source_line": 3,
            "module": "example.com/demo/lib",
        }
    ]


def test_output_files_do_not_overwrite(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    output = repo_tmp_path / "output"
    project.mkdir()
    (project / "main.py").write_text("def main():\n    pass\n", encoding="utf-8")

    first = json.loads(
        run_tool({"path": str(project), "format": "json", "output_dir": str(output)})
    )
    second = json.loads(
        run_tool({"path": str(project), "format": "json", "output_dir": str(output)})
    )
    first_path = Path(first["saved_files"][0])
    second_path = Path(second["saved_files"][0])
    assert first_path != second_path
    assert first_path.read_text(encoding="utf-8")
    assert second_path.read_text(encoding="utf-8")


def test_mermaid_special_characters_are_escaped() -> None:
    mermaid = _tree_to_mermaid(
        [
            {
                "name": 'a"b|c&d<e>f',
                "type": "file",
                "path": "ignored",
            }
        ]
    )
    assert mermaid.startswith("graph TD")
    assert "&quot;" in mermaid
    assert "&#124;" in mermaid
    assert "&amp;" in mermaid
    assert "&lt;" in mermaid
    assert "&gt;" in mermaid


def test_invalid_input_and_ontology_default_relations(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    project.mkdir()
    (project / "a.py").write_text("import b\n", encoding="utf-8")
    (project / "b.py").write_text("VALUE = 1\n", encoding="utf-8")

    invalid = _json_result(run_tool({"path": str(project), "depth": -1}))
    assert invalid == {"ok": False, "error": "depth must be >= 0"}

    ontology = _json_result(run_tool({"path": str(project), "format": "ontology"}))
    assert any(node.get("@type") == "uag:ImportRelation" for node in ontology["@graph"])


def test_empty_and_missing_directories(repo_tmp_path: Path) -> None:
    empty = repo_tmp_path / "empty"
    empty.mkdir()
    result = _json_result(run_tool({"path": str(empty), "format": "json"}))
    assert result["ok"] is True
    assert result["total_files"] == 0

    missing = _json_result(
        run_tool({"path": str(repo_tmp_path / "missing"), "format": "json"})
    )
    assert missing["ok"] is False


def test_vba_and_lotusscript_support(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "legacy"
    project.mkdir()
    (project / "main.bas").write_text(
        'Attribute VB_Name = "Main"\nPublic Sub RunReport()\nEnd Sub\n',
        encoding="utf-8",
    )
    (project / "agent.lss").write_text(
        'Use "helper"\nFunction BuildAgent()\nEnd Function\n',
        encoding="utf-8",
    )
    (project / "helper.lss").write_text(
        "Function Helper()\nEnd Function\n", encoding="utf-8"
    )

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )
    languages = {entry["relative_path"]: entry["language"] for entry in result["files"]}
    assert languages["main.bas"] == "VBA"
    assert languages["agent.lss"] == "LotusScript"
    assert any(
        symbol["name"] == "RunReport"
        for entry in result["files"]
        for symbol in entry.get("symbols", [])
    )
    assert any(
        relation["target"] == str((project / "helper.lss").resolve())
        for relation in result["relations"]
    )


def test_project_types_lists_all_detected_types(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "Cargo.toml").write_text("[package]\nname='demo'\n", encoding="utf-8")
    (project / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    (project / "package.json").write_text("{}\n", encoding="utf-8")
    (project / "pyproject.toml").write_text(
        "[project]\nname='demo'\n", encoding="utf-8"
    )
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "project_only": True})
    )
    # Detection order is fixed: rust before node before python. The
    # single "type" stays the first detected one.
    assert result["project"]["type"] == "rust"
    assert result["project"]["project_types"] == ["rust", "node", "python"]

    ontology = _json_result(run_tool({"path": str(project), "format": "ontology"}))
    project_nodes = [
        node for node in ontology["@graph"] if node.get("@type") == "uag:Project"
    ]
    assert len(project_nodes) == 1
    assert project_nodes[0]["uag:project_type"] == "rust"
    assert project_nodes[0]["uag:project_types"] == ["rust", "node", "python"]


def test_project_types_single_type_and_no_project(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        "[project]\nname='demo'\n", encoding="utf-8"
    )
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = _json_result(run_tool({"path": str(project), "format": "json"}))
    assert result["project"]["type"] == "python"
    assert result["project"]["project_types"] == ["python"]

    plain = repo_tmp_path / "plain"
    plain.mkdir()
    (plain / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    result = _json_result(run_tool({"path": str(plain), "format": "json"}))
    assert result["project"] is None


# Keep the test module free of generated code-map artifacts.


def test_pyproject_dependencies_are_extracted(repo_tmp_path: Path) -> None:
    project = repo_tmp_path / "project"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        "[project]\n"
        "name = 'demo'\n"
        "dependencies = [\n"
        "  'requests>=2.0',\n"
        "  'uvicorn[standard]>=0.20; python_version > \"3.8\"',\n"
        "]\n"
        "[project.optional-dependencies]\n"
        "test = ['pytest>=8', 'pytest>=7; python_version < \"3.12\"']\n"
        "docs = ['sphinx']\n"
        "[dependency-groups]\n"
        "dev = ['ruff==0.1', {include-group = 'test'}]\n",
        encoding="utf-8",
    )
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )
    deps = [dep for dep in result["project"]["dependencies"] if dep["manager"] == "pip"]
    by_name = {}
    for dep in deps:
        by_name.setdefault(dep["name"], []).append(dep)
    assert by_name["requests"][0]["version"] == ">=2.0"
    assert by_name["requests"][0]["requirement"] == "requests>=2.0"
    assert "group" not in by_name["requests"][0]
    uvicorn = by_name["uvicorn"][0]
    assert uvicorn["version"] == ">=0.20"
    assert uvicorn["requirement"] == 'uvicorn[standard]>=0.20; python_version > "3.8"'
    # Same package under different conditions is not collapsed.
    pytest_reqs = {dep["requirement"] for dep in by_name["pytest"]}
    assert pytest_reqs == {"pytest>=8", 'pytest>=7; python_version < "3.12"'}
    assert all(dep["group"] == "test" for dep in by_name["pytest"])
    assert by_name["sphinx"][0]["group"] == "docs"
    # dependency-groups entries keep their group; include-group is skipped.
    assert by_name["ruff"][0]["group"] == "dev"
    assert by_name["ruff"][0]["version"] == "==0.1"


def test_pyproject_invalid_toml_yields_no_pip_dependencies(
    repo_tmp_path: Path,
) -> None:
    project = repo_tmp_path / "project"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        "[project\nname = 'broken'\n", encoding="utf-8"
    )
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )
    pip_deps = [
        dep for dep in result["project"]["dependencies"] if dep["manager"] == "pip"
    ]
    assert pip_deps == []


# Keep the test module free of generated code-map artifacts.


def test_pyproject_malformed_metadata_types_are_skipped(
    repo_tmp_path: Path,
) -> None:
    project = repo_tmp_path / "project"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        'project = "placeholder"\n', encoding="utf-8"
    )
    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )
    assert result["project"] is not None

    (project / "pyproject.toml").write_text(
        "[project]\n"
        'name = "demo"\n'
        "dependencies = 42\n"
        "[project.optional-dependencies]\n"
        "extra = 3\n"
        "[dependency-groups]\n"
        "dev = 7\n",
        encoding="utf-8",
    )
    result = _json_result(
        run_tool({"path": str(project), "format": "json", "include_relations": True})
    )
    assert result["project"] is not None
    pip_deps = [
        dep for dep in result["project"]["dependencies"] if dep["manager"] == "pip"
    ]
    assert pip_deps == []
