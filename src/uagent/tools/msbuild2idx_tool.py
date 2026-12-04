from __future__ import annotations

import os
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
        "name": "msbuild2idx",
        "description": _(
            "tool.description",
            default="Parse MSBuild XML project files such as .csproj, .fsproj, .vbproj, .vcxproj, .props, and .targets into a numbered index or a selected section.",
        ),
        "x_parallel_safe": True,
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to an MSBuild XML file.",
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

_SUPPORTED = {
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
_MAX_BYTES = 20_000_000


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse(path: str) -> tuple[ET.Element, str]:
    if os.path.splitext(path)[1].lower() not in _SUPPORTED:
        raise ValueError(f"unsupported MSBuild extension: {os.path.splitext(path)[1]}")
    if os.path.getsize(path) > _MAX_BYTES:
        raise ValueError("file is too large")
    source = read_index_source(path)
    if "<!DOCTYPE" in source.upper() or "<!ENTITY" in source.upper():
        raise ValueError("DTD and external entities are not allowed")
    return ET.fromstring(source), source


def _sections(root: ET.Element) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    for child in root:
        tag = _local(child.tag)
        if tag in {"PropertyGroup", "ItemGroup", "ImportGroup", "Target", "Choose"}:
            condition = child.attrib.get("Condition")
            label = tag + (f" [Condition: {condition}]" if condition else "")
            lines = []
            for node in child:
                name = _local(node.tag)
                include = (
                    node.attrib.get("Include")
                    or node.attrib.get("Update")
                    or node.attrib.get("Remove")
                )
                value = (node.text or "").strip()
                detail = name
                if include:
                    detail += f" Include={include}"
                if value:
                    detail += f" = {value}"
                lines.append(f"  {detail}")
            sections.append((label, "\n".join(lines) or "  (empty)"))
    return sections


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
        root, source = _parse(safe)
        sections = _sections(root)
    except Exception as exc:
        return make_std_response(
            False,
            _(
                "err.parse_error",
                default="Error parsing MSBuild file: {exc}",
                exc=str(exc),
            ),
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
    lines = [f"MSBuild project: {path}", "---"]
    lines.append(f"Root: {_local(root.tag)}")
    sdk = root.attrib.get("Sdk")
    if sdk:
        lines.append(f"SDK: {sdk}")
    lines.append(f"Bytes: {len(source.encode('utf-8'))}")
    for index, (label, body) in enumerate(sections, 1):
        lines.append(f"{index}. {label} ({len(body.splitlines())} entries)")
    lines.append("---")
    lines.append(f"Total sections: {len(sections)}")
    _idx_text = "\n".join(lines)
    return make_std_response(
        True,
        _idx_text.splitlines()[0] if _idx_text else "",
        {"text": _idx_text},
    )
