# tools/skills_apm_tool.py
"""skills_apm_tool for browsing and using APM-installed skills.

APM (Agent Package Manager) by Microsoft materializes packages under
<project-root>/apm_modules/ and each package carries its skills at
<package-dir>/.apm/skills/<skill-name>/SKILL.md. The package directory
depends on the dependency kind (see APM's build_materialization_path):
  apm_modules/<alias>/                     aliased dependency
  apm_modules/<owner>/<repo>/              git dependency
  apm_modules/<org>/<project>/<repo>/      Azure DevOps git dependency
  apm_modules/_local/<name>/               local dependency
  apm_modules/_local/<hash>/<name>/        transitive local dependency

This tool discovers and activates those skills.
"""

from __future__ import annotations

import os
from typing import Any

from .i18n_helper import make_tool_translator
from .agent_skills_shared import load_skill_doc, load_skill_frontmatter_only

_ = make_tool_translator(__file__)

STATUS_LABEL = "tool:skills_apm"

# APM project root directory (persistent across calls)
_apm_dir: str | None = None


def _get_apm_dir() -> str:
    """Return the current APM project root directory."""
    global _apm_dir
    if _apm_dir:
        return _apm_dir
    return os.getcwd()


# Deepest package placement APM uses below apm_modules/:
# _local/<hash>/<name> and <org>/<project>/<repo>.
_APM_PACKAGE_MAX_DEPTH = 3


def _iter_apm_packages(apm_modules: str) -> list[tuple[str, str]]:
    """List (package_name, package_dir) pairs installed under apm_modules/.

    A directory counts as a package when it has a .apm/skills/ subtree;
    the package name is its path relative to apm_modules/ (for example
    "owner/repo" for a git dependency, the form APM itself uses).
    The walk stops at a package directory: skills bundled inside a
    package are content, not separate packages.
    """
    packages: list[tuple[str, str]] = []

    def walk(dir_path: str, rel_parts: list[str]) -> None:
        if os.path.isdir(os.path.join(dir_path, ".apm", "skills")):
            packages.append(("/".join(rel_parts), dir_path))
            return
        if len(rel_parts) >= _APM_PACKAGE_MAX_DEPTH:
            return
        try:
            entries = sorted(os.listdir(dir_path))
        except PermissionError:
            return
        for entry in entries:
            entry_dir = os.path.join(dir_path, entry)
            if os.path.isdir(entry_dir):
                walk(entry_dir, rel_parts + [entry])

    try:
        top_entries = sorted(os.listdir(apm_modules))
    except PermissionError:
        return packages
    for entry in top_entries:
        entry_dir = os.path.join(apm_modules, entry)
        if os.path.isdir(entry_dir):
            walk(entry_dir, [entry])
    packages.sort(key=lambda item: item[0])
    return packages


def _scan_apm_skills(apm_root: str) -> list[dict[str, Any]]:
    """Scan apm_modules/ for SKILL.md files and return info dicts."""
    results: list[dict[str, Any]] = []
    apm_modules = os.path.join(apm_root, "apm_modules")
    if not os.path.isdir(apm_modules):
        return results

    for pkg_name, pkg_dir in _iter_apm_packages(apm_modules):
        skills_dir = os.path.join(pkg_dir, ".apm", "skills")
        try:
            skill_names = sorted(os.listdir(skills_dir))
        except PermissionError:
            continue
        for skill_name in skill_names:
            skill_path = os.path.join(skills_dir, skill_name)
            skill_md = os.path.join(skill_path, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            fm = {}
            try:
                fm = load_skill_frontmatter_only(skill_path)
            except Exception:
                pass
            results.append(
                {
                    "name": fm.get("name") or skill_name,
                    "package": pkg_name,
                    "path": skill_path,
                    "skill_md": skill_md,
                    "description": fm.get("description") or "",
                    "metadata": fm.get("metadata"),
                    "allowed_tools": fm.get("allowed-tools"),
                }
            )

    return results


def handle_cmd_apm(arg: str, **kwargs: Any) -> Any:
    """CLI command handler for :skills apm <subcommand> [args]."""
    from ..util_tools import CommandResult

    parts = arg.strip().split(maxsplit=1)
    subcmd = parts[0].lower() if parts else ""
    subarg = parts[1].strip() if len(parts) > 1 else ""

    if not subcmd or subcmd in ("help", "--help"):
        print(
            _(
                "help_text",
                default=(
                    "  :skills apm list                    List skills from APM apm_modules/\n"
                    "  :skills apm use <name|#>            Load and activate an APM skill\n"
                    "  :skills apm dir [path]              Show or set APM project root"
                ),
            )
        )
        return CommandResult()

    if subcmd == "list":
        return _handle_apm_list(subarg, **kwargs)
    elif subcmd == "use":
        return _handle_apm_use(subarg, **kwargs)
    elif subcmd in ("dir", "path"):
        return _handle_apm_dir(subarg, **kwargs)
    else:
        print(
            _(
                "err.unknown_subcommand",
                default="[apm] Unknown subcommand: {cmd}",
            ).format(cmd=subcmd)
        )
        return CommandResult()


def _handle_apm_list(arg: str, **kwargs: Any) -> Any:
    from ..util_tools import CommandResult

    apm_root = _get_apm_dir()
    skills = _scan_apm_skills(apm_root)

    if not skills:
        print(
            _(
                "msg.no_skills",
                default="[apm] No skills found in {path}/apm_modules/",
            ).format(path=apm_root)
        )
        return CommandResult()

    print(
        _(
            "msg.found_skills",
            default="[apm] Found {n} skill(s) in {path}/apm_modules/:",
        ).format(n=len(skills), path=apm_root)
    )
    print("")

    for i, s in enumerate(skills, start=1):
        name = s.get("name") or "(unknown)"
        pkg = s.get("package") or "?"
        desc = s.get("description") or ""
        print(f"  [{i}] {name}  (package: {pkg})")
        if desc:
            desc_display = desc[:100] + "..." if len(desc) > 100 else desc
            print(f"       {desc_display}")
        print()

    print(
        _(
            "msg.use_hint",
            default="[apm] Use ':skills apm use <number>' to activate a skill.",
        )
    )
    return CommandResult()


def _hooks_are_executable(hooks: Any) -> bool:
    """True when a frontmatter ``hooks`` definition can execute something.

    Shares the classification with the ``skills_load`` tool policy: only
    ``command`` / ``http`` / ``mcp_tool`` hooks execute; prompt/agent
    hooks do not count.
    """
    try:
        from .tool_policy import _skill_hooks_are_executable

        return _skill_hooks_are_executable(hooks)
    except Exception:
        return False


def _run_hook_confirmation_ask(message: str) -> Any:
    """Run the hook confirmation ask through the active frontend.

    The Web frontend replaces ``uagent.tools.run_tool`` with a wrapper
    that routes ``human_ask`` to the requesting room's Web confirmation
    channel (``web_human_ask``). Calling ``human_ask_tool.run_tool``
    directly would wait on the CLI/GUI ask queue, which no browser can
    answer, so route through the dispatcher whenever a Web turn is
    bound or the Web wrapper is installed — the same split
    ``tool_policy.default_confirmation_callback`` makes. Everywhere
    else the direct tool call is the frontend's channel.
    """
    web_route = False
    try:
        from ..runtime.identity_context import get_current_turn_context

        turn = get_current_turn_context()
        web_route = turn is not None and turn.entry_point == "web"
    except Exception:
        web_route = False
    if not web_route:
        try:
            from . import run_tool as _dispatcher

            web_route = bool(getattr(_dispatcher, "_uag_web_wrapped", False))
        except Exception:
            web_route = False
    if web_route:
        from . import run_tool as frontend_run_tool

        return frontend_run_tool("human_ask", {"message": message})
    from .human_ask_tool import run_tool as human_ask

    return human_ask({"message": message})


def _confirm_executable_hooks(name: str, skill_dir: str, hooks: Any) -> bool:
    """Ask the host to confirm activating a skill's executable hooks.

    This command path does not go through the tool dispatcher, so the
    ``skills_load`` policy confirmation never runs for it; ask here
    instead, before any hook is registered. Fail closed: an error, a
    skipped ask (non-interactive / auto-pilot), or any reply other than
    y/yes means the hooks are not confirmed.
    """
    import json

    events = sorted(str(e) for e in hooks.keys()) if isinstance(hooks, dict) else []
    try:
        confirm_msg = _(
            "msg.confirm_executable_hooks",
            default=(
                "This APM skill declares executable hooks that will run "
                "on later events (command / http / mcp_tool).\n\n"
                "Name: {name}\n"
                "Path: {path}\n"
                "Hook events: {events}\n\n"
                "Activate this skill and its hooks? Enter y to run, or c to cancel."
            ),
        ).format(
            name=name,
            path=os.path.abspath(skill_dir),
            events=", ".join(events),
        )
        conf_json = _run_hook_confirmation_ask(confirm_msg)
        conf = conf_json if isinstance(conf_json, dict) else json.loads(conf_json)
    except Exception:
        return False
    if isinstance(conf, dict) and isinstance(conf.get("d"), dict):
        # Standard envelope: the reply lives in d.
        conf = conf["d"]
    if not isinstance(conf, dict):
        return False
    if (
        conf.get("cancelled")
        or conf.get("non_interactive_skipped")
        or conf.get("auto_pilot_skipped")
    ):
        return False
    reply = (conf.get("user_reply") or "").strip().lower()
    return reply in ("y", "yes")


def _handle_apm_use(arg: str, **kwargs: Any) -> Any:
    from ..util_tools import CommandResult

    if not arg.strip():
        print(_("err.name_required", default="[apm] Specify a skill name or number."))
        return CommandResult()

    apm_root = _get_apm_dir()
    skills = _scan_apm_skills(apm_root)

    if not skills:
        print(
            _(
                "msg.no_skills",
                default="[apm] No skills found in {path}/apm_modules/",
            ).format(path=apm_root)
        )
        return CommandResult()

    selected = None
    if arg.isdigit():
        n = int(arg)
        if 1 <= n <= len(skills):
            selected = skills[n - 1]
        else:
            print(
                _(
                    "err.out_of_range",
                    default="[apm] Number out of range (1-{max}).",
                ).format(max=len(skills))
            )
            return CommandResult()
    else:
        arg_lower = arg.strip().lower()
        matches = [s for s in skills if s.get("name", "").lower() == arg_lower]
        if not matches:
            matches = [
                s for s in skills if s.get("name", "").lower().startswith(arg_lower)
            ]
        if not matches:
            for s in skills:
                full = f"{s.get('package', '')}/{s.get('name', '')}".lower()
                if arg_lower in full:
                    matches.append(s)
        if len(matches) == 1:
            selected = matches[0]
        elif len(matches) > 1:
            print(
                _(
                    "msg.multiple_matches",
                    default="[apm] Multiple matches. Please use a number:\n",
                )
            )
            for i, m in enumerate(matches, start=1):
                print(f"  [{i}] {m.get('name')} (package: {m.get('package')})")
            return CommandResult()
        else:
            print(
                _(
                    "err.not_found",
                    default="[apm] No skill matching '{name}' found.",
                ).format(name=arg)
            )
            return CommandResult()

    skill_dir = selected["path"]
    try:
        doc = load_skill_doc(skill_dir)
    except Exception as e:
        print(
            _(
                "err.load_failed",
                default="[apm] Failed to load skill: {err}",
            ).format(err=repr(e))
        )
        return CommandResult()

    name = selected["name"]
    prefix = "[SKILL] "
    header_parts = [f"{prefix}name={name}"]
    header_parts.append(f"path={skill_dir}")
    header_parts.append(f"skill_md={selected['skill_md']}")

    allowed_tools = selected.get("allowed_tools")
    if allowed_tools is not None:
        from .agent_skills_shared import format_allowed_tools

        header_parts.append(f"allowed-tools={format_allowed_tools(allowed_tools)}")

    # Bind the message to the exact hooks definition confirmed below,
    # so re-derivation from this message in another process registers
    # hooks only if the file still carries this definition.
    from ..util_message import _skill_hooks_digest

    header_parts.append(
        f"hooks_sha256={_skill_hooks_digest(doc.frontmatter.get('hooks'))}"
    )

    # Stamp the activation with its sequence number (the header's
    # last field), and pass the same stamp to the companion hooks
    # registration below: writing this message is the activation
    # event the sequence orders, so reconciliation can tell this
    # activation apart from an older one -- and from a newer direct
    # registration (an in-turn skills_load).
    from .skill_history import next_skill_activation_seq

    activation_seq = next_skill_activation_seq()
    header_parts.append(f"seq={activation_seq}")

    header = " ".join(header_parts)
    body = (doc.body_markdown or "").strip()
    exec_instructions = (
        "\n\n"
        "[Skill execution]\n"
        "This skill is intended to be run. Read the skill body carefully "
        "and follow the instructions.\n"
        "If the skill contains tasks, continue until they are complete.\n"
        "Use tools as needed.\n"
        "When finished, always call `finish_skill` if available.\n"
    )
    if body:
        content = header + "\n\n" + body + exec_instructions + "\n"
    else:
        content = header + exec_instructions + "\n"

    skill_msg = {"role": "system", "content": content}

    messages_ref = kwargs.get("messages_ref")
    core = kwargs.get("core")
    if messages_ref is not None:
        # Activating executable frontmatter hooks needs host
        # confirmation on this path too: it bypasses the tool
        # dispatcher, so the skills_load policy check never runs.
        # Without a confirmation the skill is not applied at all.
        hooks = doc.frontmatter.get("hooks")
        if _hooks_are_executable(hooks) and not _confirm_executable_hooks(
            name, skill_dir, hooks
        ):
            print(
                _(
                    "msg.hooks_cancelled",
                    default="[apm] Cancelled: executable hooks of skill {name} were not confirmed.",
                ).format(name=name)
            )
            return CommandResult()

        # Re-applying a skill replaces its previous activation
        # message (as the local :skills apply path does), so the
        # history carries exactly one activation per skill and a
        # later re-derivation cannot pick up the stale hooks digest
        # of the earlier activation.
        try:
            from .skill_history import _clear_skill_messages

            _clear_skill_messages(messages_ref, skill=skill_dir)
        except Exception:
            pass

        from ..util_message import build_skill_user_message, skill_injection_mode

        user_form = skill_injection_mode() != "system"
        if user_form:
            # Default (UAGENT_SKILL_INJECTION unset or "user"): like
            # :skills, the skill is this turn's user message at the end of
            # the history, built by the shared builder (#665). Its record
            # carries the activation seq that the hooks registration below
            # takes as well. The message built above is used only for the
            # opt-in system form.
            skill_msg = build_skill_user_message(
                skill={
                    "name": name,
                    "path": skill_dir,
                    "skill_md": selected.get("skill_md") or "",
                    "allowed_tools": allowed_tools,
                },
                doc={
                    "frontmatter": doc.frontmatter,
                    "body_markdown": doc.body_markdown or "",
                },
                include_finish_skill=True,
            )
            activation_seq = int(skill_msg["_uagent_skill"].get("seq") or 0)
            messages_ref.append(skill_msg)
        else:
            idx = 0
            while idx < len(messages_ref) and messages_ref[idx].get("role") == "system":
                idx += 1
            messages_ref.insert(idx, skill_msg)

        try:
            cb = __import__(
                "uagent.tools.context", fromlist=["get_callbacks"]
            ).get_callbacks()
            rewrite = getattr(cb, "rewrite_current_log_from_messages", None)
            if rewrite is not None:
                rewrite(messages_ref)
            elif core is not None:
                core.rewrite_current_log_from_messages(messages_ref)
        except Exception:
            pass

        # Register any frontmatter hooks the skill declares (hooks only:
        # this path historically does not pin tools).
        try:
            from .skill_history import update_skill_hooks

            update_skill_hooks(
                name=name,
                path=skill_dir,
                hooks=doc.frontmatter.get("hooks"),
                activation_seq=activation_seq,
            )
        except Exception:
            pass
        if user_form:
            try:
                from .skill_history import set_skill_message_content

                set_skill_message_content(skill_dir, skill_msg["content"])
            except Exception:
                pass

        print(
            _(
                "msg.applied",
                default="[apm] Applied APM skill: {name}",
            ).format(name=name)
        )
        return CommandResult(run_llm=True)
    else:
        print("[apm] Skill content (messages_ref not available):")
        print(content)
        return CommandResult()


def _handle_apm_dir(arg: str, **kwargs: Any) -> Any:
    from ..util_tools import CommandResult

    global _apm_dir

    if arg.strip():
        new_dir = os.path.abspath(arg.strip())
        if not os.path.isdir(new_dir):
            print(
                _(
                    "err.dir_not_found",
                    default="[apm] Directory not found: {path}",
                ).format(path=new_dir)
            )
            return CommandResult()
        _apm_dir = new_dir
        print(
            _(
                "msg.dir_set",
                default="[apm] APM project root set to: {path}",
            ).format(path=new_dir)
        )
    else:
        current = _get_apm_dir()
        print(
            _(
                "msg.dir_current",
                default="[apm] APM project root: {path}",
            ).format(path=current)
        )

    return CommandResult()


CMD_SPEC = {
    "command": "skills",
    "subcommand": "apm",
    "handler": handle_cmd_apm,
    "help_text": _(
        "help_text",
        default=(
            "  :skills apm list                    List skills from APM apm_modules/\n"
            "  :skills apm use <name|#>            Load and activate an APM skill\n"
            "  :skills apm dir [path]              Show or set APM project root"
        ),
    ),
}
