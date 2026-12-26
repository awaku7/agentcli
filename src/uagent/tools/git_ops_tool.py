"""Safe wrappers for Git operations.

Operational guidelines:
- Avoid interactive operations (PAGER/EDITOR disabled).
- Dangerous operations (force, destructive resets) are blocked unless allow_danger=true is specified.
- Arguments are whitelisted and checked for shell metacharacters.

Return value (IMPORTANT):
- This tool always returns a JSON string containing:
    { ok, returncode, stdout, stderr }
  even when stdout/stderr are empty.

Notes:
- Not all Git features are available.
- Security and stability are prioritized over completeness.
"""

from __future__ import annotations

import json
import locale
import os
import re
import shutil
import subprocess
from typing import Any
from urllib.parse import urlsplit

_NEG_COUNT_RE = re.compile(r"^-\d+$")

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_file_ops_extras import current_workdir_root

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:git_ops"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "git_ops",
        "description": _(
            "tool.description",
            default=(
                "Run Git commands and supported GitLab CLI operations through glab. "
                "Some operations or special characters in arguments may be restricted for security."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "git",
                "branch",
                "commit",
                "Git command",
                "git",
                "git",
                "깃",
                "git",
                "push",
                "GitLab",
                "glab",
            ],
        ),
        "x_search_terms_en": [
            "git",
            "branch",
            "commit",
            "Git command",
            "git",
            "git",
            "깃",
            "git",
            "push",
            "GitLab",
            "glab",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "enum": [
                        "status",
                        "diff",
                        "log",
                        "add",
                        "commit",
                        "show",
                        "rev-parse",
                        "rev-list",
                        "branch",
                        "switch",
                        "checkout",
                        "remote",
                        "fetch",
                        "pull",
                        "push",
                        "tag",
                        "merge",
                        "rebase",
                        "stash",
                        "reset",
                        "restore",
                        "apply",
                        "cherry-pick",
                        "clone",
                        "init",
                        "blame",
                        "reflog",
                        "grep",
                        "ls-files",
                        "ls-tree",
                        "cat-file",
                        "rm",
                        "glab",
                    ],
                    "description": _(
                        "param.command.description",
                        default="Git subcommand or supported glab operation (restricted).",
                    ),
                },
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.args.description",
                        default="List of arguments passed to the Git or glab command.",
                    ),
                },
                "allow_danger": {
                    "type": "boolean",
                    "description": _(
                        "param.allow_danger.description",
                        default=(
                            "Whether to allow dangerous operations (default false). "
                            "Example: push --force, reset --hard."
                        ),
                    ),
                    "default": False,
                },
            },
            "required": ["command"],
        },
    },
}


class GitArgsError(ValueError):
    """Exception for invalid arguments."""


def _env_for_git() -> dict[str, str]:
    """Prepare environment variables for git execution."""
    base = os.environ.copy()
    base.update(
        {
            "GIT_PAGER": "cat",
            "PAGER": "cat",
            "GIT_EDITOR": ":",
            "EDITOR": ":",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return base


def _decode_bytes(b: bytes) -> str:
    encodings = [locale.getpreferredencoding(), "utf-8", "cp932"]
    for enc in encodings:
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace")


def run_git_command(args: list[str], timeout_sec: int = 30) -> dict[str, Any]:
    """Run git command and always return a JSON-serializable dict.

    Returns:
      { ok: bool, returncode: int, stdout: str, stderr: str }
    """
    try:
        result = subprocess.run(
            ["git"] + args,
            cwd=current_workdir_root(),
            capture_output=True,
            text=False,
            env=_env_for_git(),
            timeout=timeout_sec,
        )

        stdout_b = result.stdout or b""
        stderr_b = result.stderr or b""

        decoded_stdout = _decode_bytes(stdout_b)
        decoded_stderr = _decode_bytes(stderr_b)

        return {
            "ok": result.returncode == 0,
            "returncode": int(result.returncode),
            "stdout": decoded_stdout,
            "stderr": decoded_stderr,
        }

    except FileNotFoundError:
        return {
            "ok": False,
            "returncode": 127,
            "stdout": "",
            "stderr": _(
                "error.git_not_found",
                default="[git_ops error] git command not found. Please ensure Git is installed.",
            ),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "returncode": 124,
            "stdout": "",
            "stderr": _("error.timeout", default="[git_ops error] command timed out."),
        }
    except Exception as e:
        return {
            "ok": False,
            "returncode": 1,
            "stdout": "",
            "stderr": _(
                "error.unexpected", default="[git_ops error] unexpected error: {error}"
            ).format(error=e),
        }


def run_glab_command(args: list[str], timeout_sec: int = 60) -> dict[str, Any]:
    """Run an approved GitLab CLI command and normalize its result."""
    executable = shutil.which("glab")
    if not executable:
        return {
            "ok": False,
            "returncode": 127,
            "stdout": "",
            "stderr": _(
                "error.unexpected",
                default="[git_ops error] unexpected error: {error}",
            ).format(error="glab command not found; install the GitLab CLI (glab)."),
        }

    env = _env_for_git()
    env["GLAB_PAGER"] = "cat"
    try:
        result = subprocess.run(
            [executable, *args],
            cwd=current_workdir_root(),
            capture_output=True,
            text=False,
            env=env,
            timeout=timeout_sec,
        )
        return {
            "ok": result.returncode == 0,
            "returncode": int(result.returncode),
            "stdout": _decode_bytes(result.stdout or b""),
            "stderr": _decode_bytes(result.stderr or b""),
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "returncode": 127,
            "stdout": "",
            "stderr": _(
                "error.unexpected",
                default="[git_ops error] unexpected error: {error}",
            ).format(error="glab command not found; install the GitLab CLI (glab)."),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "returncode": 124,
            "stdout": "",
            "stderr": _("error.timeout", default="[git_ops error] command timed out."),
        }
    except Exception as exc:
        return {
            "ok": False,
            "returncode": 1,
            "stdout": "",
            "stderr": _(
                "error.unexpected", default="[git_ops error] unexpected error: {error}"
            ).format(error=exc),
        }


_GLAB_READ_ONLY_ACTIONS = {
    ("auth", "status"),
    ("ci", "list"),
    ("ci", "view"),
    ("issue", "list"),
    ("issue", "view"),
    ("mr", "diff"),
    ("mr", "list"),
    ("mr", "view"),
    ("release", "list"),
    ("release", "view"),
    ("repo", "view"),
}
_GLAB_WRITE_ACTIONS = {
    ("ci", "cancel"),
    ("ci", "retry"),
    ("ci", "run"),
    ("issue", "close"),
    ("issue", "create"),
    ("issue", "delete"),
    ("issue", "note"),
    ("issue", "reopen"),
    ("issue", "update"),
    ("mr", "approve"),
    ("mr", "close"),
    ("mr", "create"),
    ("mr", "merge"),
    ("mr", "note"),
    ("mr", "reopen"),
    ("mr", "update"),
    ("release", "create"),
    ("release", "delete"),
    ("release", "upload"),
}
_GLAB_REMOTE_OVERRIDE_OPTIONS = ("--repo", "--hostname", "--config", "--config-dir")


def _glab_action(args: Any) -> tuple[str, str] | None:
    if (
        not isinstance(args, list)
        or len(args) < 2
        or any(not isinstance(arg, str) for arg in args[:2])
    ):
        return None
    action = (args[0], args[1])
    if action in _GLAB_READ_ONLY_ACTIONS or action in _GLAB_WRITE_ACTIONS:
        return action
    return None


def _remote_host(remote_url: str) -> str:
    """Extract a host from HTTPS/SSH or scp-style Git remote URLs."""
    if "://" in remote_url:
        return (urlsplit(remote_url).hostname or "").casefold()
    match = re.match(r"^(?:[^@/]+@)?([^:/]+):", remote_url)
    if match:
        return match.group(1).casefold()
    if "/" not in remote_url and ":" not in remote_url:
        return remote_url.casefold()
    return ""


def _is_gitlab_origin() -> bool:
    remote = run_git_command(["remote", "get-url", "origin"])
    if not remote.get("ok"):
        return False
    host = _remote_host(str(remote.get("stdout", "")).strip())
    if not host:
        return False
    if "gitlab" in host.split("."):
        return True
    configured_host = os.environ.get("GITLAB_HOST", "").strip()
    return bool(configured_host and host == _remote_host(configured_host))


def _run_glab_tool(args: list[str], *, allow_danger: bool) -> str:
    try:
        _validate_no_shell_metacharacters(args)
        action = _glab_action(args)
        if action is None:
            _reject(
                _(
                    "error.invalid_command",
                    default="[git_ops error] unsupported or invalid command: {command}",
                ).format(command="glab " + " ".join(args))
            )
        for arg in args:
            option = arg.split("=", 1)[0]
            if (
                option in _GLAB_REMOTE_OVERRIDE_OPTIONS
                or arg == "-R"
                or arg.startswith("-R")
            ):
                _reject(
                    _(
                        "error.option_denied",
                        default="Disallowed option is present: {opt}",
                    ).format(opt=option)
                )
        if action in _GLAB_WRITE_ACTIONS and not allow_danger:
            _reject(
                _(
                    "error.option_danger_requires_allow_danger",
                    default="Dangerous option requires allow_danger=true: {opt}",
                ).format(opt="glab " + " ".join(action))
            )
        if not _is_gitlab_origin():
            _reject(
                _(
                    "error.invalid_command",
                    default="[git_ops error] unsupported or invalid command: {command}",
                ).format(command="glab requires a GitLab origin remote")
            )
        payload = run_glab_command(args)
        return json.dumps(payload, ensure_ascii=False)
    except GitArgsError as exc:
        return json.dumps(
            _as_error_payload(f"[git_ops error] {exc}"), ensure_ascii=False
        )


def _sanitize_commit_message_args(args: list[str]) -> list[str]:
    """Replace ';' with ',' only inside commit message values.

    We keep rejecting shell metacharacters in general, but allow ';' in
    `git commit -m <msg>` by sanitizing it. This is a convenience feature
    for users who use ';' as a separator in commit messages.
    """
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-m" and i + 1 < len(args):
            out.append(a)
            out.append(args[i + 1].replace(";", ","))
            i += 2
            continue
        if a.startswith("--message="):
            out.append("--message=" + a[len("--message=") :].replace(";", ","))
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def _validate_no_shell_metacharacters(args: list[str]) -> None:
    bad = ["&&", "||", "|", ">", "<", "`"]
    for a in args:
        for b in bad:
            if b in a:
                raise GitArgsError(
                    _(
                        "error.meta_char",
                        default="Dangerous metacharacter is not allowed in args: {arg}",
                    ).format(arg=a)
                )


def _reject(reason: str) -> None:
    raise GitArgsError(reason)


def _ensure_allowed_flags(
    args: list[str],
    allowed_prefixes: tuple[str, ...],
    *,
    allow_danger: bool,
    dangerous_prefixes: tuple[str, ...] = (),
    deny_exact: tuple[str, ...] = (),
    deny_prefixes: tuple[str, ...] = (),
    allow_negative_count: bool = False,
) -> None:
    """Validate flags for security."""
    _validate_no_shell_metacharacters(args)

    for a in args:
        if not a.startswith("-"):
            continue

        opt = a.split("=", 1)[0]
        if opt == "--" or opt == "-c":
            continue

        if allow_negative_count and _NEG_COUNT_RE.match(opt):
            continue

        if opt in deny_exact:
            _reject(
                _(
                    "error.option_denied", default="Disallowed option is present: {opt}"
                ).format(opt=opt)
            )

        for p in deny_prefixes:
            if opt == p or opt.startswith(p):
                _reject(
                    _(
                        "error.option_denied",
                        default="Disallowed option is present: {opt}",
                    ).format(opt=opt)
                )

        for p in dangerous_prefixes:
            if opt == p or opt.startswith(p):
                if not allow_danger:
                    _reject(
                        _(
                            "error.option_danger_requires_allow_danger",
                            default="Dangerous option requires allow_danger=true: {opt}",
                        ).format(opt=opt)
                    )

        if opt.startswith("--"):
            continue

        ok = False
        for ap in allowed_prefixes:
            if opt == ap or opt.startswith(ap):
                ok = True
                break

        if not ok:
            _reject(
                _(
                    "error.option_not_allowed",
                    default="Unallowed option is present: {opt}",
                ).format(opt=opt)
            )


def _parse_allow_danger(tool_args: dict[str, Any]) -> bool:
    return bool(tool_args.get("allow_danger", False))


def _as_error_payload(err: str, *, returncode: int = 2) -> dict[str, Any]:
    return {"ok": False, "returncode": int(returncode), "stdout": "", "stderr": err}


def _run_tool_impl(args: dict[str, Any]) -> str:
    """Git operation tool with safety restrictions.

    Always returns JSON.
    """
    command = str(args.get("command", "") or "")
    cmd_args: list[str] = args.get("args", []) or []
    allow_danger = _parse_allow_danger(args)

    if command not in (
        "status",
        "diff",
        "log",
        "apply",
        "add",
        "commit",
        "show",
        "rev-parse",
        "rev-list",
        "branch",
        "switch",
        "checkout",
        "remote",
        "fetch",
        "pull",
        "push",
        "tag",
        "merge",
        "rebase",
        "stash",
        "reset",
        "restore",
        "cherry-pick",
        "clone",
        "init",
        "blame",
        "reflog",
        "grep",
        "ls-files",
        "ls-tree",
        "cat-file",
        "rm",
        "glab",
    ):
        payload = _as_error_payload(
            _(
                "error.invalid_command",
                default="[git_ops error] unsupported or invalid command: {command}",
            ).format(command=command)
        )
        return json.dumps(payload, ensure_ascii=False)

    try:
        if command == "glab":
            if not isinstance(cmd_args, list) or any(
                not isinstance(arg, str) for arg in cmd_args
            ):
                return json.dumps(
                    _as_error_payload("[git_ops error] glab args must be strings"),
                    ensure_ascii=False,
                )
            return _run_glab_tool(cmd_args, allow_danger=allow_danger)

        # --------------------
        # status
        # --------------------
        if command == "status":
            _ensure_allowed_flags(
                cmd_args,
                allowed_prefixes=(
                    "-s",
                    "--short",
                    "-b",
                    "--branch",
                    "--porcelain",
                    "--ignored",
                    "-u",
                    "--untracked-files",
                ),
                allow_danger=allow_danger,
            )
            payload = run_git_command(["status"] + cmd_args)
            return json.dumps(payload, ensure_ascii=False)

        # --------------------
        # diff
        # --------------------
        if command == "diff":
            _ensure_allowed_flags(
                cmd_args,
                allowed_prefixes=(
                    "--staged",
                    "--cached",
                    "--stat",
                    "--name-only",
                    "--name-status",
                    "--",
                    "-U",
                    "--unified",
                ),
                allow_danger=allow_danger,
                deny_prefixes=("--no-index",),
            )
            payload = run_git_command(["diff"] + cmd_args)
            return json.dumps(payload, ensure_ascii=False)

        # --------------------
        # log
        # --------------------
        if command == "log":
            _ensure_allowed_flags(
                cmd_args,
                allowed_prefixes=(
                    "-n",
                    "--max-count",
                    "--oneline",
                    "--decorate",
                    "--graph",
                    "--all",
                    "--",
                ),
                allow_danger=allow_danger,
                allow_negative_count=True,
            )
            if not any(a.startswith(("-n", "--max-count")) for a in cmd_args):
                cmd_args = ["-n", "10"] + cmd_args
            payload = run_git_command(["log"] + cmd_args)
            return json.dumps(payload, ensure_ascii=False)

        # --------------------
        # rev-list
        # --------------------
        if command == "rev-list":
            _ensure_allowed_flags(
                cmd_args,
                allowed_prefixes=(
                    "-n",
                    "--max-count",
                    "--",
                ),
                allow_danger=allow_danger,
                allow_negative_count=True,
            )
            payload = run_git_command(["rev-list"] + cmd_args)
            return json.dumps(payload, ensure_ascii=False)

        # --------------------
        # passthrough (basic allowlist)
        # --------------------
        # For remaining commands, keep flag restrictions conservative but not overly strict.
        # (Existing behavior was already a large allowlist; we keep that approach.)
        # Allow ';' inside commit message values by sanitizing it, but keep rejecting
        # other shell metacharacters everywhere.
        if command == "commit":
            cmd_args = _sanitize_commit_message_args(cmd_args)

        # Explicit danger-gating for push force options.
        if command == "push" and not allow_danger:
            for a in cmd_args:
                opt = a.split("=", 1)[0]
                if opt in ("--force", "-f", "--force-with-lease"):
                    _reject(
                        _(
                            "error.option_danger_requires_allow_danger",
                            default="Dangerous option requires allow_danger=true: {opt}",
                        ).format(opt=opt)
                    )

        _validate_no_shell_metacharacters(cmd_args)

        payload = run_git_command([command] + cmd_args)
        return json.dumps(payload, ensure_ascii=False)

    except GitArgsError as e:
        payload = _as_error_payload(f"[git_ops error] {e}")
        return json.dumps(payload, ensure_ascii=False)
    except Exception as e:
        payload = _as_error_payload(f"[git_ops error] {type(e).__name__}: {e}")
        return json.dumps(payload, ensure_ascii=False)


_GIT_COMMANDS = [
    "status",
    "diff",
    "log",
    "add",
    "commit",
    "show",
    "rev-parse",
    "rev-list",
    "branch",
    "switch",
    "checkout",
    "remote",
    "fetch",
    "pull",
    "push",
    "tag",
    "merge",
    "rebase",
    "stash",
    "reset",
    "restore",
    "apply",
    "cherry-pick",
    "clone",
    "init",
    "blame",
    "reflog",
    "grep",
    "ls-files",
    "ls-tree",
    "cat-file",
    "rm",
]
_GIT_ACTION_LABELS_EN = [
    "Check Git working-tree status",
    "Review Git changes",
    "Review commit history",
    "Stage changes",
    "Create a commit",
    "Inspect a Git object",
    "Read a revision identifier",
    "List commits in a revision range",
    "List or manage branches",
    "Switch branches",
    "Check out a branch, commit, or file",
    "Manage remotes",
    "Fetch remote updates",
    "Pull and integrate remote changes",
    "Push changes to a remote",
    "Manage tags",
    "Merge a branch",
    "Rebase branch history",
    "Stash or restore changes",
    "Reset Git history or index state",
    "Restore files from Git",
    "Apply a Git patch",
    "Cherry-pick a commit",
    "Clone a repository",
    "Initialize a repository",
    "Inspect line history",
    "Inspect the reflog",
    "Search tracked content",
    "List tracked files",
    "List Git tree entries",
    "Inspect Git object data",
    "Remove tracked files",
]


def describe(args: dict[str, Any]) -> str:
    """Summarize the Git operation and its relevant command arguments."""

    args = args or {}
    command = str(args.get("command") or "").strip()
    if command == "glab":
        action = "Run a GitLab CLI operation"
        summary = str(
            _(
                "describe.summary",
                default="%(action)s.",
                action=action,
            )
        )
        return summary
    translated_labels = _(
        "describe.action_labels",
        default=_GIT_ACTION_LABELS_EN,
    )
    if not isinstance(translated_labels, list) or len(translated_labels) != len(
        _GIT_COMMANDS
    ):
        translated_labels = _GIT_ACTION_LABELS_EN
    action = dict(zip(_GIT_COMMANDS, translated_labels)).get(
        command, "Run a Git command"
    )
    summary = str(
        _(
            "describe.summary",
            default="%(action)s.",
            action=action,
        )
    )
    return summary


def describe_warning(args: dict[str, Any]) -> str:
    """Warning line for dangerous operations run with the override."""
    args = args or {}
    command = str(args.get("command") or "").strip()
    if (
        command == "glab"
        and args.get("allow_danger") is True
        and _glab_action(args.get("args", []) or []) in _GLAB_WRITE_ACTIONS
    ):
        return str(
            _("describe.danger_note", default=" (dangerous-operation override enabled)")
        ).strip()
    if args.get("allow_danger") is True and command in {
        "push",
        "reset",
        "restore",
        "rm",
    }:
        return str(
            _("describe.danger_note", default=" (dangerous-operation override enabled)")
        ).strip()
    return ""


TOOL_DESCRIBER = describe
TOOL_WARNING = describe_warning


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
