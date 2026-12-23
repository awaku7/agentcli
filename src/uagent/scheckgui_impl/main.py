"""GUI entry point (split from scheckgui.py)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from ..decision.settings import (
    add_decision_provider_argument,
    configure_decision_settings,
)
from ..i18n import _, detect_lang
from .. import core
from .. import tools
from ..runtime import runtime_init as _runtime_init
from ..runtime.logging_setup import log_event
from ..runtime.sandbox_config import resolve_sandbox_mode as _resolve_sandbox_mode
from ..runtime.sandbox_config import sandbox_data_notice
from ..utils.paths import get_state_dir
from ..welcome import get_welcome_message
from . import state
from .config import GuiConfig, _load_font_size_config
from .mainwindow import MainWindow
from .theme import _GUI_STYLESHEET, should_use_stylesheet
from .widgets import RedirectToLog


def _confirm_llmcapa_install(label: str) -> bool:
    """Ask about the llmcapa repair with a GUI dialog.

    GUI startup redirects stdout/stderr to the log buffer, and
    RedirectToLog has no isatty(), so the installer's terminal prompt
    can never be answered here: the prompt policy silently skips the
    repair. A message box is the GUI's usable prompt; its answer is
    passed to the installer through ensure_llmcapa_version's confirm
    callback.
    """
    answer = QtWidgets.QMessageBox.question(
        None,
        _("Update llmcapa?"),
        _("Install %(package)s now?") % {"package": label},
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        QtWidgets.QMessageBox.No,
    )
    return answer == QtWidgets.QMessageBox.Yes


def main():
    from ..runtime.logging_setup import bind_event_context

    # Install the shared confirmation callback before GUI workers dispatch
    # side-effecting tools, so the gate can present its human_ask UI.
    tools.configure_default_confirmation()

    bind_event_context(session_id="gui", correlation_id="gui")
    log_event("gui.start")
    # Redirect stdout/stderr to in-memory buffer (no intermediate file)
    # Do this before any startup output.  A gui-scripts launcher has no
    # console on Windows, so stdout/stderr may also be None.
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    if original_stdout is not None:
        try:
            original_stdout.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass
    sys.stdout = RedirectToLog(state._log_buffer, original_stdout)
    sys.stderr = RedirectToLog(state._log_buffer, original_stderr)

    # readme/quickstart first-run display removed (files no longer bundled)
    print(get_welcome_message())
    try:
        from ..tools.mcp_servers_shared import ensure_mcp_config_template
    except ImportError:

        def ensure_mcp_config_template():
            pass  # type: ignore

    ensure_mcp_config_template()

    parser = argparse.ArgumentParser(add_help=False)
    add_decision_provider_argument(parser)
    parser.add_argument(
        "--workdir",
        "-C",
        dest="workdir",
        help=_(
            "Specify the working directory. If omitted, use the UAGENT_WORKDIR environment variable or the current directory."
        ),
    )
    parser.add_argument(
        "--sandbox",
        choices=("off", "auto", "mxc"),
        default=None,
        help=_(
            "Execution isolation mode: off, auto, or the Windows MXC ProcessContainer backend."
        ),
    )
    parser.add_argument(
        "--use-tool",
        dest="use_tool",
        action="store_true",
        default=None,
        help=_("Enable tool sending to LLM (overrides UAGENT_USE_TOOL env var)."),
    )
    parser.add_argument(
        "--no-use-tool",
        dest="use_tool",
        action="store_false",
        default=None,
        help=_("Disable tool sending to LLM (overrides UAGENT_USE_TOOL env var)."),
    )
    parser.add_argument(
        "--computer-use",
        dest="computer_use",
        action="store_true",
        default=None,
        help=_("Enable Computer Use (overrides UAGENT_COMPUTER_USE env var)."),
    )
    parser.add_argument(
        "--no-computer-use",
        dest="computer_use",
        action="store_false",
        default=None,
        help=_("Disable Computer Use (overrides UAGENT_COMPUTER_USE env var)."),
    )
    parser.add_argument(
        "--embedded",
        dest="embedded",
        action="store_true",
        default=False,
        help=_(
            "Embedded mode: disables the session store (UAGENT_SESSION_STORE=0) "
            "and hides tool management tools (tool_catalog, tool_load, unload_tool)."
        ),
    )
    from ..runtime.attachment_settings import (
        add_attachment_arguments,
        apply_attachment_arguments,
    )

    add_attachment_arguments(parser)
    args, unknown = parser.parse_known_args()
    # Before the first .env load, so the values join the startup snapshot
    # that wins over .env and survives later reloads.
    apply_attachment_arguments(args)
    app = QtWidgets.QApplication(sys.argv)
    if getattr(args, "embedded", False):
        os.environ["UAGENT_SESSION_STORE"] = "0"
        os.environ["UAGENT_EMBEDDED"] = "1"
    decision = _runtime_init.decide_workdir(
        cli_workdir=getattr(args, "workdir", None),
        env_workdir=os.environ.get("UAGENT_WORKDIR"),
    )
    _runtime_init.apply_workdir(decision)
    _runtime_init.reload_dotenv_custom()
    from ..runtime.process_registry import activate_tracking

    activate_tracking("gui")
    try:
        sandbox_mode = _resolve_sandbox_mode(
            getattr(args, "sandbox", None), os.environ.get("UAGENT_SANDBOX_MODE")
        )
    except ValueError as exc:
        QtWidgets.QMessageBox.critical(
            None,
            _("Sandbox unavailable"),
            _("Invalid sandbox configuration: %(error)s") % {"error": exc},
        )
        return 2
    try:
        from ..runtime.session_store import attach_opt_in_session_store

        attach_opt_in_session_store(
            core,
            project_path=decision.chosen_expanded,
            entry_point="gui",
        )
    except Exception as exc:
        print("[WARN] Session store unavailable: " + str(exc), file=sys.stderr)
    if getattr(args, "computer_use", None) is not None:
        os.environ["UAGENT_COMPUTER_USE"] = "1" if args.computer_use else "0"

    configure_decision_settings(cli_provider=getattr(args, "decision_provider", None))
    _runtime_init.validate_or_exit_startup_env(context="gui")
    if sandbox_mode == "off":
        # Repair a stale llmcapa before the first capability lookup
        # (see llmcapa_util.ensure_llmcapa_version).
        from ..llmcapa_util import ensure_llmcapa_version

        ensure_llmcapa_version(confirm_install=_confirm_llmcapa_install)

    # Initialize runtime tools_enabled flag.
    # Priority: --use-tool / --no-use-tool CLI arg > UAGENT_USE_TOOL env var > default ON.
    from ..env_utils import env_get as _env_get

    _use_tool_arg = getattr(args, "use_tool", None)
    if _use_tool_arg is not None:
        core.tools_enabled = bool(_use_tool_arg)
    else:
        _use_tool_env = (_env_get("UAGENT_USE_TOOL") or "").strip().lower()
        core.tools_enabled = _use_tool_env not in ("0", "false", "no", "off")

    prov = (os.environ.get("UAGENT_PROVIDER") or "azure").lower()
    model = ""

    sandbox_manager = None
    sandbox_scope = None
    core._sandbox_enabled = False
    core._sandbox_scope = None
    if sandbox_mode != "off":
        from ..runtime.mxc_backend import (
            MxcSessionManager,
            describe_probe,
            install_session_manager,
            mxc_sdk_is_installed,
            startup_scope,
        )

        allow_install = False
        if sandbox_mode == "mxc" and not mxc_sdk_is_installed():
            question = _(
                "Install the pinned MXC SDK (about 190 MB) in your user profile?"
            )
            data_notice = sandbox_data_notice()
            if data_notice:
                question += "\n\n" + data_notice
            answer = QtWidgets.QMessageBox.question(
                None,
                _("Install MXC Sandbox dependency?"),
                question,
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            if answer != QtWidgets.QMessageBox.Yes:
                QtWidgets.QMessageBox.critical(
                    None,
                    _("Sandbox unavailable"),
                    _("Sandbox dependency installation was declined; startup stopped."),
                )
                return 2
            allow_install = True
        try:
            sandbox_manager, sandbox_report = MxcSessionManager.initialize(
                allow_install=allow_install
            )
            install_session_manager(sandbox_manager)
            sandbox_scope = startup_scope(
                entry_point="gui",
                project_path=os.getcwd(),
                session_id=str(getattr(core, "session_id", "") or ""),
            )
            core._sandbox_enabled = True
            core._sandbox_scope = sandbox_scope
            print(f"[sandbox] enabled: {describe_probe(sandbox_report)}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(
                None,
                _("Sandbox unavailable"),
                _("Sandbox startup refused: %(error)s") % {"error": exc},
            )
            return 2

    # Resolve font size config file path
    try:
        state._FONT_SIZE_CONFIG_FILE = str(Path(get_state_dir()) / "gui_font_size.json")
    except Exception:
        pass

    # Load saved font size
    state._FONT_SIZE_LEVEL = _load_font_size_config()

    # ---- Modern font (base; _apply_font_size will fine-tune) ----
    try:
        _fd = QtGui.QFontDatabase()
        _is_mac = sys.platform == "darwin"
        ui_sizes = state._UI_FONT_SIZES_MAC if _is_mac else state._UI_FONT_SIZES
        _ui_size = ui_sizes[state._FONT_SIZE_LEVEL]
        if sys.platform == "win32":
            _font_name = "Segoe UI Variable"
            if not _fd.hasFamily(_font_name):
                _font_name = "Segoe UI"
            _font = QtGui.QFont(_font_name, _ui_size)
        elif _is_mac:
            _font_name = "SF Pro" if _fd.hasFamily("SF Pro") else "Helvetica Neue"
            _font = QtGui.QFont(_font_name, _ui_size)
        else:
            _font_name = "Noto Sans" if _fd.hasFamily("Noto Sans") else "sans-serif"
            _font = QtGui.QFont(_font_name, _ui_size)
        app.setFont(_font)
    except Exception:
        pass

    # ---- Stylesheet (light only: dark and high contrast keep the system palette) ----
    try:
        if should_use_stylesheet():
            app.setStyleSheet(_GUI_STYLESHEET)
    except Exception:
        pass

    try:
        if detect_lang() == "ar":
            app.setLayoutDirection(QtCore.Qt.RightToLeft)
    except Exception:
        pass

    def _run_gui_hook(fn, *hook_args):
        if sandbox_mode == "off":
            return fn(*hook_args)
        from ..runtime.execution_broker import SecurityProfile, execution_profile

        with execution_profile(
            SecurityProfile.LOCAL_TRUSTED,
            sandbox_enabled=True,
            scope=sandbox_scope,
        ):
            return fn(*hook_args)

    win = MainWindow(GuiConfig(prov, model, unknown[0] if unknown else None))
    win.show()

    # Fire SessionStart hook and inject stdout into the open conversation
    try:
        from ..hooks_engine import (
            fire_session_start,
            inject_hook_context,
            take_pending_session_hook_texts,
        )

        _ss_results = _run_gui_hook(fire_session_start)
        msgs = getattr(win, "messages", None)
        if isinstance(msgs, list):
            inject_hook_context(
                msgs, _ss_results, event_name="SessionStart", replace_event=False
            )
            take_pending_session_hook_texts()
    except Exception:
        pass

    exit_code = app.exec()

    # Fire Stop hook
    try:
        from ..hooks_engine import fire_stop

        _run_gui_hook(fire_stop)
    except Exception:
        pass
    if sandbox_manager is not None:
        try:
            sandbox_manager.close_all()
            from ..runtime.mxc_backend import install_session_manager

            install_session_manager(None)
        except Exception:
            pass

    sys.exit(exit_code)
