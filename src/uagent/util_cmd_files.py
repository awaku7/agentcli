"""File-system related :commands (cd, ls, cp, mv, rm, head, tail, ...).

Moved from util_tools.py.
"""

from __future__ import annotations

import glob
import json
import os
import shlex
import shutil
from pathlib import Path
from typing import Any

from . import tools
from .i18n import _
from .util_message import _format_cwd_system_content, _insert_cwd_system_message

# Default translation function used when core.tr is not provided.
tr = _
tr_ = _


def _handle_cmd_cd(
    arg: str,
    messages_ref: list[dict[str, Any]],
    *,
    core: Any,
    tr: Any,
) -> bool:
    a = (arg or "").strip()
    if not a:
        print(_(":cd <path>"))
        return True

    try:
        prev = os.getcwd()
        expanded = os.path.expandvars(os.path.expanduser(a))
        target = os.path.abspath(expanded)

        if not os.path.isdir(target):
            print(
                _("[cd] Directory does not exist: %(src)s -> %(dst)s")
                % {"src": a, "dst": target}
            )
            return True

        os.chdir(target)
        now = os.getcwd()

        # Record cwd change into message history + log.
        try:
            msg = {
                "role": "system",
                "content": _format_cwd_system_content(
                    event="cd",
                    path=now,
                    extra={"prev": prev, "src": a, "resolved": target},
                ),
            }
            _insert_cwd_system_message(messages_ref, msg)
            core.log_message(msg)
        except Exception:
            pass

        print(_("[cd] workdir = %(path)s") % {"path": now})
    except Exception as e:
        print(
            _("[cd error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )

    return True


def _handle_cmd_reload(
    arg: str,
    messages_ref: list[dict[str, Any]],
    *,
    core: Any,
    tr: Any,
) -> bool:
    """Read the instruction files again (AGENTS.md / CLAUDE.md, rules).

    New and changed files are loaded without asking; see
    ``reload_instruction_files``.
    """
    try:
        from .runtime.nested_instructions import refresh_added_instructions
        from .runtime.runtime_instructions import reload_instruction_files

        counts = [
            reload_instruction_files(messages_ref, workdir=_logs_scope_workdir(core)),
            refresh_added_instructions(messages_ref),
        ]
        count = sum(item or 0 for item in counts)
        if any(item is not None for item in counts):
            # Replaced and removed files must not come back on a resume.
            from .util_cmd_session import _persist_messages_with_warn

            _persist_messages_with_warn(messages_ref, core=core, label="reload")
            # A Responses API server remembers the earlier text: send the
            # whole conversation again instead of continuing from it.
            clear = getattr(core, "clear_responses_continuation", None)
            if callable(clear):
                clear()
        if not count:
            print(tr("[reload] No new instruction files found."))
            return True

        print(
            tr("[reload] Loaded %(count)d new instruction file(s).") % {"count": count}
        )
    except Exception as e:
        print(
            tr("[reload error] %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )

    return True


def _handle_cmd_instructions(
    arg: str, messages_ref: list[dict[str, Any]], *, core: Any
) -> bool:
    """Show the instruction files in the conversation, and those left out."""
    from .runtime.instruction_report import format_report, given_files

    try:
        words = (arg or "").split()
        if not words:
            print(format_report(messages_ref, _logs_scope_workdir(core)))
            return True
        if len(words) == 2 and words[0] == "show" and words[1].isdecimal():
            files = given_files(messages_ref)
            number = int(words[1])
            if 1 <= number <= len(files):
                print(files[number - 1].text)
                return True
        print(_("Usage:") + " :instructions [show <n>]")
    except Exception as e:
        print(_("[Command Error] %(err)s") % {"err": e})
    return True


def _handle_cmd_ls(arg: str, *, tr: Any) -> bool:
    target = (arg or "").strip() or "."

    try:
        expanded = os.path.expandvars(os.path.expanduser(target))
        has_glob = any(ch in expanded for ch in ("*", "?", "["))

        if has_glob:
            matches = glob.glob(expanded, recursive=True)
            if not matches:
                print(
                    tr("[ls] No matching paths: %(src)s -> %(expanded)s")
                    % {"src": target, "expanded": expanded}
                )
                return True

            items = []
            for p in matches:
                try:
                    p_exp = os.path.expandvars(os.path.expanduser(p))
                    p_abs = os.path.abspath(p_exp)
                    is_dir = os.path.isdir(p_abs)
                    size = os.path.getsize(p_abs) if os.path.isfile(p_abs) else 0
                except Exception:
                    p_abs = os.path.abspath(p)
                    is_dir = os.path.isdir(p_abs)
                    size = 0

                base = os.path.basename(p_abs.rstrip(os.sep)) or p_abs
                items.append(
                    (0 if is_dir else 1, base.lower(), base, p_abs, is_dir, size)
                )

            items.sort(key=lambda x: (x[0], x[1]))

            print(tr("[ls] %(path)s") % {"path": expanded})
            for _ord, _key, name, p_abs, is_dir, size in items:
                if is_dir:
                    print(
                        tr("  [D] %(name)s -> %(path)s") % {"name": name, "path": p_abs}
                    )
                else:
                    print(
                        tr("  [F] %(name)s (%(size)d bytes) -> %(path)s")
                        % {"name": name, "size": size, "path": p_abs}
                    )
            return True

        target_abs = os.path.abspath(expanded)
        if os.path.isfile(target_abs):
            try:
                size = os.path.getsize(target_abs)
            except OSError:
                size = 0
            print(
                tr("[ls] [F] %(path)s (%(size)d bytes)")
                % {
                    "path": target_abs,
                    "size": size,
                }
            )
            return True
        if not os.path.isdir(target_abs):
            print(
                tr("[ls] Directory does not exist: %(src)s -> %(dst)s")
                % {"src": target, "dst": target_abs}
            )
            return True

        entries = []
        for name in os.listdir(target_abs):
            p = os.path.join(target_abs, name)
            try:
                st = os.stat(p)
                is_dir = os.path.isdir(p)
                size = st.st_size
            except Exception:
                is_dir = os.path.isdir(p)
                size = 0

            entries.append((0 if is_dir else 1, name.lower(), name, is_dir, size))

        entries.sort(key=lambda x: (x[0], x[1]))

        print(tr("[ls] %(path)s") % {"path": target_abs})
        for _ord, _key, name, is_dir, size in entries:
            if is_dir:
                print(tr("  [D] %(name)s") % {"name": name})
            else:
                print(
                    tr("  [F] %(name)s (%(size)d bytes)") % {"name": name, "size": size}
                )
    except Exception as e:
        print(
            tr("[ls error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )

    return True


def _logs_scope_workdir(core: Any) -> str:
    """Default :logs scope: the bound Web room's base_dir, else the cwd.

    A Web room can sit in a different directory from the server process
    (``Room.set_base_dir()`` never chdirs), so the process cwd is only
    the fallback for non-Web callers.
    """
    owner = core
    try:
        from .util_cmd_session import _session_selection_owner

        owner = _session_selection_owner(core)
    except Exception:
        owner = core
    base_dir = str(getattr(owner, "base_dir", "") or "").strip()
    return base_dir or os.getcwd()


def _handle_cmd_logs(arg: str, *, core: Any, tr: Any) -> bool:
    # In sqlite-only mode, :logs is backed by the session store. The legacy
    # JSONL path remains available in dual/jsonl mode.
    if (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    ):
        store = core.session_store
        a = (arg or "").strip()
        if a.lower().startswith("pdf"):
            print(
                "[logs] Use :sessions pdf <session_id> [output.pdf] [--max N|all] [--full] in sqlite mode."
            )
            return True
        try:
            from .util_cmd_session import _session_selection_owner

            selection_owner = _session_selection_owner(core)
            # Default scope is the current workdir; --global lists every
            # workdir. "all"/--all only lifts the count limit.
            global_scope = False
            show_all = False
            verbose = False
            limit = 10
            for token in a.split():
                low = token.lower()
                if low == "--global":
                    global_scope = True
                elif low in {"--verbose", "-v"}:
                    verbose = True
                elif low in {"all", "-a", "--all"}:
                    show_all = True
                elif token.isdigit():
                    limit = max(1, int(token))
                else:
                    print(
                        tr(
                            "[logs] Invalid argument: %(arg)r (specify all / --all / -a / number / --global / --verbose / pdf <index>)"
                        )
                        % {"arg": a}
                    )
                    return True
            workdir = None if global_scope else _logs_scope_workdir(core)
            rows = store.list_sessions(
                limit=None if show_all else limit,
                exclude_session_id=getattr(selection_owner, "session_id", None),
                workdir=workdir,
            )
            if global_scope:
                print(tr("[logs] all workdirs"))
            else:
                print(tr("[logs] workdir: %(path)s") % {"path": workdir})
            from .util_cmd_session import (
                _print_session_compact_row,
                _print_session_list_row,
            )

            selection_owner._session_search_results = {
                index: row["session_id"] for index, row in enumerate(rows)
            }
            print_row = (
                _print_session_list_row if verbose else _print_session_compact_row
            )
            for index, row in enumerate(rows):
                print_row(index, row)
            if not rows and not global_scope:
                print(
                    tr(
                        "[logs] No sessions found for this workdir. Use :logs --global to list all workdirs."
                    )
                )
            return True
        except Exception as exc:
            print("[logs] SQLite session listing failed: " + str(exc))
            return True

    show_all = False
    limit = 10
    global_scope = False
    export_pdf_index = None
    pdf_options: dict[str, Any] = {}

    a = (arg or "").strip()
    parts = a.split() if a else []
    # The JSONL view is already a compact single-line listing, so accept the
    # same flag as SQLite mode without changing its presentation.
    parts = [part for part in parts if part.lower() not in {"--verbose", "-v"}]
    if any(part.lower() == "--global" for part in parts):
        global_scope = True
        parts = [part for part in parts if part.lower() != "--global"]
    if parts:
        cmd = parts[0].lower()

        if cmd == "pdf":
            from .util_pdf_export import parse_pdf_options

            parsed = parse_pdf_options(parts)
            if parsed is not None:
                parts, pdf_options = parsed
            if parsed is not None and len(parts) >= 2:
                try:
                    export_pdf_index = int(parts[1])
                except ValueError:
                    print(_("[logs] Invalid PDF index: '%(idx)s'") % {"idx": parts[1]})
                    return True
            else:
                print(
                    _(
                        "[logs] Usage: :logs pdf <index> [output_path] [--max N|all] [--full]"
                    )
                )
                return True
        elif cmd in ("--all", "-a", "all"):
            show_all = True
        else:
            try:
                limit = int(cmd)
            except Exception:
                print(
                    tr(
                        "[logs] Invalid argument: %(arg)r (specify all / --all / -a / number / --global / --verbose / pdf <index>)"
                    )
                    % {"arg": a}
                )
                return True

    if export_pdf_index is not None:
        # Resolve against the displayed listing when one was shown
        # (even an empty one); only fall back to every log file when
        # no listing exists yet.
        files = None
        view = getattr(core, "last_log_view", None)
        if callable(view):
            try:
                from .util_cmd_session import _session_selection_owner

                files = view(_session_selection_owner(core))
            except Exception:
                files = None
        if files is None:
            files = core.find_log_files(exclude_current=True)
        if not files:
            print(_("[logs] No log files found."))
            return True
        if export_pdf_index < 0 or export_pdf_index >= len(files):
            print(
                _("[logs] Index %(idx)s is out of range (0-%(max)s).")
                % {"idx": export_pdf_index, "max": len(files) - 1}
            )
            return True

        log_path = files[export_pdf_index]
        # If output path is provided as third argument, use it; else default to cwd
        if len(parts) >= 3:
            output_path = parts[2]
        else:
            # Strip "scheck_log_" prefix from filename for the default PDF name
            basename = os.path.basename(log_path)
            if basename.startswith("scheck_log_"):
                basename = basename[len("scheck_log_") :]
            output_path = os.path.join(os.getcwd(), basename + ".pdf")

        # Call the pdf_export tool
        from uagent.tools.pdf_export_tool import run_tool as pdf_export_run

        from .util_pdf_export import result_message

        result = pdf_export_run(
            {"log_path": log_path, "output_path": output_path, **pdf_options}
        )
        print(result_message(result))
        return True

    from .util_cmd_session import _session_selection_owner

    core.list_logs(
        limit=limit,
        show_all=show_all,
        workdir=None if global_scope else _logs_scope_workdir(core),
        view_owner=_session_selection_owner(core),
    )
    return True


def _handle_cmd_tools(*, tr: Any) -> bool:
    try:
        tool_specs = tools.get_tool_specs() or []
        if not tool_specs:
            print(_("[tools] No tools loaded."))
            return True

        print(_("[tools] Loaded %(n)d tools") % {"n": len(tool_specs)})
        for spec in tool_specs:
            fn = (spec or {}).get("function") or {}
            name = fn.get("name") or "(unknown)"
            desc = (fn.get("description") or "").strip()
            if desc:
                print(_("- %(name)s: %(desc)s") % {"name": name, "desc": desc})
            else:
                print(_("- %(name)s") % {"name": name})
    except Exception as e:
        print(
            _("[tools error] %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )

    return True


def _strip_outer_quotes(s: str) -> str:
    """Strip matching outer quotes (single/double) from a string."""
    s = s.strip()
    if len(s) >= 2 and s[0] in ('"', "'") and s[0] == s[-1]:
        return s[1:-1]
    return s


def _normalize_cp_mv_args(raw: str) -> tuple[list[str], bool, bool]:
    try:
        items = shlex.split(raw, posix=False)
    except Exception as e:
        raise ValueError(tr("failed to parse arguments: %(err)s") % {"err": e}) from e

    if not items:
        raise ValueError(tr("missing arguments"))

    overwrite = False
    mkdirs = False
    paths: list[str] = []
    for item in items:
        clean = _strip_outer_quotes(item)
        low = clean.lower()
        if low in ("-f", "--overwrite", "--force"):
            overwrite = True
            continue
        if low in ("-p", "--mkdirs", "--parents"):
            mkdirs = True
            continue
        paths.append(clean)

    if len(paths) < 2:
        raise ValueError(tr("src and dst are required"))

    return paths, overwrite, mkdirs


def _resolve_copy_move_target(src: Path, dst_raw: str) -> Path:
    dst_expanded = os.path.expandvars(os.path.expanduser(dst_raw))
    dst = Path(dst_expanded)
    if dst.exists() and dst.is_dir():
        return dst / src.name
    if dst_raw.endswith((os.sep, "/", os.altsep or "")):
        return dst / src.name
    return dst


def _remove_existing_path(target: Path) -> None:
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink()


def _handle_cmd_cp(arg: str, *, tr: Any) -> bool:
    raw = (arg or "").strip()
    if not raw:
        print(tr(":cp <src> <dst> [-f|--overwrite] [-p|--mkdirs]"))
        return True

    try:
        items, overwrite, mkdirs = _normalize_cp_mv_args(raw)
    except Exception as e:
        print(
            tr("[cp error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True

    src_raw, dst_raw = items[0], items[1]
    try:
        src = Path(src_raw).expanduser().resolve()
        target = _resolve_copy_move_target(src, dst_raw)
        if target == src:
            print(
                tr("[cp] Source and destination are the same: %(path)s")
                % {"path": str(src)}
            )
            return True

        if not src.exists():
            print(tr("[cp] Source does not exist: %(path)s") % {"path": str(src)})
            return True

        if src.is_dir():
            if target.exists():
                if not overwrite:
                    print(
                        tr("[cp] Destination already exists: %(path)s")
                        % {"path": str(target)}
                    )
                    return True
                _remove_existing_path(target)
            if mkdirs:
                target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, target)
        else:
            if target.exists():
                if not overwrite:
                    print(
                        tr("[cp] Destination already exists: %(path)s")
                        % {"path": str(target)}
                    )
                    return True
                _remove_existing_path(target)
            if mkdirs:
                target.parent.mkdir(parents=True, exist_ok=True)
            elif not target.parent.exists():
                print(
                    tr("[cp] Destination parent does not exist: %(path)s")
                    % {"path": str(target.parent)}
                )
                return True
            shutil.copy2(src, target)

        print(
            tr("[cp] Copied: %(src)s -> %(dst)s")
            % {"src": str(src), "dst": str(target)}
        )
        return True
    except Exception as e:
        print(
            tr("[cp error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True


def _handle_cmd_mv(arg: str, *, tr: Any) -> bool:
    raw = (arg or "").strip()
    if not raw:
        print(tr(":mv <src> <dst> [-f|--overwrite] [-p|--mkdirs]"))
        return True

    try:
        items, overwrite, mkdirs = _normalize_cp_mv_args(raw)
    except Exception as e:
        print(
            tr("[mv error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True

    src_raw, dst_raw = items[0], items[1]
    try:
        src = Path(src_raw).expanduser().resolve()
        target = _resolve_copy_move_target(src, dst_raw)
        if target == src:
            print(
                tr("[mv] Source and destination are the same: %(path)s")
                % {"path": str(src)}
            )
            return True

        if not src.exists():
            print(tr("[mv] Source does not exist: %(path)s") % {"path": str(src)})
            return True

        if target.exists():
            if not overwrite:
                print(
                    tr("[mv] Destination already exists: %(path)s")
                    % {"path": str(target)}
                )
                return True
            _remove_existing_path(target)

        if mkdirs:
            target.parent.mkdir(parents=True, exist_ok=True)
        elif not target.parent.exists():
            print(
                tr("[mv] Destination parent does not exist: %(path)s")
                % {"path": str(target.parent)}
            )
            return True

        os.replace(src, target)
        print(
            tr("[mv] Moved: %(src)s -> %(dst)s") % {"src": str(src), "dst": str(target)}
        )
        return True
    except Exception as e:
        print(
            tr("[mv error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True


def _handle_cmd_head(arg: str, *, tr: Any) -> bool:
    raw = (arg or "").strip()
    if not raw:
        print(_(":head <path> [n]"))
        return True

    try:
        items = shlex.split(raw, posix=False)
    except Exception as e:
        print(
            _("[head error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True

    if not items:
        print(_(":head <path> [n]"))
        return True

    lines = 20
    path_tokens: list[str] = []
    i = 0
    while i < len(items):
        tok = items[i]
        low = tok.lower()
        if low in ("-n", "--lines"):
            i += 1
            if i >= len(items):
                print(_(":head <path> [n]"))
                return True
            try:
                lines = int(items[i])
            except Exception:
                print(_("[head] Invalid line count: %(n)r") % {"n": items[i]})
                return True
        elif not tok.startswith("-") and not path_tokens:
            path_tokens.append(tok)
        elif not tok.startswith("-") and path_tokens:
            try:
                lines = int(tok)
            except Exception:
                path_tokens.append(tok)
        else:
            path_tokens.append(tok)
        i += 1

    if not path_tokens:
        print(_(":head <path> [n]"))
        return True

    path = " ".join(path_tokens)
    try:
        from .tools.read_file_tool import run_tool as read_file_tool

        content = read_file_tool({"filename": path, "head_lines": lines})
        if content.startswith("{"):
            try:
                res = json.loads(content)
            except Exception:
                res = None
            if isinstance(res, dict) and isinstance(res.get("d"), dict):
                # Standard envelope: the file text and fields live in d;
                # keep the outer msg, which carries the failure diagnostic.
                res = {**res["d"], "ok": res.get("ok"), "msg": res.get("msg")}
                content = str(res.get("content") or "")
            if isinstance(res, dict) and not res.get("ok", False):
                print(
                    str(
                        res.get("error")
                        or res.get("stderr")
                        or res.get("msg")
                        or "[head] Failed."
                    )
                )
                return True
            if isinstance(res, dict):
                content = str(res.get("content") or "")
        if content:
            print(content, end="" if content.endswith("\n") else "\n")
        else:
            print(_("[head] Empty."))
        return True
    except Exception as e:
        print(
            _("[head error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True


def _handle_cmd_tail(arg: str, *, tr: Any) -> bool:
    raw = (arg or "").strip()
    if not raw:
        print(_(":tail <path> [n]"))
        return True

    try:
        items = shlex.split(raw, posix=False)
    except Exception as e:
        print(
            _("[tail error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True

    if not items:
        print(_(":tail <path> [n]"))
        return True

    lines = 20
    path_tokens: list[str] = []
    i = 0
    while i < len(items):
        tok = items[i]
        low = tok.lower()
        if low in ("-n", "--lines"):
            i += 1
            if i >= len(items):
                print(_(":tail <path> [n]"))
                return True
            try:
                lines = int(items[i])
            except Exception:
                print(_("[tail] Invalid line count: %(n)r") % {"n": items[i]})
                return True
        elif not tok.startswith("-") and not path_tokens:
            path_tokens.append(tok)
        elif not tok.startswith("-") and path_tokens:
            try:
                lines = int(tok)
            except Exception:
                path_tokens.append(tok)
        else:
            path_tokens.append(tok)
        i += 1

    if not path_tokens:
        print(_(":tail <path> [n]"))
        return True

    path = " ".join(path_tokens)
    try:
        from .tools.read_file_tool import run_tool as read_file_tool

        content = read_file_tool({"filename": path, "tail_lines": lines})
        if content.startswith("{"):
            try:
                res = json.loads(content)
            except Exception:
                res = None
            if isinstance(res, dict) and isinstance(res.get("d"), dict):
                # Standard envelope: the file text and fields live in d;
                # keep the outer msg, which carries the failure diagnostic.
                res = {**res["d"], "ok": res.get("ok"), "msg": res.get("msg")}
                content = str(res.get("content") or "")
            if isinstance(res, dict) and not res.get("ok", False):
                print(
                    str(
                        res.get("error")
                        or res.get("stderr")
                        or res.get("msg")
                        or "[tail] Failed."
                    )
                )
                return True
            if isinstance(res, dict):
                content = str(res.get("content") or "")
        if content:
            print(content, end="" if content.endswith("\n") else "\n")
        else:
            print(_("[tail] Empty."))
        return True
    except Exception as e:
        print(
            _("[tail error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True


def _handle_cmd_rm(arg: str, *, tr: Any) -> bool:
    raw = (arg or "").strip()
    if not raw:
        print(_(":rm <path|glob> [path|glob]"))
        return True

    try:
        items = shlex.split(raw, posix=False)
    except Exception as e:
        print(_("[rm error] Failed to parse arguments: %(err)s") % {"err": e})
        return True

    if not items:
        print(_(":rm <path|glob> [path|glob]"))
        return True

    try:
        from uagent.tools.delete_file_tool import run_tool as delete_files_tool
        from uagent.tools.human_ask_tool import run_tool as human_ask
        from uagent.tools.tool_confirmation import dispatched_tool
        from uagent.tools.tool_policy import _confirmation_reply_kind

        preview_json = delete_files_tool(
            {
                "filename": items,
                "missing_ok": True,
                "dry_run": True,
                "allow_dir": True,
            }
        )
        preview = json.loads(preview_json)
        if isinstance(preview, dict) and isinstance(preview.get("d"), dict):
            # Standard envelope: preview fields live in d; keep the outer
            # msg, which carries the failure diagnostic.
            preview = {
                **preview["d"],
                "ok": preview.get("ok"),
                "msg": preview.get("msg"),
            }
        if not isinstance(preview, dict):
            print(_("[rm] Unexpected delete_files preview response."))
            return True

        if not preview.get("ok", False):
            print(_("[rm] Preview failed."))
            detail = preview.get("msg") or preview.get("stderr")
            if detail:
                print(str(detail))
            return True

        missing = [str(p) for p in (preview.get("missing") or []) if str(p).strip()]
        matches = [str(p) for p in (preview.get("matches") or []) if str(p).strip()]

        if not matches:
            print(_("[rm] No matching paths."))
            if missing:
                print(_("[rm] Missing:"))
                for p in missing:
                    print(p)
            return True

        print(_("[rm] Candidates:"))
        for p in matches:
            print(p)
        if missing:
            print(_("[rm] Missing:"))
            for p in missing:
                print(p)

        confirm_msg = _(
            "Delete {count} path(s)?\n\n{paths}\n\nEnter y to proceed, or c to cancel."
        ).format(count=len(matches), paths="\n".join(matches))
        res_json = human_ask({"message": confirm_msg})
        res = json.loads(res_json)
        if isinstance(res, dict) and isinstance(res.get("d"), dict):
            # Standard envelope: the reply lives in d.
            res = res["d"]
        user_reply = res.get("user_reply", "")
        cancelled = bool(res.get("cancelled", False))
        if cancelled or _confirmation_reply_kind(user_reply) != "yes":
            print(_("[rm] Cancelled."))
            return True

        # The trusted CLI command obtained one explicit approval above.
        # The model's confirmed=True argument alone remains insufficient.
        with dispatched_tool("delete_files", approved=True):
            delete_json = delete_files_tool(
                {
                    "filename": items,
                    "missing_ok": True,
                    "dry_run": False,
                    "allow_dir": True,
                    "confirmed": True,
                }
            )
        delete = json.loads(delete_json)
        if isinstance(delete, dict) and isinstance(delete.get("d"), dict):
            # Standard envelope: deletion fields live in d; keep the outer
            # msg, which carries the failure diagnostic.
            delete = {
                **delete["d"],
                "ok": delete.get("ok"),
                "msg": delete.get("msg"),
            }
        if not isinstance(delete, dict):
            print(_("[rm] Unexpected delete_files response."))
            return True

        if delete.get("ok", False) and delete.get("deleted"):
            print(
                _("[rm] Deleted %(count)d path(s).")
                % {"count": int(delete.get("count") or 0)}
            )
        else:
            print(_("[rm] Failed."))
            # msg is the failure diagnostic; on an ok envelope it is just
            # the success summary, so only use it when ok is false.
            detail = (None if delete.get("ok", False) else delete.get("msg")) or (
                delete.get("stderr")
            )
            if detail:
                print(str(detail))
        return True
    except Exception as e:
        print(
            _("[rm error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True
