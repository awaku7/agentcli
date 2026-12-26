"""Generate CycloneDX and SPDX SBOMs from a local project directory.

The scanner is intentionally dependency-free.  It reads common manifest files and
emits standards-shaped JSON, making it useful even when external SBOM generators
are not installed.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from urllib.parse import quote
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    tomllib = None  # type: ignore[assignment]

from ..runtime.workspace_context import current_workdir_root, resolve_workspace_path
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .._pip_auto import install_with_status as _auto_install

_ = make_tool_translator(__file__)
BUSY_LABEL = True
STATUS_LABEL = "tool:sbom_generate"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "sbom_generate",
        "description": _(
            "tool.description",
            default="Inspect a project directory and generate both CycloneDX and SPDX SBOM JSON files.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "SBOM",
                "CycloneDX",
                "SPDX",
                "software bill of materials",
                "dependency inventory",
                "software composition analysis",
            ],
        ),
        "x_search_terms_en": [
            "SBOM",
            "CycloneDX",
            "SPDX",
            "software bill of materials",
            "dependency inventory",
            "software composition analysis",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "root": {
                    "type": "string",
                    "default": ".",
                    "description": _(
                        "param.root.description",
                        default="Project directory to inspect (inside the current workdir).",
                    ),
                },
                "output_dir": {
                    "type": "string",
                    "default": "outputs/sbom",
                    "description": _(
                        "param.output_dir.description",
                        default="Directory for the two generated JSON files.",
                    ),
                },
                "project_name": {
                    "type": "string",
                    "description": _(
                        "param.project_name.description",
                        default="Optional project name; otherwise inferred from the directory name.",
                    ),
                },
                "max_files": {
                    "type": "integer",
                    "default": 10000,
                    "minimum": 1,
                    "maximum": 100000,
                    "description": _(
                        "param.max_files.description",
                        default="Maximum files to inspect for metadata.",
                    ),
                },
                "overwrite": {
                    "type": "boolean",
                    "default": True,
                    "description": _(
                        "param.overwrite.description",
                        default="Overwrite existing CycloneDX/SPDX files.",
                    ),
                },
                "auto_install": {
                    "type": "boolean",
                    "default": False,
                    "description": _(
                        "param.auto_install.description",
                        default="Install optional CycloneDX/SPDX Python libraries when missing; generation still falls back to the built-in serializer.",
                    ),
                },
            },
        },
    },
}
_SPDX_OPERATORS = re.compile(r"\s+(?:AND|OR|WITH)\s+")


def _license_expression(value: Any) -> tuple[list[str], str]:
    if isinstance(value, dict):
        value = value.get("type") or value.get("name")
    if isinstance(value, list):
        names = []
        for item in value:
            if isinstance(item, dict):
                item = item.get("type") or item.get("name")
            if isinstance(item, str) and item.strip():
                names.append(item.strip())
        text = " OR ".join(names)
    elif isinstance(value, str):
        text = value.strip()
        names = [
            term.strip().strip("()")
            for term in _SPDX_OPERATORS.split(text)
            if term.strip().strip("()")
        ]
    else:
        return [], "NOASSERTION"
    expression = re.sub(r"\s*\(\s*|\s*\)\s*", " ", text).strip()
    terms = _SPDX_OPERATORS.split(expression)
    if terms and all(term in _SPDX_LICENSE_IDS for term in terms):
        return names, text
    return names, "NOASSERTION"


_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "__pycache__",
    ".tox",
}


def _inside(path: str | Path, workdir: Path) -> Path:
    p = Path(resolve_workspace_path(path)).expanduser().resolve()
    if p != workdir and workdir not in p.parents:
        raise ValueError("path must be inside the current workdir")
    return p


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _version(value: Any) -> str:
    text = str(value or "*").strip()
    return text or "*"


_SPDX_LICENSE_IDS = {
    "0BSD",
    "AGPL-3.0-only",
    "AGPL-3.0-or-later",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC0-1.0",
    "CDDL-1.0",
    "EPL-2.0",
    "GPL-2.0-only",
    "GPL-2.0-or-later",
    "GPL-3.0-only",
    "GPL-3.0-or-later",
    "ISC",
    "LGPL-2.1-only",
    "LGPL-2.1-or-later",
    "LGPL-3.0-only",
    "LGPL-3.0-or-later",
    "MIT",
    "MPL-2.0",
    "PSF-2.0",
    "Python-2.0",
    "Unlicense",
    "Zlib",
}


def _component(
    name: str,
    version: Any,
    kind: str,
    source: str,
    *,
    scope: str = "required",
    group: str | None = None,
    license_value: Any = None,
) -> dict[str, Any]:
    name = name.strip()
    ver = _version(version)
    # Keep dependency constraints out of the PURL version slot.
    safe_name = quote(name, safe="@/")
    safe_ver = quote(ver, safe="")
    exact_version = ver != "*" and not any(
        token in ver for token in (",", "<", ">", "=", "!", "~", "^")
    )
    if kind == "npm":
        purl = f"pkg:npm/{safe_name}"
        if exact_version:
            purl += f"@{safe_ver}"
        ctype = "npm"
    elif kind == "pypi":
        purl = f"pkg:pypi/{quote(name.lower().replace('_', '-'), safe='')}"
        if exact_version:
            purl += f"@{safe_ver}"
        ctype = "pypi"
    elif kind == "cargo":
        purl = f"pkg:cargo/{name}"
        if exact_version:
            purl += f"@{safe_ver}"
        ctype = "cargo"
    else:
        purl = f"pkg:generic/{name}"
        if exact_version:
            purl += f"@{safe_ver}"
        ctype = "generic"
    component = {
        "name": name,
        "version": ver,
        "type": "library",
        "scope": scope,
        "purl": purl,
        "bom-ref": purl,
        "_source": source,
        "_type": ctype,
    }
    if group:
        component["properties"] = [{"name": "uagent:dependency-group", "value": group}]
    license_names, license_declared = _license_expression(license_value)
    if license_names:
        component["licenses"] = [
            {"license": {"name": license_name}} for license_name in license_names
        ]
        component["_license_declared"] = license_declared
    return component


def _requirements(
    text: str,
    source: str,
    *,
    scope: str = "required",
    group: str | None = None,
) -> list[dict[str, Any]]:
    result = []
    for line in text.splitlines():
        line = line.split(" #", 1)[0].strip()
        if not line or line.startswith(("#", "-")):
            continue
        requirement, separator, marker = line.partition(";")
        match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^]]*\])?(.*)$", requirement.strip())
        if not match:
            continue
        name = match.group(1)
        specifier = match.group(2).strip()
        version = (
            specifier
            if specifier.startswith(("==", "===", "~=", ">=", "<=", "!=", ">", "<"))
            else "*"
        )
        component = _component(
            name,
            version,
            "pypi",
            source,
            scope=scope,
            group=group,
        )
        if separator and marker.strip():
            component.setdefault("properties", []).append(
                {"name": "uagent:environment-marker", "value": marker.strip()}
            )
        result.append(component)
    return result


def _merge_components(
    components: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    scope_rank = {"excluded": 0, "optional": 1, "required": 2}
    for component in components:
        ref = component["bom-ref"]
        current = unique.get(ref)
        if current is None:
            unique[ref] = component
            continue
        if scope_rank.get(component["scope"], 0) > scope_rank.get(current["scope"], 0):
            current["scope"] = component["scope"]
        if component.get("licenses") and not current.get("licenses"):
            current["licenses"] = component["licenses"]
            current["_license_declared"] = component.get("_license_declared")
        properties = current.setdefault("properties", [])
        for prop in component.get("properties", []):
            if prop not in properties:
                properties.append(prop)
    return list(unique.values())


def _npm_component(
    package_name: str,
    metadata: dict[str, Any],
    source: str,
    *,
    group: str | None = None,
) -> dict[str, Any]:
    if metadata.get("optional") or metadata.get("devOptional"):
        scope = "optional"
    elif metadata.get("dev"):
        scope = "excluded"
    else:
        scope = "required"
    return _component(
        package_name,
        metadata.get("version", "*"),
        "npm",
        source,
        scope=scope,
        group=group,
        license_value=metadata.get("license"),
    )


def _manifest_components(path: Path) -> list[dict[str, Any]]:
    name = path.name
    source = path.as_posix()
    data = (
        _read_json(path) if path.suffix == ".json" or name == "Pipfile.lock" else None
    )
    if name == "package-lock.json" and data:
        out = []
        packages = data.get("packages")
        if isinstance(packages, dict):
            for package_path, metadata in packages.items():
                if (
                    not isinstance(package_path, str)
                    or not package_path.startswith("node_modules/")
                    or not isinstance(metadata, dict)
                    or not metadata.get("version")
                ):
                    continue
                package_name = package_path.rsplit("node_modules/", 1)[-1]
                group = (
                    "npm:dev"
                    if metadata.get("dev")
                    else (
                        "npm:optional"
                        if metadata.get("optional") or metadata.get("devOptional")
                        else None
                    )
                )
                out.append(_npm_component(package_name, metadata, source, group=group))
            return out

        def visit_dependencies(
            dependencies: Any, inherited_scope: str = "required"
        ) -> None:
            if not isinstance(dependencies, dict):
                return
            for package_name, metadata in dependencies.items():
                if not isinstance(metadata, dict):
                    continue
                scope = (
                    "optional"
                    if metadata.get("optional") or inherited_scope == "optional"
                    else (
                        "excluded"
                        if metadata.get("dev") or inherited_scope == "excluded"
                        else "required"
                    )
                )
                group = "npm:dev" if scope == "excluded" else None
                out.append(
                    _component(
                        package_name,
                        metadata.get("version", "*"),
                        "npm",
                        source,
                        scope=scope,
                        group=group,
                        license_value=metadata.get("license"),
                    )
                )
                visit_dependencies(metadata.get("dependencies"), scope)

        visit_dependencies(data.get("dependencies"))
        return out
    if name == "package.json" and data:
        # Prefer the lockfile's resolved versions and full dependency tree.
        if path.with_name("package-lock.json").is_file():
            return []
        out = []
        for key, scope, group in (
            ("dependencies", "required", None),
            ("optionalDependencies", "optional", "npm:optional"),
            ("devDependencies", "excluded", "npm:dev"),
        ):
            dependencies = data.get(key, {})
            if isinstance(dependencies, dict):
                out.extend(
                    _component(
                        dependency,
                        version,
                        "npm",
                        source,
                        scope=scope,
                        group=group,
                    )
                    for dependency, version in dependencies.items()
                )
        return out
    if name == "composer.json" and data:
        deps = data.get("require", {})
        return (
            [
                _component(k, v, "generic", source)
                for k, v in deps.items()
                if k != "php" and isinstance(k, str)
            ]
            if isinstance(deps, dict)
            else []
        )
    if name == "Pipfile.lock" and data:
        out = []
        for group, scope in (("default", "required"), ("develop", "excluded")):
            dependencies = data.get(group, {})
            if not isinstance(dependencies, dict):
                continue
            for package_name, metadata in dependencies.items():
                if not isinstance(metadata, dict):
                    continue
                version = str(metadata.get("version", "*")).lstrip("=<>~!")
                out.append(
                    _component(
                        package_name,
                        version,
                        "pypi",
                        source,
                        scope=scope,
                        group=f"pipenv:{group}",
                    )
                )
        return out
    if name in {"requirements.txt", "requirements-dev.txt"}:
        try:
            return _requirements(
                path.read_text(encoding="utf-8", errors="ignore"),
                source,
                scope="excluded" if name == "requirements-dev.txt" else "required",
                group="requirements-dev" if name == "requirements-dev.txt" else None,
            )
        except OSError:
            return []
    if name == "pyproject.toml" and tomllib:
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            project = raw.get("project", {})
            if not isinstance(project, dict):
                return []
            components = _requirements(
                "\n".join(str(x) for x in project.get("dependencies", [])), source
            )
            optional = project.get("optional-dependencies", {})
            if isinstance(optional, dict):
                for group, dependencies in optional.items():
                    if isinstance(dependencies, list):
                        components.extend(
                            _requirements(
                                "\n".join(str(x) for x in dependencies),
                                source,
                                scope="optional",
                                group=f"python:{group}",
                            )
                        )
            return components
        except (OSError, ValueError, TypeError):
            return []
    if name == "Cargo.toml" and tomllib:
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            deps = raw.get("dependencies", {})
            return [
                _component(
                    k,
                    v.get("version", "*") if isinstance(v, dict) else v,
                    "cargo",
                    source,
                )
                for k, v in deps.items()
            ]
        except (OSError, ValueError, TypeError):
            return []
    if name == "go.mod":
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
            return [
                _component(m.group(1), m.group(2), "generic", source)
                for m in re.finditer(r"^\s*([\w./-]+)\s+(v[0-9][^\s]+)", text, re.M)
            ]
        except OSError:
            return []
    return []


def _scan(root: Path, limit: int) -> tuple[list[dict[str, Any]], int, bool]:
    components: list[dict[str, Any]] = []
    files = 0
    truncated = False
    manifests = {
        "package.json",
        "package-lock.json",
        "requirements.txt",
        "requirements-dev.txt",
        "Pipfile.lock",
        "pyproject.toml",
        "Cargo.toml",
        "go.mod",
        "composer.json",
    }
    for path in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
        if (
            path.is_symlink()
            or not path.is_file()
            or any(part in _SKIP_DIRS for part in path.relative_to(root).parts)
        ):
            continue
        files += 1
        if files > limit:
            truncated = True
            break
        if path.name in manifests:
            components.extend(_manifest_components(path))
    return _merge_components(components), files if not truncated else limit, truncated


def _clean(c: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in c.items() if not k.startswith("_")}


def _run_tool_impl(args: dict[str, Any]) -> str:
    try:
        workdir = current_workdir_root()
        root = _inside(str(args.get("root", ".") or "."), workdir)
        outdir = _inside(
            str(args.get("output_dir", "outputs/sbom") or "outputs/sbom"), workdir
        )
        if not root.is_dir():
            raise ValueError("root must be an existing directory")
        limit = int(args.get("max_files", 10000))
        if not 1 <= limit <= 100000:
            raise ValueError("max_files must be between 1 and 100000")
        overwrite = bool(args.get("overwrite", True))
        optional_status: dict[str, bool] = {}
        if bool(args.get("auto_install", False)):
            optional_status["cyclonedx-python-lib"] = bool(
                _auto_install("cyclonedx-python-lib", "cyclonedx")
            )
            optional_status["spdx-tools"] = bool(
                _auto_install("spdx-tools", "spdx_tools")
            )
        project = str(args.get("project_name") or root.name)
        components, scanned, truncated = _scan(root, limit)
        clean = [_clean(c) for c in components]
        scopes = ("required", "optional", "excluded")
        scope_counts = {
            scope: sum(1 for component in components if component["scope"] == scope)
            for scope in scopes
        }
        dependency_groups: dict[str, list[str]] = {}
        for component in components:
            for prop in component.get("properties", []):
                if prop.get("name") == "uagent:dependency-group":
                    dependency_groups.setdefault(prop["value"], []).append(
                        component["name"]
                    )
        dependency_groups = {
            group: sorted(set(names)) for group, names in dependency_groups.items()
        }
        serial = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{root}:{project}"))
        cdx = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "serialNumber": f"urn:uuid:{serial}",
            "version": 1,
            "metadata": {
                "component": {
                    "type": "application",
                    "name": project,
                    "bom-ref": f"root:{project}",
                }
            },
            "components": clean,
        }
        spdx_id = f"SPDXRef-DOCUMENT-{serial}"
        spdx_components = []
        for source_component, c in zip(components, clean):
            spdx_components.append(
                {
                    "SPDXID": "SPDXRef-"
                    + hashlib.sha1(c["bom-ref"].encode()).hexdigest()[:16],
                    "name": c["name"],
                    "versionInfo": c["version"],
                    "downloadLocation": c["purl"],
                    "filesAnalyzed": False,
                    "licenseConcluded": "NOASSERTION",
                    "licenseDeclared": source_component.get(
                        "_license_declared", "NOASSERTION"
                    ),
                    "copyrightText": "NOASSERTION",
                    "comment": "UAG dependency scope: " + source_component["scope"],
                }
            )
        spdx = {
            "spdxVersion": "SPDX-2.3",
            "dataLicense": "CC0-1.0",
            "SPDXID": spdx_id,
            "name": project,
            "documentNamespace": f"https://spdx.org/spdxdocs/{serial}",
            "creationInfo": {"creators": ["Tool: uagent sbom_generate"]},
            "packages": spdx_components,
            "relationships": [
                {
                    "spdxElementId": spdx_id,
                    "relationshipType": "DESCRIBES",
                    "relatedSpdxElement": p["SPDXID"],
                }
                for p in spdx_components
            ],
        }
        outdir.mkdir(parents=True, exist_ok=True)
        paths = {
            "cyclonedx": outdir / "bom.cyclonedx.json",
            "spdx": outdir / "bom.spdx.json",
        }
        if not overwrite and any(p.exists() for p in paths.values()):
            raise FileExistsError(
                "SBOM output exists; set overwrite=true to replace it"
            )
        paths["cyclonedx"].write_text(
            json.dumps(cdx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        paths["spdx"].write_text(
            json.dumps(spdx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return json.dumps(
            {
                "ok": True,
                "root": root.as_posix(),
                "scanned_files": scanned,
                "truncated": truncated,
                "component_count": len(clean),
                "dependency_scope_counts": scope_counts,
                "dependency_groups": dependency_groups,
                "unknown_license_count": sum(
                    1
                    for component in components
                    if component.get("_license_declared", "NOASSERTION")
                    == "NOASSERTION"
                ),
                "optional_dependencies": optional_status,
                "cyclonedx_path": paths["cyclonedx"].as_posix(),
                "spdx_path": paths["spdx"].as_posix(),
                "cyclonedx": cdx,
                "spdx": spdx,
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
