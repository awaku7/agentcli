"""apply_patch_tool

Apply unified diff or Begin Patch/Update File patches to files using pure Python (difflib).
No git or external patch command required.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_file_ops_extras import (
    current_workdir_root,
    ensure_within_workdir,
    make_backup_before_overwrite,
)

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:apply_patch"

MAX_READ_BYTES = 1_000_000
MAX_DIFF_OUTPUT_CHARS = 100_000
MAX_DIFF_OUTPUT_LINES = 400

# ---------------------------------------------------------------------------
# TOOL_SPEC
# ---------------------------------------------------------------------------
TOOL_SPEC: dict[str, Any] = {
    "load_order": -1,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "apply_patch",
        "description": _(
            "tool.description",
            default=(
                "Apply unified diff or Begin Patch/Update File patches using pure Python. "
                "Supports dry-run preview, whitespace tolerance, and CRLF preservation."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "apply patch",
                "patch file",
                "apply diff",
                "unified diff apply",
            ],
        ),
        "x_search_terms_en": [
            "apply patch",
            "patch file",
            "apply diff",
            "unified diff apply",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "patch_text": {
                    "type": "string",
                    "description": _(
                        "param.patch_text.description",
                        default="Patch text in unified diff or Begin Patch/Update File format.",
                    ),
                },
                "dry_run": {
                    "type": "boolean",
                    "description": _(
                        "param.dry_run.description",
                        default="If true, only preview what would be changed without applying.",
                    ),
                    "default": True,
                },
                "ignore_whitespace": {
                    "type": "boolean",
                    "description": _(
                        "param.ignore_whitespace.description",
                        default="Ignore whitespace differences when matching context lines.",
                    ),
                    "default": False,
                },
                "encoding": {
                    "type": "string",
                    "description": _(
                        "param.encoding.description",
                        default="File encoding (default: utf-8).",
                    ),
                    "default": "utf-8",
                },
                "preserve_line_endings": {
                    "type": "boolean",
                    "description": _(
                        "param.preserve_line_endings.description",
                        default="Preserve original line endings (CRLF/CR) in output.",
                    ),
                    "default": False,
                },
                "revert": {
                    "type": "boolean",
                    "description": _(
                        "param.revert.description",
                        default="Apply the patch in reverse (swap added/removed lines).",
                    ),
                    "default": False,
                },
                "strip": {
                    "type": "integer",
                    "description": _(
                        "param.strip.description",
                        default="Strip N leading path components from file paths in patch headers (like git apply -pN).",
                    ),
                    "default": 0,
                },
            },
            "required": ["patch_text"],
        },
    },
}


# ---------------------------------------------------------------------------
# Patch parsing
# ---------------------------------------------------------------------------
_HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")
_PATH_HEADER_RE = re.compile(r"^(?:---|\+\+\+)\s+(?P<path>.+)$")


@dataclass
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]
    section_context: str = ""
    update_file_format: bool = False


@dataclass
class _PatchFile:
    target_path: str
    hunks: list[_Hunk]
    source_path: str = ""


def _flush_patch(
    patches: list[_PatchFile], path: str, hunks: list[_Hunk], source: str = ""
) -> None:
    if path and hunks:
        patches.append(
            _PatchFile(target_path=path, hunks=list(hunks), source_path=source)
        )
        hunks.clear()


def _parse_update_file_patch(patch_text: str) -> list[_PatchFile] | None:
    """Parse the ``*** Begin Patch`` / ``*** Update File`` patch format.

    Hunk positions are inferred from cumulative source/destination line counts;
    the existing context matcher then locates each hunk in the target file.
    Return None when the input is not this patch format.
    """
    lines = patch_text.splitlines(keepends=True)
    meaningful = [line.rstrip() for line in lines if line.strip()]
    if not meaningful or meaningful[0] != "*** Begin Patch":
        return None
    if "*** End Patch" not in meaningful[1:]:
        raise ValueError("Update File patch is missing *** End Patch.")

    patches: list[_PatchFile] = []
    current_path = ""
    current_hunks: list[_Hunk] = []
    hunk_lines: list[str] | None = None
    hunk_context = ""
    old_cursor = 0
    new_cursor = 0

    def flush_hunk() -> None:
        nonlocal old_cursor, new_cursor, hunk_lines, hunk_context
        if hunk_lines is None:
            return
        old_count = sum(1 for line in hunk_lines if line[:1] in {" ", "-"})
        new_count = sum(1 for line in hunk_lines if line[:1] in {" ", "+"})
        if hunk_lines:
            current_hunks.append(
                _Hunk(
                    old_start=max(1, old_cursor + 1),
                    old_count=old_count,
                    new_start=max(1, new_cursor + 1),
                    new_count=new_count,
                    lines=hunk_lines,
                    section_context=hunk_context,
                    update_file_format=True,
                )
            )
            old_cursor += old_count
            new_cursor += new_count
        hunk_lines = None
        hunk_context = ""

    def flush_file() -> None:
        nonlocal current_hunks
        flush_hunk()
        if current_path and current_hunks:
            patches.append(_PatchFile(target_path=current_path, hunks=current_hunks))
        current_hunks = []

    for line in lines:
        text = line.rstrip()
        if text == "*** Begin Patch":
            continue
        if text == "*** End Patch":
            flush_file()
            break
        if text.startswith("*** Update File:"):
            flush_file()
            current_path = text[len("*** Update File:") :].strip()
            if not current_path:
                raise ValueError("Update File patch has an empty path.")
            old_cursor = 0
            new_cursor = 0
            continue
        if text == "*** End of File":
            continue
        if text.startswith("@@"):
            if not current_path:
                raise ValueError("Update File hunk appears before a file header.")
            flush_hunk()
            hunk_lines = []
            hunk_context = text[2:].strip()
            if hunk_context.endswith("@@"):
                hunk_context = hunk_context[:-2].strip()
            continue
        if hunk_lines is not None:
            if not line.strip() and line[:1] not in {" ", "+", "-"}:
                continue
            if line[:1] not in {" ", "+", "-", chr(92)}:
                raise ValueError(f"Invalid Update File hunk line: {text!r}")
            hunk_lines.append(line)
        elif text.strip():
            raise ValueError(f"Unexpected Update File patch line: {text!r}")

    return patches


def _parse_patch(patch_text: str) -> list[_PatchFile]:
    """Parse unified diff or Begin Patch/Update File text into patch entries."""
    update_patches = _parse_update_file_patch(patch_text)
    if update_patches is not None:
        return update_patches

    if "\r" in patch_text:
        patch_text = patch_text.replace("\r\n", "\n").replace("\r", "\n")

    lines = patch_text.splitlines(keepends=True)
    patches: list[_PatchFile] = []
    current_path = ""
    current_source = ""
    current_hunks: list[_Hunk] = []
    i = 0

    while i < len(lines):
        line = lines[i]
        m = _PATH_HEADER_RE.match(line.strip())
        if m and line.startswith("+++"):
            _flush_patch(patches, current_path, current_hunks, current_source)
            current_path = ""
            path = m.group("path").strip()
            if path.startswith("a/") or path.startswith("b/"):
                path = path[2:]
            current_path = path
            i += 1
            continue
        elif m and line.startswith("---"):
            _flush_patch(patches, current_path, current_hunks, current_source)
            current_path = ""
            path = m.group("path").strip()
            if path.startswith("a/") or path.startswith("b/"):
                path = path[2:]
            current_source = path
            i += 1
            continue

        m = _HUNK_HEADER_RE.match(line.strip())
        if m:
            old_start = int(m.group(1))
            old_count = int(m.group(2)) if m.group(2) else 1
            new_start = int(m.group(3))
            new_count = int(m.group(4)) if m.group(4) else 1
            hunk_lines: list[str] = []
            i += 1
            while i < len(lines):
                nl = lines[i]
                if nl.startswith("@@") and _HUNK_HEADER_RE.match(nl.strip()):
                    break
                if nl.startswith("---") or nl.startswith("+++"):
                    break
                hunk_lines.append(nl)
                i += 1
            current_hunks.append(
                _Hunk(
                    old_start=old_start,
                    old_count=old_count,
                    new_start=new_start,
                    new_count=new_count,
                    lines=hunk_lines,
                )
            )
            continue
        i += 1

    _flush_patch(patches, current_path, current_hunks, current_source)
    return patches


# ---------------------------------------------------------------------------
# Hunk application
# ---------------------------------------------------------------------------
def _detect_newline(text: str) -> str:
    crlf = text.count("\r\n")
    lf_only = text.count("\n") - crlf
    cr_only = text.count("\r") - crlf
    if crlf > lf_only and crlf > cr_only:
        return "\r\n"
    if cr_only > lf_only and cr_only > crlf:
        return "\r"
    return "\n"


def _convert_newlines(lines: list[str], target_nl: str) -> list[str]:
    if target_nl == "\n":
        return [line.replace("\r\n", "\n").replace("\r", "\n") for line in lines]
    if target_nl == "\r":
        result: list[str] = []
        for line in lines:
            s = line.replace("\r\n", "\n").replace("\r", "\n")
            if s.endswith("\n"):
                s = s[:-1] + "\r"
            result.append(s)
        return result
    # target_nl == "\r\n"
    result = []
    for line in lines:
        s = line.replace("\r\n", "\n").replace("\r", "\n")
        if s.endswith("\n"):
            s = s[:-1] + "\r\n"
        result.append(s)
    return result


def _strip_line_ending(s: str) -> str:
    if s.endswith("\r\n"):
        return s[:-2]
    if s.endswith("\n") or s.endswith("\r"):
        return s[:-1]
    return s


def _build_before_lines(hunk: _Hunk) -> list[str]:
    result: list[str] = []
    for line in hunk.lines:
        if not line:
            continue
        pr = line[0]
        if pr in (" ", "-"):
            result.append(line[1:])
    return result


def _build_after_lines(hunk: _Hunk) -> list[str]:
    result: list[str] = []
    for line in hunk.lines:
        if not line:
            continue
        pr = line[0]
        if pr in (" ", "+"):
            result.append(line[1:])
    return result


def _normalize_compare(s: str, ignore_whitespace: bool) -> str:
    s = _strip_line_ending(s)
    if ignore_whitespace:
        s = s.rstrip()
    return s


def _compute_fuzzy_threshold(before_lines: list[str]) -> int:
    """Minimum matching character count for fuzzy match (60% or 8 chars min)."""
    total_chars = sum(len(line.rstrip("\n").rstrip("\r")) for line in before_lines)
    return max(8, int(total_chars * 0.6))


def _find_hunk_position(
    text_lines: list[str],
    before_lines: list[str],
    start_line: int,
    ignore_whitespace: bool,
    exact_only: bool = False,
) -> int | None:
    if not before_lines:
        return min(start_line, len(text_lines))

    n_before = len(before_lines)
    n_text = len(text_lines)
    if n_before > n_text:
        return None

    norm_before = [_normalize_compare(line, ignore_whitespace) for line in before_lines]

    # Exact match: search outward from hint
    search_start = min(start_line, n_text - n_before)
    seen: set[int] = set()
    for offset in range(n_text - n_before + 1):
        for pos in (search_start + offset, search_start - offset):
            if 0 <= pos <= n_text - n_before and pos not in seen:
                seen.add(pos)
                ok = True
                for j in range(n_before):
                    if (
                        _normalize_compare(text_lines[pos + j], ignore_whitespace)
                        != norm_before[j]
                    ):
                        ok = False
                        break
                if ok:
                    return pos

    if exact_only:
        # Deletion hunks must match exactly (modulo the whitespace tolerance
        # the caller explicitly requested); a fuzzy match could delete a
        # file whose content changed after the patch was generated.
        return None

    # Fuzzy match: SequenceMatcher, require 60% chars or 8 chars minimum
    before_text = "\n".join(norm_before)
    text_block = "\n".join(
        _normalize_compare(line, ignore_whitespace) for line in text_lines
    )
    if not before_text or not text_block:
        return None

    # Allowed position offset: reject positions more than max_offset from start_line
    max_offset = max(10, len(before_lines) * 2)

    threshold = _compute_fuzzy_threshold(before_lines)
    matcher = difflib.SequenceMatcher(None, before_text, text_block)
    best_pos = None
    best_size = 0
    for m in matcher.get_matching_blocks():
        if m.size > best_size and m.size >= threshold:
            line_pos = text_block[: m.b].count("\n")
            if 0 <= line_pos <= n_text - n_before:
                # Confirm that the position is not too far from start_line
                if abs(line_pos - start_line) <= max_offset:
                    best_pos = line_pos
                    best_size = m.size
    return best_pos


def _find_section_context_position(
    text_lines: list[str],
    section_context: str,
    before_lines: list[str],
    ignore_whitespace: bool,
) -> int | None:
    """Resolve an Update File ``@@ context`` hint to a safe line position."""
    context = _normalize_compare(section_context.strip(), ignore_whitespace)
    if not context:
        return None
    matches = [
        index
        for index, line in enumerate(text_lines)
        if context in _normalize_compare(line, ignore_whitespace)
    ]
    # A non-unique section hint is ambiguous; fail rather than patch a random
    # occurrence of a common method or class name.
    if len(matches) != 1:
        return None
    anchor = matches[0]
    if before_lines and context in _normalize_compare(
        before_lines[0], ignore_whitespace
    ):
        return anchor
    # A section marker locates the hunk; body lines follow it. For an
    # additions-only hunk, this is the insertion point immediately after it.
    return min(anchor + 1, len(text_lines))


def _apply_hunk_to_text(
    text: str,
    hunk: _Hunk,
    ignore_whitespace: bool,
    revert: bool,
    preserve: bool,
    exact_only: bool = False,
) -> tuple[str, bool, str]:
    text_lines = text.splitlines(keepends=True)
    before = _build_before_lines(hunk)
    after = _build_after_lines(hunk)

    if revert:
        before, after = after, before

    if preserve:
        target_nl = _detect_newline(text)
        after = _convert_newlines(after, target_nl)

    # A reverse patch matches the original new-side line number, not old_start.
    hint_start = hunk.new_start if revert else hunk.old_start
    hint_line = None
    if hunk.update_file_format and hunk.section_context:
        hint_line = _find_section_context_position(
            text_lines, hunk.section_context, before, ignore_whitespace
        )
        if hint_line is None:
            return text, False, ""

    if hint_line is None:
        # An empty source range is an insertion point and may be at EOF, so
        # only reject an out-of-range start when the hunk needs source lines.
        if before and hint_start > len(text_lines) and hint_start > 0:
            return text, False, ""
        hint_line = max(0, min(hint_start - 1, len(text_lines)))

    pos = _find_hunk_position(
        text_lines, before, hint_line, ignore_whitespace, exact_only
    )

    if pos is None:
        return text, False, ""

    # If before and after are identical, there is effectively no change (the caller detects an empty diff)
    if before == after:
        return text, True, ""

    new_lines = text_lines[:pos] + after + text_lines[pos + len(before) :]
    new_text = "".join(new_lines)

    diff_preview = "".join(
        difflib.unified_diff(
            text_lines[pos : pos + len(before)],
            after,
            fromfile="a/original",
            tofile="b/modified",
            n=2,
        )
    )[:2000]

    return new_text, True, diff_preview


def _strip_path(path: str, strip: int) -> str:
    if strip <= 0:
        return path
    parts = path.replace("\\", "/").split("/")
    return "/".join(parts[strip:])


def patch_targets(args: dict[str, Any]) -> list[str]:
    """Every file that applying this patch could read, write or delete."""
    strip = int(args.get("strip", 0))
    return [
        _strip_path(path, strip)
        for patch in _parse_patch(str(args.get("patch_text") or ""))
        for path in (patch.source_path, patch.target_path)
        if path and path not in {"/dev/null", "dev/null"}
    ]


def _read_file(path: str, encoding: str, preserve: bool) -> str:
    abspath = ensure_within_workdir(path)
    size = os.path.getsize(abspath)
    if size > MAX_READ_BYTES:
        raise ValueError(
            _(
                "err.file_too_large",
                default="File too large: %(size)s bytes (max %(max_bytes)s)",
            )
            % {"size": size, "max_bytes": MAX_READ_BYTES}
        )
    nl = "" if preserve else None
    with open(abspath, "r", encoding=encoding, errors="replace", newline=nl) as f:
        content = f.read()
    if not preserve and "\r" in content:
        content = content.replace("\r\n", "\n").replace("\r", "\n")
    return content


def _write_file(path: str, text: str, encoding: str, preserve: bool) -> None:
    abspath = ensure_within_workdir(path)
    nl = "" if preserve else None
    with open(abspath, "w", encoding=encoding, newline=nl) as f:
        f.write(text)


def _remove_file(path: str) -> None:
    """Remove the named file, keeping the workdir guard.

    When the target itself is a symlink, remove the link rather than its
    referent: ensure_within_workdir resolves symlinks, so removing the
    resolved path would delete the file the link points at and leave a
    dangling link behind. The link's parent directory must still resolve
    inside the workdir.
    """
    lexical = Path(current_workdir_root(), path)
    if os.path.islink(lexical):
        ensure_within_workdir(str(lexical.parent))
        os.remove(lexical)
        return
    os.remove(ensure_within_workdir(path))


# ---------------------------------------------------------------------------
# run_tool
# ---------------------------------------------------------------------------
def _run_tool_impl(args: dict[str, Any]) -> str:
    try:
        patch_text = str(args.get("patch_text", "") or "")
        dry_run = bool(args.get("dry_run", True))
        ignore_whitespace = bool(args.get("ignore_whitespace", False))
        encoding = str(args.get("encoding", "utf-8")).strip()
        preserve_line_endings = bool(args.get("preserve_line_endings", False))
        revert = bool(args.get("revert", False))
        strip = int(args.get("strip", 0))

        if not patch_text.strip():
            return json.dumps(
                {
                    "ok": False,
                    "error": _("err.patch_empty", default="patch_text is empty."),
                },
                ensure_ascii=False,
            )

        patch_files = _parse_patch(patch_text)
        if not patch_files:
            return json.dumps(
                {
                    "ok": False,
                    "error": _(
                        "err.no_hunks", default="No valid hunks found in patch text."
                    ),
                },
                ensure_ascii=False,
            )

        results: list[dict[str, Any]] = []
        total_added = 0
        total_removed = 0
        total_hunks = 0
        total_applied = 0
        all_ok = True

        for pf in patch_files:
            patch_is_deletion = pf.target_path in {"/dev/null", "dev/null"}
            patch_is_creation = pf.source_path in {"/dev/null", "dev/null"}
            is_deletion = patch_is_deletion if not revert else patch_is_creation
            is_creation = patch_is_creation if not revert else patch_is_deletion
            target = _strip_path(
                pf.source_path if patch_is_deletion else pf.target_path, strip
            )
            file_result: dict[str, Any] = {
                "target": target,
                "hunks_total": len(pf.hunks),
                "hunks_applied": 0,
                "hunks_failed": 0,
                "changed": False,
            }
            if is_deletion:
                file_result["deleted"] = True
            if is_creation:
                file_result["created"] = True

            try:
                abspath = ensure_within_workdir(target)
                lexical_path = os.path.join(current_workdir_root(), target)
                target_exists = os.path.lexists(lexical_path)
                if is_creation:
                    if target_exists:
                        raise FileExistsError(f"file already exists: {target}")
                    content = ""
                else:
                    if not target_exists:
                        raise FileNotFoundError(f"file not found: {target}")
                    content = _read_file(abspath, encoding, preserve_line_endings)
            except Exception as e:
                file_result["error"] = str(e)
                file_result["ok"] = False
                all_ok = False
                results.append(file_result)
                continue

            current = content
            applied_hunks = 0
            failed_hunks = 0
            hunk_details: list[dict[str, Any]] = []

            for hunk in pf.hunks:
                new_text, applied, diff = _apply_hunk_to_text(
                    current,
                    hunk,
                    ignore_whitespace,
                    revert,
                    preserve_line_endings,
                    exact_only=is_deletion,
                )
                if applied:
                    current = new_text
                    # An empty diff_preview means there is effectively no change (before == after)
                    if diff:
                        applied_hunks += 1
                        total_applied += 1
                        for hl in hunk.lines:
                            p = hl[0] if hl else " "
                            if p == "+":
                                if revert:
                                    total_removed += 1
                                else:
                                    total_added += 1
                            elif p == "-":
                                if revert:
                                    total_added += 1
                                else:
                                    total_removed += 1
                    hunk_details.append(
                        {
                            "applied": True,
                            "old_start": hunk.old_start,
                            "diff_preview": diff[:500],
                        }
                    )
                else:
                    failed_hunks += 1
                    hunk_details.append(
                        {
                            "applied": False,
                            "old_start": hunk.old_start,
                            "error": _(
                                "err.hunk_not_found",
                                default="Context not found in file.",
                            ),
                        }
                    )

            file_result["hunks_applied"] = applied_hunks
            file_result["hunks_failed"] = failed_hunks
            file_result["changed"] = applied_hunks > 0
            file_result["ok"] = failed_hunks == 0
            if failed_hunks > 0:
                all_ok = False

            # A deletion patch is only safe to carry out when every hunk
            # applied and nothing of the file remains; otherwise the file
            # must be left untouched.
            deletion_blocked = is_deletion and (failed_hunks > 0 or current != "")
            if is_deletion and failed_hunks == 0 and current != "":
                file_result["error"] = _(
                    "err.deletion_leaves_content",
                    default="Deletion patch does not remove the entire file content.",
                )
                file_result["ok"] = False
                all_ok = False

            if dry_run:
                file_result["dry_run"] = True
            elif applied_hunks > 0 and not deletion_blocked:
                try:
                    if is_deletion:
                        backup = make_backup_before_overwrite(abspath)
                        _remove_file(target)
                        if backup is not None:
                            file_result["backup"] = backup
                    elif is_creation:
                        _write_file(target, current, encoding, preserve_line_endings)
                    else:
                        backup = make_backup_before_overwrite(abspath)
                        _write_file(target, current, encoding, preserve_line_endings)
                        if backup is not None:
                            file_result["backup"] = backup
                except Exception as e:
                    file_result["error"] = str(e)
                    file_result["ok"] = False
                    all_ok = False

            file_result["hunks"] = hunk_details
            results.append(file_result)
            total_hunks += len(pf.hunks)

        summary = _(
            "summary.applied",
            default="%(applied)s of %(total)s hunk(s) applied to %(files)s file(s). "
            "%(added)s line(s) added, %(removed)s line(s) removed.",
        ) % {
            "applied": total_applied,
            "total": total_hunks,
            "files": len(patch_files),
            "added": total_added,
            "removed": total_removed,
        }

        return json.dumps(
            {
                "ok": all_ok,
                "dry_run": dry_run,
                "summary": summary,
                "files": results,
                "total_hunks": total_hunks,
                "total_applied": total_applied,
                "total_added": total_added,
                "total_removed": total_removed,
            },
            ensure_ascii=False,
        )

    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
        )


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    dry_run = (args or {}).get("dry_run", True)
    if dry_run is None:
        dry_run = True
    action = (
        _("describe.preview", default="Previewing patch changes for the target files")
        if bool(dry_run)
        else _("describe.apply", default="Applying the patch to the target file")
    )
    patch_text = str((args or {}).get("patch_text") or "")
    revert = bool((args or {}).get("revert", False))
    try:
        patches = _parse_patch(patch_text)
    except Exception:
        patches = []
    if not patches:
        return str(
            _(
                "describe.invalid_patch",
                default="The patch could not be parsed and will not be applied.",
            )
        )

    if revert:
        reverse_action = str(_("describe.reverse", default="Reversing patch"))
        if bool(dry_run):
            action = (
                str(
                    _(
                        "describe.preview",
                        default="Previewing patch changes for the target files",
                    )
                )
                + ": "
                + reverse_action
            )
        else:
            action = reverse_action
    summary = str(
        _(
            "describe.summary",
            default="%(action)s.",
            action=action,
        )
    )
    # The target paths live inside patch_text, so the generic content
    # tier cannot show them; pass them as a derived detail line.
    paths: list[str] = []
    for patch in patches:
        path = patch.target_path
        if not path or path in {"/dev/null", "dev/null"}:
            path = patch.source_path
        if path and path not in {"/dev/null", "dev/null"} and path not in paths:
            paths.append(path)
    if paths:
        preview = paths[:3]
        rendered = json.dumps(preview, ensure_ascii=False, separators=(",", ":"))
        if len(paths) > len(preview):
            rendered += f" (+{len(paths) - len(preview)} more)"
        summary += f"\npaths={rendered}"
    return summary


TOOL_DESCRIBER = describe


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
