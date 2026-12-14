import json

from uagent.tools import sbom_tool


def test_pyproject_parses_core_and_optional_dependency_groups(tmp_path):
    path = tmp_path / "pyproject.toml"
    path.write_text(
        "[project]\n"
        'dependencies = ["core-lib>=1.2,<2"]\n'
        "[project.optional-dependencies]\n"
        'tools = ["tool-lib~=3.4"]\n'
        "test = [\"pytest>=8; python_version >= '3.11'\"]\n",
        encoding="utf-8",
    )

    components = sbom_tool._manifest_components(path)
    by_name = {component["name"]: component for component in components}

    assert by_name["core-lib"]["scope"] == "required"
    assert by_name["core-lib"]["version"] == ">=1.2,<2"
    assert by_name["tool-lib"]["scope"] == "optional"
    assert by_name["tool-lib"]["properties"] == [
        {"name": "uagent:dependency-group", "value": "python:tools"}
    ]
    assert by_name["pytest"]["scope"] == "optional"
    assert {
        "name": "uagent:environment-marker",
        "value": "python_version >= '3.11'",
    } in by_name["pytest"]["properties"]


def test_requirements_skips_editable_project_and_keeps_constraints():
    components = sbom_tool._requirements(
        "-e .[tools]\nrequests>=2.31,<3\n", "requirements.txt"
    )

    assert [component["name"] for component in components] == ["requests"]
    assert components[0]["version"] == ">=2.31,<3"
    assert "@" not in components[0]["purl"]


def test_npm_lock_parses_transitive_versions_scopes_and_licenses(tmp_path):
    path = tmp_path / "package-lock.json"
    path.write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {},
                    "node_modules/app-dep": {"version": "1.2.3", "license": "MIT"},
                    "node_modules/transitive": {
                        "version": "4.5.6",
                        "license": "Apache-2.0",
                    },
                    "node_modules/dev-tool": {
                        "version": "7.8.9",
                        "dev": True,
                        "license": "ISC",
                    },
                    "node_modules/@scope/optional": {
                        "version": "2.3.4",
                        "optional": True,
                        "license": "LGPL-3.0-or-later",
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    components = sbom_tool._manifest_components(path)
    by_name = {component["name"]: component for component in components}

    assert by_name["app-dep"]["purl"] == "pkg:npm/app-dep@1.2.3"
    assert by_name["transitive"]["scope"] == "required"
    assert by_name["transitive"]["licenses"] == [{"license": {"name": "Apache-2.0"}}]
    assert by_name["dev-tool"]["scope"] == "excluded"
    assert by_name["@scope/optional"]["scope"] == "optional"
    assert by_name["@scope/optional"]["_license_declared"] == "LGPL-3.0-or-later"


def test_sbom_output_reports_dependency_scopes_and_unknown_licenses(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        'dependencies = ["core-lib==1.2.3"]\n'
        "[project.optional-dependencies]\n"
        'tools = ["tool-lib>=2"]\n',
        encoding="utf-8",
    )

    payload = json.loads(
        sbom_tool._run_tool_impl(
            {"root": ".", "output_dir": "reports", "project_name": "fixture"}
        )
    )

    assert payload["ok"] is True
    assert payload["dependency_scope_counts"] == {
        "required": 1,
        "optional": 1,
        "excluded": 0,
    }
    assert payload["dependency_groups"] == {"python:tools": ["tool-lib"]}
    assert payload["unknown_license_count"] == 2
    spdx_packages = {item["name"]: item for item in payload["spdx"]["packages"]}
    assert spdx_packages["core-lib"]["licenseDeclared"] == "NOASSERTION"
