# src/uagent/tools/code_map_impl/runner.py
from __future__ import annotations

import datetime
import errno
import json
import os
import re
import time
import xml.etree.ElementTree as ET

from ..response_util import make_std_response
from pathlib import Path
from typing import Any

from ...runtime.workspace_context import resolve_workspace_path
from ..i18n_helper import make_tool_translator
from .language_detection import EXTENSION_MAP, detect_source_language
from .symbols import extract_symbols
from .conflicts import normalize_dependency_versions
from .relations import build_relations
from .manifests import (
    extract_project_dependencies,
    extract_manifest_graph,
    extract_local_artifact_edges,
    extract_recursive_artifact_edges,
    extract_dependency_edges,
)
from .caches import resolve_dependency_cache, dependency_classpath_paths
from .lockfiles import extract_lock_dependencies
from .walk import SKIP_DIRS, bounded_rglob
from .renderers import (
    build_ontology,
    build_tree,
    tree_to_mermaid,
    render_mermaid_to_image,
)
from .graph_renderer import generate_ontology_html
from .excel_vba import (
    extract_vba_modules,
    supported_office_script,
    supported_workbook,
)

# Keep the translation catalog at the public tool facade path.
_ = make_tool_translator(Path(__file__).resolve().parent.parent / "code_map_tool.py")

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "code_map",
        "description": _(
            "tool.description",
            default="Analyze a codebase directory and output file tree with symbol definitions (classes, functions, etc.) across multiple languages. Uses Tree-sitter parsing with automatic optional installation and falls back to regex extraction when unavailable. Supports C#, Python, TypeScript, Go, Rust, C/C++, Java, Kotlin, COBOL, PHP, Ruby, Swift, Dart, Scala, Lua, R, VBA, LotusScript, and more. Reads .sln/.slnx/.csproj/.vcxproj, build.gradle.kts, Cargo.toml, go.mod, CMakeLists.txt, Makefile, package.json, pyproject.toml for project-aware source scanning.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "code map",
                "Tree-sitter",
                "AST symbol extraction",
                "codebase structure",
                "file tree",
                "symbol list",
                "project analysis",
                "source code overview",
                "repository structure",
                "COBOL dependencies",
                "COPY dependency",
                "CALL dependency",
                "Java imports",
                "Kotlin imports",
                "C include",
                "C++ include",
                "C# using",
                "Composer autoload",
                "Ruby require",
                "Swift import",
                "Dart import",
                "VBA",
                "LotusScript",
            ],
        ),
        "x_search_terms_en": [
            "code map",
            "Tree-sitter",
            "AST symbol extraction",
            "codebase structure",
            "file tree",
            "symbol list",
            "project analysis",
            "source code overview",
            "repository structure",
            "COBOL dependencies",
            "COPY dependency",
            "CALL dependency",
            "Java imports",
            "Kotlin imports",
            "C include",
            "C++ include",
            "C# using",
            "Composer autoload",
            "Ruby require",
            "Swift import",
            "Dart import",
            "VBA",
            "LotusScript",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": _(
                        "param.path.description",
                        default="Root directory, .xlsm/.xltm/.xlsb workbook, or exported .ts/.js Office Script to analyze.",
                    ),
                    "default": ".",
                },
                "depth": {
                    "type": "integer",
                    "description": _(
                        "param.depth.description",
                        default="Maximum directory depth to display in tree (0 = unlimited).",
                    ),
                    "default": 0,
                },
                "include_symbols": {
                    "type": "boolean",
                    "description": _(
                        "param.include_symbols.description",
                        default="Whether to extract symbol definitions from source files.",
                    ),
                    "default": True,
                },
                "project_only": {
                    "type": "boolean",
                    "description": _(
                        "param.project_only.description",
                        default="Only scan files referenced by project files (.sln, .slnx, .csproj, .vcxproj, build.gradle.kts, etc.).",
                    ),
                    "default": False,
                },
                "format": {
                    "type": "string",
                    "description": _(
                        "param.format.description",
                        default="Output format: 'json' for structured data, 'mermaid' for visual diagram, 'ontology' for JSON-LD knowledge graph with file relations, 'html' for interactive visual graph.",
                    ),
                    "enum": ["json", "mermaid", "ontology", "html"],
                    "default": "json",
                },
                "output_dir": {
                    "type": "string",
                    "description": _(
                        "param.output_dir.description",
                        default="Directory to save the output file. Results are always saved; defaults to outputs/code_map. For mermaid format with render_image=true, also saves a PNG. Uses naming convention: code_map_<timestamp>.<ext>.",
                    ),
                    "default": "outputs/code_map",
                },
                "render_image": {
                    "type": "boolean",
                    "description": _(
                        "param.render_image.description",
                        default="When format is 'mermaid' and output_dir is set, also render the diagram as a PNG image via Mermaid.ink API.",
                    ),
                    "default": False,
                },
                "include_relations": {
                    "type": "boolean",
                    "description": _(
                        "param.include_relations.description",
                        default="Extract import/require relations between files. When format='ontology' or 'html', defaults to True. Supported languages: Python, TypeScript, JavaScript, Go, Rust.",
                    ),
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
}

BUSY_LABEL = True
STATUS_LABEL = "tool:code_map"


def _report_progress(message: str) -> None:
    """Publish bounded progress through the shared CLI/GUI/Web status hook."""
    try:
        from ..context import get_callbacks

        set_status = get_callbacks().set_status
        if callable(set_status):
            # Keep this as status metadata, not stdout/log output: each frontend
            # renders the same update on its own status surface.
            set_status(True, f"{STATUS_LABEL}:{message[:96]}")
    except Exception:
        # A progress-display failure must never abort code-map generation.
        pass


# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------
# Languages supporting import/relation extraction
RELATION_LANGUAGES: set[str] = {
    "Python",
    "TypeScript",
    "JavaScript",
    "TypeScript (React)",
    "JavaScript (React)",
    "Go",
    "Rust",
    "COBOL",
    "COBOL Copybook",
    "Java",
    "Kotlin",
    "Kotlin Script",
    "C",
    "C++",
    "C/C++ Header",
    "Objective-C",
    "Objective-C++",
    "C#",
    "PHP",
    "Ruby",
    "Swift",
    "Dart",
    "Scala",
    "Lua",
    "R",
}

# ---------------------------------------------------------------------------
# Symbol patterns per language
# ---------------------------------------------------------------------------
SYMBOL_PATTERNS: dict[str, list[str]] = {
    "Python": [
        r"^\s*class\s+(\w+)",
        r"^\s*async\s+def\s+(\w+)",
        r"^\s*def\s+(\w+)",
    ],
    "TypeScript": [
        r"(?:export\s+)?(?:default\s+)?class\s+(\w+)",
        r"(?:export\s+)?interface\s+(\w+)",
        r"(?:export\s+)?type\s+(\w+)",
        r"(?:export\s+)?(?:async\s+)?function\s+(\w+)",
        r"(?:export\s+)?const\s+(\w+)\s*[=:]",
        r"(?:export\s+)?enum\s+(\w+)",
        r"(?:export\s+)?abstract\s+class\s+(\w+)",
    ],
    "JavaScript": [
        r"(?:export\s+)?(?:default\s+)?class\s+(\w+)",
        r"(?:export\s+)?(?:async\s+)?function\s+(\w+)",
        r"(?:export\s+)?const\s+(\w+)\s*[=:]",
    ],
    "Go": [
        r"^func\s+(?:\([^)]+\)\s+)?(\w+)\(",
        r"^type\s+(\w+)\s+struct\b",
        r"^type\s+(\w+)\s+interface\b",
    ],
    "Rust": [
        r"^(?:pub\s+)?(?:async\s+)?fn\s+(\w+)",
        r"^(?:pub\s+)?struct\s+(\w+)",
        r"^(?:pub\s+)?enum\s+(\w+)",
        r"^(?:pub\s+)?trait\s+(\w+)",
    ],
    "C#": [
        r"(?:public|private|protected|internal|static|\s)+class\s+(\w+)",
        r"(?:public|private|protected|internal|static|\s)+interface\s+(\w+)",
        r"(?:public|private|protected|internal|static|\s)+struct\s+(\w+)",
        r"(?:public|private|protected|internal|static|\s)+enum\s+(\w+)",
        r"(?:public|private|protected|internal|static|\s)+void\s+(\w+)\s*\(",
        r"(?:public|private|protected|internal|static|\s)+(?:async\s+)?Task(?:\<[\w\<\>,\s]+\>)?\s+(\w+)\s*\(",
        r"(?:public|private|protected|internal|static|\s)+(?:string|int|bool|double|float|var|\w+)\s+(\w+)\s*\(",
    ],
    "C": [
        r"^(?:static\s+|inline\s+)*(?:void|int|char|long|short|float|double|unsigned|signed|struct\s+\w+|\w+_t)\s*\*?\s*(\w+)\s*\(",
        r"^struct\s+(\w+)\s*\{",
        r"^enum\s+(\w+)\s*\{",
        r"^union\s+(\w+)\s*\{",
        r"^typedef\s+struct\s*(?:\w+\s*)?\{[^}]*\}\s*(\w+);",
    ],
    "C++": [
        r"^(?:template\s*<[^>]*>\s*)?(?:class|struct)\s+(\w+)",
        r"^(?:virtual\s+|static\s+|inline\s+|constexpr\s+)*(?:void|int|char|long|float|double|bool|auto|\w+::\w+|\w+)\s*\*?\s*(\w+)\s*\(",
        r"^enum\s+(?:class\s+)?(\w+)",
        r"^namespace\s+(\w+)",
    ],
    "Java": [
        r"(?:public|private|protected|static|final|abstract|\s)+class\s+(\w+)",
        r"(?:public|private|protected|static|final|abstract|\s)+interface\s+(\w+)",
        r"(?:public|private|protected|static|final|\s)+enum\s+(\w+)",
        r"(?:public|private|protected|static|final|\s)+record\s+(\w+)",
        r"(?:public|private|protected|static|final|abstract|synchronized|\s)+(?:void|[\w<>\[\],\s]+)\s+(\w+)\s*\([^)]*\)\s*(?:throws\s+[\w,\s]+)?\s*\{",
    ],
    "Kotlin": [
        r"(?:open\s+|data\s+|sealed\s+|abstract\s+|inner\s+)*class\s+(\w+)",
        r"interface\s+(\w+)",
        r"object\s+(\w+)",
        r"enum\s+class\s+(\w+)",
        r"fun\s+(?:<[^>]+>\s+)?(?:\w+\.)?(\w+)\s*\(",
        r"(?:val|var)\s+(\w+)",
    ],
    "COBOL": [
        r"^\s*PROGRAM-ID\.\s+([\w-]+)",
        r"^\s*SECTION\s+([\w-]+)",
        r"^\s*DIVISION\s+([\w-]+)",
    ],
    "PHP": [
        r"(?:final\s+|abstract\s+|readonly\s+)*class\s+(\w+)",
        r"interface\s+(\w+)",
        r"trait\s+(\w+)",
        r"enum\s+(\w+)",
        r"(?:public\s+|protected\s+|private\s+|static\s+)*function\s+(\w+)\s*\(",
    ],
    "Ruby": [
        r"^\s*class\s+(\w+)",
        r"^\s*module\s+(\w+)",
        r"^\s*def\s+(\w+)",
    ],
    "Swift": [
        r"(?:public\s+|private\s+|fileprivate\s+|internal\s+|open\s+|final\s+)*class\s+(\w+)",
        r"(?:public\s+|private\s+|fileprivate\s+|internal\s+)*struct\s+(\w+)",
        r"(?:public\s+|private\s+|fileprivate\s+|internal\s+)*enum\s+(\w+)",
        r"(?:public\s+|private\s+|fileprivate\s+|internal\s+)*protocol\s+(\w+)",
        r"(?:public\s+|private\s+|fileprivate\s+|internal\s+|static\s+|class\s+)*func\s+(\w+)",
        r"extension\s+(\w+)",
    ],
    "Dart": [
        r"(?:abstract\s+)?class\s+(\w+)",
        r"mixin\s+(\w+)",
        r"enum\s+(\w+)",
        r"extension\s+(\w+)",
        r"(?:[\w<>\[\]]+\s+)?(\w+)\s*\([^)]*\)\s*(?:async\s*)?\{",
    ],
    "Scala": [
        r"(?:case\s+)?class\s+(\w+)",
        r"trait\s+(\w+)",
        r"object\s+(\w+)",
        r"def\s+(\w+)",
        r"val\s+(\w+)",
    ],
    "Lua": [
        r"function\s+(?:(\w+)[:.]\w+|\w+)\s*\(",
        r"local\s+function\s+(\w+)\s*\(",
        r"(\w+)\s*=\s*function\s*\(",
    ],
    "R": [
        r"(\w+)\s*(?:<-|=)\s*function\s*\(",
        r"setClass\s*\(\s*[\"'](\w+)[\"']",
        r"setGeneric\s*\(\s*[\"'](\w+)[\"']",
        r"setMethod\s*\(\s*[\"'](\w+)[\"']",
    ],
    "VBA": [
        r"^\s*(?:Public\s+|Private\s+|Friend\s+)?(?:Static\s+)?Sub\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+|Friend\s+)?(?:Static\s+)?Function\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+|Friend\s+)?Property\s+(?:Get|Let|Set)\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?Type\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?Enum\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?Event\s+(\w+)",
    ],
    "LotusScript": [
        r"^\s*(?:Public\s+|Private\s+)?Class\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?(?:Static\s+)?Sub\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?(?:Static\s+)?Function\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?Property\s+(?:Get|Set)\s+(\w+)",
        r"^\s*(?:Public\s+|Private\s+)?Type\s+(\w+)",
    ],
}

# ---------------------------------------------------------------------------
# Project file detection helpers
# ---------------------------------------------------------------------------


def _deduplicate_paths(paths: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in paths:
        path = Path(value).resolve()
        key = os.path.normcase(str(path))
        if path.is_file() and key not in seen:
            seen.add(key)
            result.append(str(path))
    return result


def _collect_source_files(root: Path) -> list[str]:
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = [
            d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
        ]
        for filename in filenames:
            if Path(filename).suffix.lower() in EXTENSION_MAP:
                files.append(str(Path(dirpath) / filename))
    return _deduplicate_paths(files)


_MSBUILD_PROJECT_EXTENSIONS = {
    ".csproj",
    ".fsproj",
    ".vbproj",
    ".vcxproj",
    ".props",
    ".targets",
    ".sqlproj",
    ".wixproj",
    ".shproj",
    ".esproj",
}
_DOTNET_PROJECT_EXTENSIONS = {
    ".csproj",
    ".fsproj",
    ".vbproj",
    ".sqlproj",
    ".wixproj",
    ".shproj",
    ".esproj",
}
_NATIVE_PROJECT_EXTENSIONS = {".vcxproj"}
_PROJECT_FILE_EXTENSIONS = _DOTNET_PROJECT_EXTENSIONS | _NATIVE_PROJECT_EXTENSIONS


def _walk_project_files(root: Path, extensions: set[str]) -> list[Path]:
    """Find project files without descending into generated or hidden trees."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = [
            name
            for name in dirnames
            if name not in SKIP_DIRS and not name.startswith(".")
        ]
        for filename in filenames:
            if Path(filename).suffix.lower() in extensions:
                found.append(Path(dirpath) / filename)
    return sorted(found, key=lambda value: os.path.normcase(str(value)))


def _normalise_project_relative_path(project_dir: Path, value: str) -> Path:
    """Resolve an MSBuild/Solution path on both Windows and POSIX hosts."""
    candidate = Path(value.strip().strip('"').replace("\\", "/"))
    if not candidate.is_absolute():
        candidate = project_dir / candidate
    return candidate.resolve()


def _solution_project_paths(solution: Path) -> list[Path]:
    """Return MSBuild projects referenced by a .sln or .slnx file."""
    try:
        content = solution.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if "<!DOCTYPE" in content.upper() or "<!ENTITY" in content.upper():
        return []

    values: list[str] = []
    if solution.suffix.lower() == ".slnx":
        try:
            solution_root = ET.fromstring(content)
        except ET.ParseError:
            return []
        for node in solution_root.iter():
            if node.tag.rsplit("}", 1)[-1].lower() == "project":
                attrs = {key.lower(): value for key, value in node.attrib.items()}
                value = attrs.get("path") or attrs.get("file")
                if value:
                    values.append(value)
    else:
        pattern = re.compile(
            r'^Project\("[^"]+"\)\s*=\s*"[^"]*"\s*,\s*"([^"]+)"\s*,',
            re.IGNORECASE,
        )
        for line in content.splitlines():
            match = pattern.match(line.strip())
            if match:
                values.append(match.group(1))

    candidates = []
    for value in values:
        candidate = _normalise_project_relative_path(solution.parent, value)
        if (
            candidate.suffix.lower() in _MSBUILD_PROJECT_EXTENSIONS
            and candidate.is_file()
        ):
            candidates.append(candidate)
    return [Path(value) for value in _deduplicate_paths([str(x) for x in candidates])]


def _split_msbuild_paths(value: str) -> list[str]:
    return [part.strip() for part in value.split(";") if part.strip()]


def _expand_msbuild_path(project_dir: Path, value: str) -> list[Path]:
    """Expand common MSBuild Include/Remove values without evaluating properties."""
    value = value.strip().strip('"').replace("\\", "/")
    # Unresolved properties/items are unsafe to guess at statically.
    if not value or "$(" in value or "%(" in value:
        return []
    candidate = Path(value)
    if candidate.is_absolute():
        matches = (
            list(candidate.parent.glob(candidate.name))
            if any(marker in value for marker in "*?[")
            else [candidate]
        )
    elif any(marker in value for marker in "*?["):
        matches = list(project_dir.glob(value))
    else:
        matches = [project_dir / candidate]
    return [path.resolve() for path in matches if path.is_file()]


def _project_source_suffixes(project: Path) -> set[str]:
    suffix = project.suffix.lower()
    if suffix in _NATIVE_PROJECT_EXTENSIONS:
        return {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".inl"}
    if suffix == ".csproj":
        return {".cs"}
    if suffix == ".fsproj":
        return {".fs", ".fsi", ".fsx"}
    if suffix == ".vbproj":
        return {".vb"}
    return set(EXTENSION_MAP)


def _fallback_project_sources(project: Path, suffixes: set[str]) -> list[Path]:
    """Approximate SDK/default MSBuild items while excluding nested projects."""
    result: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(str(project.parent)):
        current = Path(dirpath)
        dirnames[:] = [
            name
            for name in dirnames
            if name not in SKIP_DIRS and not name.startswith(".")
        ]
        if current != project.parent:
            try:
                nested = any(
                    child.is_file() and child.suffix.lower() in _PROJECT_FILE_EXTENSIONS
                    for child in current.iterdir()
                )
            except OSError:
                nested = False
            if nested:
                dirnames[:] = []
                continue
        result.extend(
            Path(dirpath) / filename
            for filename in filenames
            if Path(filename).suffix.lower() in suffixes
        )
    return result


def _collect_msbuild_sources(project: Path) -> list[str]:
    """Collect source-like MSBuild items using static Include/Exclude handling."""
    try:
        content = project.read_text(encoding="utf-8", errors="replace")
        if "<!DOCTYPE" in content.upper() or "<!ENTITY" in content.upper():
            return []
        xml_root = ET.fromstring(content)
    except (OSError, ET.ParseError):
        return []

    suffixes = _project_source_suffixes(project)
    includes: list[Path] = []
    excludes: list[Path] = []
    has_source_include = False
    for node in xml_root.iter():
        include = node.get("Include")
        if include:
            matches = [
                match
                for value in _split_msbuild_paths(include)
                for match in _expand_msbuild_path(project.parent, value)
                if match.suffix.lower() in suffixes
                and match.suffix.lower() in EXTENSION_MAP
            ]
            if matches:
                has_source_include = True
                includes.extend(matches)
            for value in _split_msbuild_paths(node.get("Exclude", "")):
                excludes.extend(_expand_msbuild_path(project.parent, value))
        for value in _split_msbuild_paths(node.get("Remove", "")):
            excludes.extend(_expand_msbuild_path(project.parent, value))

    if not has_source_include:
        includes = _fallback_project_sources(project, suffixes)
    excluded = {os.path.normcase(str(path.resolve())) for path in excludes}
    return _deduplicate_paths(
        [
            str(path)
            for path in includes
            if os.path.normcase(str(path.resolve())) not in excluded
        ]
    )


def _resolve_project_dependencies(
    dependencies: list[dict[str, Any]], root: Path
) -> list[dict[str, Any]]:
    result = []
    dart_config = root / ".dart_tool" / "package_config.json"
    dart_packages: dict[str, str] = {}
    if dart_config.is_file():
        try:
            cfg = json.loads(dart_config.read_text(encoding="utf-8", errors="replace"))
            for pkg in cfg.get("packages", []):
                if pkg.get("name") and pkg.get("rootUri"):
                    dart_packages[str(pkg["name"])] = str(
                        (dart_config.parent / pkg["rootUri"]).resolve()
                    )
        except Exception:
            pass
    for dep in dependencies:
        item = dict(dep)
        if item.get("manager") == "DartPub" and item.get("name") in dart_packages:
            paths = [dart_packages[item["name"]]]
        else:
            paths = resolve_dependency_cache(item, root)
        if paths:
            item["resolved_paths"] = paths
            classpath = dependency_classpath_paths(item, paths, root)
            if classpath:
                item["classpath_paths"] = classpath
        result.append(item)
    return result


def _find_project_files(root: str) -> dict[str, Any]:
    """Detect Visual Studio/MSBuild and other supported project files."""
    root_path = Path(root).resolve()
    solution_files = _walk_project_files(root_path, {".sln", ".slnx"})
    all_msbuild = _walk_project_files(root_path, _PROJECT_FILE_EXTENSIONS)

    referenced_projects: list[Path] = []
    for solution in solution_files:
        referenced_projects.extend(_solution_project_paths(solution))
    project_files = [
        Path(value)
        for value in _deduplicate_paths(
            [str(path) for path in referenced_projects + all_msbuild]
        )
    ]

    projects = [str(path.resolve()) for path in solution_files]
    projects.extend(str(path.resolve()) for path in project_files)
    sources: list[str] = []
    for project in project_files:
        sources.extend(_collect_msbuild_sources(project))

    types: list[str] = []
    if any(path.suffix.lower() in _DOTNET_PROJECT_EXTENSIONS for path in project_files):
        types.append("dotnet")
    if any(path.suffix.lower() in _NATIVE_PROJECT_EXTENSIONS for path in project_files):
        types.append("visual-cpp")
    if solution_files and not types:
        types.append("visual-studio")

    # The rest of the project-aware discovery covers the
    # non-Visual-Studio ecosystems, using the same bounded traversal.
    gradle_files = bounded_rglob(root_path, "build.gradle.kts") + bounded_rglob(
        root_path, "build.gradle"
    )
    if gradle_files:
        types.append("gradle")
        projects.extend(str(f.resolve()) for f in gradle_files)
        for project in gradle_files:
            for dirname in ("src/main/java", "src/main/kotlin", "src"):
                base = project.parent / dirname
                for ext in (".java", ".kt"):
                    sources.extend(
                        str(f) for f in bounded_rglob(base, f"*{ext}") if base.is_dir()
                    )

    cargo_files = bounded_rglob(root_path, "Cargo.toml")
    if cargo_files:
        types.append("rust")
        projects.extend(str(f.resolve()) for f in cargo_files)
        for cargo in cargo_files:
            base = cargo.parent / "src"
            # Rust binary crates live in src/bin by convention; "bin" is
            # a generated-tree name elsewhere, so exempt it for this
            # source scan.
            sources.extend(
                str(f)
                for f in bounded_rglob(base, "*.rs", allow_generated={"bin"})
                if base.is_dir()
            )

    go_mod_files = bounded_rglob(root_path, "go.mod")
    if go_mod_files:
        types.append("go")
        projects.extend(str(f.resolve()) for f in go_mod_files)
        for go_mod in go_mod_files:
            sources.extend(str(f) for f in bounded_rglob(go_mod.parent, "*.go"))

    cmake_files = bounded_rglob(root_path, "CMakeLists.txt")
    if cmake_files:
        types.append("cmake")
        projects.extend(str(f.resolve()) for f in cmake_files)
        for cmake in cmake_files:
            try:
                content = cmake.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for match in re.finditer(
                r"(?:add_executable|add_library|target_sources)\s*\(\s*\w+\s+([^)]+)\)",
                content,
            ):
                for filename in re.findall(r"[\w./]+\.\w+", match.group(1)):
                    sources.append(str(cmake.parent / filename))

    makefiles = bounded_rglob(root_path, "Makefile") + bounded_rglob(
        root_path, "makefile"
    )
    if makefiles:
        types.append("make")
        projects.extend(str(f.resolve()) for f in makefiles)
        for makefile in makefiles:
            try:
                content = makefile.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for match in re.finditer(
                r"^(?:SRCS?|SOURCES?|C_SOURCES|CPP_SOURCES)\s*[+:?]?=\s*(.+)$",
                content,
                re.MULTILINE,
            ):
                for filename in re.findall(r"[\w./]+\.\w+", match.group(1)):
                    sources.append(str(makefile.parent / filename))

    package_files = bounded_rglob(root_path, "package.json")
    if package_files:
        types.append("node")
        projects.extend(str(f.resolve()) for f in package_files)
        for package in package_files:
            for dirname in ("src", "lib", "app"):
                base = package.parent / dirname
                for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
                    sources.extend(
                        str(f) for f in bounded_rglob(base, f"*{ext}") if base.is_dir()
                    )

    pyproject_files = bounded_rglob(root_path, "pyproject.toml")
    if pyproject_files:
        types.append("python")
        projects.extend(str(f.resolve()) for f in pyproject_files)
        for pyproject in pyproject_files:
            dirs = ["src", pyproject.parent.name]
            if pyproject.parent != root_path:
                dirs.append(".")
            for dirname in dirs:
                base = pyproject.parent / dirname
                sources.extend(
                    str(f) for f in bounded_rglob(base, "*.py") if base.is_dir()
                )

    target_frameworks: list[str] = []
    for project in project_files:
        try:
            xml_root = ET.parse(project).getroot()
            for node in xml_root.iter():
                if (
                    node.tag.rsplit("}", 1)[-1]
                    in ("TargetFramework", "TargetFrameworks")
                    and node.text
                ):
                    target_frameworks.extend(
                        value.strip() for value in node.text.split(";") if value.strip()
                    )
        except (ET.ParseError, OSError):
            pass

    manifest_candidates = (
        bounded_rglob(root_path, "pom.xml")
        + bounded_rglob(root_path, "composer.json")
        + bounded_rglob(root_path, "Gemfile")
        + bounded_rglob(root_path, "Package.swift")
        + bounded_rglob(root_path, "pubspec.yaml")
        + bounded_rglob(root_path, "build.sbt")
        + bounded_rglob(root_path, "DESCRIPTION")
        + bounded_rglob(root_path, "*.rockspec")
    )
    project_paths = [
        Path(x)
        for x in _deduplicate_paths(projects + [str(x) for x in manifest_candidates])
    ]
    declared_dependencies = extract_project_dependencies(root_path, project_paths)
    lock_dependencies = extract_lock_dependencies(root_path)
    resolved_dependencies = _resolve_project_dependencies(
        declared_dependencies, root_path
    )
    resolved_dependencies, dependency_conflicts = normalize_dependency_versions(
        resolved_dependencies
    )
    local_edges = extract_local_artifact_edges(resolved_dependencies, root_path)
    dependency_edges = (
        extract_dependency_edges(root_path)
        + extract_manifest_graph(root_path)
        + local_edges
        + extract_recursive_artifact_edges(resolved_dependencies, root_path)
    )
    return {
        "projects": [str(x) for x in project_paths],
        "dependencies": resolved_dependencies,
        "dependency_conflicts": dependency_conflicts,
        "transitive_dependencies": lock_dependencies,
        "dependency_edges": dependency_edges,
        "sources": _deduplicate_paths(sources),
        "project_type": types[0] if types else None,
        "project_types": list(dict.fromkeys(types)),
        "target_frameworks": sorted(set(target_frameworks)),
    }


def _run_tool_impl(args: dict[str, Any]) -> str:
    base_path = args.get("path", ".").strip()
    if not base_path:
        base_path = "."
    max_depth = int(args.get("depth", 0))
    include_symbols = bool(args.get("include_symbols", True))
    project_only = bool(args.get("project_only", False))
    output_format = args.get("format", "json")
    output_dir = args.get("output_dir", "").strip() or os.path.join(
        "outputs", "code_map"
    )
    render_image = bool(args.get("render_image", False))
    if output_format not in {"json", "mermaid", "ontology", "html"}:
        return json.dumps(
            {"ok": False, "error": "Unsupported format"}, ensure_ascii=False
        )
    if max_depth < 0:
        return json.dumps(
            {"ok": False, "error": "depth must be >= 0"}, ensure_ascii=False
        )

    # include_relations: default True when format=ontology or html
    include_relations_raw = args.get("include_relations")
    if include_relations_raw is None:
        include_relations = output_format in {"ontology", "html"}
    else:
        include_relations = bool(include_relations_raw)

    input_path = Path(base_path).resolve()
    workbook_source: str | None = None
    script_source: str | None = None
    extracted_modules: list[dict[str, Any]] = []
    if input_path.is_file():
        if supported_workbook(input_path):
            try:
                _vba_temp, root, extracted_modules = extract_vba_modules(input_path)
            except Exception as exc:
                return json.dumps(
                    {"ok": False, "error": f"VBA extraction failed: {exc}"},
                    ensure_ascii=False,
                )
            workbook_source = str(input_path)
        elif supported_office_script(input_path):
            import shutil
            import tempfile

            _script_temp = tempfile.TemporaryDirectory(prefix="code_map_office_script_")
            root = Path(_script_temp.name)
            shutil.copy2(input_path, root / input_path.name)
            script_source = str(input_path)
        else:
            return json.dumps(
                {
                    "ok": False,
                    "error": "Only directories, .xlsm/.xltm/.xlsb workbooks, and .ts/.js scripts are supported",
                },
                ensure_ascii=False,
            )
    else:
        root = input_path
    if not root.exists() or not root.is_dir():
        return json.dumps(
            {"ok": False, "error": f"Directory not found: {base_path}"},
            ensure_ascii=False,
        )

    result: dict[str, Any] = {
        "ok": True,
        "root": str(root),
        "project": None,
        "files": [],
        "total_files": 0,
    }
    if workbook_source:
        result["workbook"] = workbook_source
        result["vba_modules"] = [
            {key: value for key, value in module.items() if key != "path"}
            for module in extracted_modules
        ]
    if script_source:
        result["office_script"] = script_source

    # Detect project files
    _report_progress("Discovering project files")
    project_info = _find_project_files(str(root))
    if project_info["project_type"]:
        result["project"] = {
            # "type" is only the first detected type; "project_types"
            # carries every detected type in detection order.
            "type": project_info["project_type"],
            "project_types": project_info.get("project_types", []),
            "files": project_info["projects"],
            "dependencies": project_info.get("dependencies", []),
            "dependency_conflicts": project_info.get("dependency_conflicts", []),
            "transitive_dependencies": project_info.get("transitive_dependencies", []),
            "dependency_edges": project_info.get("dependency_edges", []),
            "target_frameworks": project_info.get("target_frameworks", []),
        }

    # Gather file list
    _report_progress("Collecting source files")
    file_list = (
        list(project_info["sources"]) if project_only else _collect_source_files(root)
    )
    file_count = len(file_list)
    if file_count:
        _report_progress(f"Indexing {file_count} source files")
    else:
        _report_progress("No source files found")

    # Extract symbols
    files_with_symbols: list[dict[str, Any]] = []
    progress_interval = max(1, (file_count + 24) // 25)
    last_progress_at = time.monotonic()
    for file_index, fpath in enumerate(file_list, start=1):
        entry: dict[str, Any] = {"path": fpath}
        rel = (
            Path(fpath).relative_to(root) if Path(fpath).is_relative_to(root) else fpath
        )
        entry["relative_path"] = str(rel)
        lang = detect_source_language(fpath)
        entry["language"] = lang

        if include_symbols:
            symbols = extract_symbols(fpath)
            if symbols:
                entry["symbols"] = symbols
            else:
                entry["symbols"] = []
        files_with_symbols.append(entry)
        now = time.monotonic()
        count_progress_due = (
            file_index % progress_interval == 0 or file_index == file_count
        )
        if (
            file_index == 1
            or file_index == file_count
            or (count_progress_due and now - last_progress_at >= 1.0)
            or now - last_progress_at >= 5.0
        ):
            percent = file_index * 100 // file_count
            phase = "Extracting symbols" if include_symbols else "Indexing files"
            _report_progress(f"{phase} {file_index}/{file_count} ({percent}%)")
            last_progress_at = now

    result["files"] = files_with_symbols
    result["total_files"] = len(files_with_symbols)

    # Build relations if requested
    relations: list[dict[str, Any]] = []
    if include_relations:
        _report_progress("Building file relations")
        relations = build_relations(files_with_symbols, str(root))

    # Build tree structure
    _report_progress("Building file tree")
    tree_root = build_tree(file_list, str(root), max_depth)

    def _timestamp() -> str:
        return datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    def _save_file(content_str: str, ext: str) -> str:
        _report_progress("Saving output")
        directory = Path(resolve_workspace_path(output_dir or "."))
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"code_map_{_timestamp()}"
        for index in range(1000):
            suffix = f"_{index}" if index else ""
            candidate = directory / f"{stem}{suffix}.{ext}"
            try:
                fd = os.open(str(candidate), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            except FileExistsError:
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content_str)
            return str(candidate)
        raise OSError(errno.EEXIST, "Unable to create a unique output file")

    # Mermaid output
    if output_format == "mermaid" and tree_root:
        _report_progress("Rendering Mermaid diagram")
        mermaid_output = tree_to_mermaid(tree_root)
        saved_files = []

        if output_dir:
            mmd_path = _save_file(mermaid_output, "mmd")
            saved_files.append(mmd_path)

            if render_image:
                _report_progress("Rendering Mermaid PNG")
                png_path = mmd_path.replace(".mmd", ".png")
                err = render_mermaid_to_image(mermaid_output, png_path)
                if err is None:
                    saved_files.append(png_path)
                else:
                    saved_files.append(f"{png_path} ({err})")

            return json.dumps(
                {
                    "ok": True,
                    "saved_files": saved_files,
                    "message": f"Saved {len(saved_files)} file(s).",
                },
                ensure_ascii=False,
                indent=2,
            )

        return mermaid_output

    # Ontology output (JSON-LD)
    if output_format == "ontology":
        _report_progress("Building ontology")
        ontology = build_ontology(result, relations)
        json_output = json.dumps(ontology, ensure_ascii=False, indent=2)

        if output_dir:
            jsonld_path = _save_file(json_output, "jsonld")
            return json.dumps(
                {
                    "ok": True,
                    "saved_files": [jsonld_path],
                    "message": f"Saved ontology to {jsonld_path}",
                },
                ensure_ascii=False,
                indent=2,
            )

        return json_output

    # Interactive HTML output
    if output_format == "html":
        _report_progress("Building interactive HTML")
        ontology = build_ontology(result, relations)
        html_output = generate_ontology_html(
            ontology, title=f"Codebase Ontology - {root.name or str(root)}"
        )
        if output_dir:
            html_path = _save_file(html_output, "html")
            return json.dumps(
                {
                    "ok": True,
                    "saved_files": [html_path],
                    "message": f"Saved interactive ontology HTML to {html_path}",
                },
                ensure_ascii=False,
                indent=2,
            )
        return html_output

    # JSON output (standard)
    _report_progress("Serializing JSON output")
    if include_relations and relations:
        result["relations"] = relations

    json_output = json.dumps(result, ensure_ascii=False, indent=2)

    if output_dir:
        json_path = _save_file(json_output, "json")
        return json.dumps(
            {
                "ok": True,
                "saved_files": [json_path],
                "message": f"Saved to {json_path}",
            },
            ensure_ascii=False,
            indent=2,
        )

    return json_output


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: JSON payloads move under d; the mermaid/HTML
    renderings stay available as d.text so every return is the
    standard envelope."""
    raw = _run_tool_impl(args)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        if "ok" in payload and "msg" in payload:
            return raw
        message = payload.get("message")
        data = {
            k: v
            for k, v in payload.items()
            if k not in ("ok", "error")
            and not (k == "message" and isinstance(message, str))
        }
        if payload.get("ok", True):
            return make_std_response(
                True,
                message if isinstance(message, str) and message else "ok",
                data,
            )
        error = payload.get("error")
        if isinstance(error, dict):
            data["error"] = error
            return make_std_response(False, str(error.get("message") or "error"), data)
        return make_std_response(False, str(error or message or "error"), data)
    text = raw if isinstance(raw, str) else str(raw)
    first = text.splitlines()[0] if text.splitlines() else ""
    return make_std_response(True, first[:120], {"text": text})
