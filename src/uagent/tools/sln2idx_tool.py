from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .index_tool_helpers import read_index_source, resolve_index_path

_ = make_tool_translator(__file__)

TOOL_SPEC = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "sln2idx",
        "description": _(
            "tool.description",
            default="Parse Visual Studio .sln and .slnx solution files into a numbered index or a selected section.",
        ),
        "x_parallel_safe": True,
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to a .sln or .slnx file.",
                },
                "mode": {"type": "string", "enum": ["index", "section"]},
                "section": {
                    "type": "integer",
                    "description": _(
                        "param.section.description",
                        default="Section number for section mode.",
                    ),
                },
            },
            "required": ["path", "mode"],
            "additionalProperties": False,
        },
    },
}

_PROJECT = re.compile(
    r'^Project\("(?P<type>[^"]+)"\) = "(?P<name>[^"]+)", "(?P<path>[^"]+)", "(?P<guid>[^"]+)"'
)


def _sln_sections(source: str, *, slnx: bool = False) -> list[tuple[str, str]]:
    projects: list[dict[str, str]] = []
    configurations: list[str] = []
    dependencies: list[str] = []
    if slnx:
        root = ET.fromstring(source)
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1].lower() == "project":
                attrs = {key.lower(): value for key, value in node.attrib.items()}
                projects.append(
                    {
                        "name": attrs.get("name") or attrs.get("path") or "(unnamed)",
                        "path": attrs.get("path") or attrs.get("file") or "",
                        "guid": attrs.get("guid") or "",
                        "type": attrs.get("type") or "",
                    }
                )
        configurations = [
            f"{node.tag.rsplit('}', 1)[-1]}={value}"
            for node in root.iter()
            if (value := node.attrib.get("configuration"))
        ]
    else:
        for line in source.splitlines():
            match = _PROJECT.match(line.strip())
            if match:
                projects.append(match.groupdict())
            if (
                "SolutionConfigurationPlatforms" in line
                or "ProjectConfigurationPlatforms" in line
            ):
                configurations.append(line.strip())
            if "ProjectSection(ProjectDependencies)" in line:
                dependencies.append(line.strip())

    project_text = (
        "\n".join(
            f"  {p['name']} | {p['path']} | {p['guid']} | type={p['type']}"
            for p in projects
        )
        or "  (none)"
    )
    return [
        ("Projects", project_text),
        (
            "Solution configuration lines",
            "\n".join(f"  {line}" for line in configurations) or "  (none)",
        ),
        (
            "Dependencies / project sections",
            "\n".join(f"  {line}" for line in dependencies) or "  (none)",
        ),
    ]


def run_tool(args: dict[str, Any]) -> str:
    path = str(args.get("path", ""))
    if not path:
        return make_std_response(
            False,
            _("err.path_required", default="Error: 'path' is required."),
            status="invalid_args",
        )
    try:
        safe = resolve_index_path(path)
        if not os.path.isfile(safe):
            raise FileNotFoundError(path)
        extension = os.path.splitext(safe)[1].lower()
        if extension not in {".sln", ".slnx"}:
            raise ValueError("only .sln and .slnx files are supported")
        source = read_index_source(safe)
        if "<!DOCTYPE" in source.upper() or "<!ENTITY" in source.upper():
            raise ValueError("DTD and external entities are not allowed")
        sections = _sln_sections(source, slnx=extension == ".slnx")
    except Exception as exc:
        return make_std_response(
            False,
            _("err.parse_error", default="Error parsing solution: {exc}", exc=str(exc)),
        )
    if args.get("mode", "index") == "section":
        try:
            number = int(args.get("section"))
        except (TypeError, ValueError):
            return make_std_response(
                False,
                _(
                    "err.section_invalid",
                    default="Error: 'section' must be an integer.",
                ),
            )
        if number < 1 or number > len(sections):
            return make_std_response(
                False,
                _(
                    "err.section_not_found",
                    default="Error: section must be between 1 and {total}.",
                    total=len(sections),
                ),
            )
        label, body = sections[number - 1]
        _idx_text = f"Section {number}: {label}\n---\n{body}"
        return make_std_response(
            True,
            _idx_text.splitlines()[0] if _idx_text else "",
            {"text": _idx_text},
        )
    lines = [f"Solution: {path}", "---"]
    for index, (label, body) in enumerate(sections, 1):
        lines.append(f"{index}. {label} ({len(body.splitlines())} entries)")
    lines += ["---", f"Total sections: {len(sections)}"]
    _idx_text = "\n".join(lines)
    return make_std_response(
        True,
        _idx_text.splitlines()[0] if _idx_text else "",
        {"text": _idx_text},
    )
