from __future__ import annotations

# tools/screenshot_tool.py
from ..runtime.workspace_context import resolve_workspace_path
from .i18n_helper import make_tool_translator
from .._pip_auto import install_with_status
from .response_util import make_std_response

_ = make_tool_translator(__file__)

import base64
import datetime
import importlib
import importlib.util
import os
import time
from typing import Any

# pyautogui/pygetwindow pull in pyscreeze, cv2 and friends (~100 ms), so they
# are imported on first use, not when the plugin loader imports this module.
# ``_NOT_LOADED`` means "not tried yet"; ``None`` means "unavailable" (tests
# also set ``None`` to simulate a missing package).
_NOT_LOADED: Any = object()
pyautogui: Any = _NOT_LOADED
pygetwindow: Any = _NOT_LOADED


def _import_or_install(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except Exception:
        pass
    # Install only when the package is truly absent; an installed package that
    # fails to import (e.g. no display) must not trigger a reinstall.
    if importlib.util.find_spec(name) is None and install_with_status(name):
        try:
            return importlib.import_module(name)
        except Exception:
            return None
    return None


def _ensure_screenshot_dependencies() -> None:
    global pyautogui, pygetwindow
    if pyautogui is _NOT_LOADED:
        pyautogui = _import_or_install("pyautogui")
    if pygetwindow is _NOT_LOADED:
        pygetwindow = _import_or_install("pygetwindow")


TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "screenshot",
        "description": _(
            "tool.description",
            default="Captures a screenshot of the entire desktop or a specific window.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "screenshot",
                "screenshot",
                "screen capture",
                "window capture",
                "desktop screenshot",
                "png capture",
                "snapshot",
            ],
        ),
        "x_search_terms_en": [
            "screenshot",
            "screenshot",
            "screen capture",
            "window capture",
            "desktop screenshot",
            "png capture",
            "snapshot",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": _(
                        "param.output_path.description",
                        default="Path for the saved file (recommended: . png).",
                    ),
                },
                "title": {
                    "type": "string",
                    "description": _(
                        "param.title.description",
                        default="Target window title (partial match). If specified, the window is activated and only that region is captured.",
                    ),
                },
                "delay": {
                    "type": "integer",
                    "description": _(
                        "param.delay.description",
                        default="Wait time before capture in seconds. Default is 1 second.",
                    ),
                },
                "close": {
                    "type": "boolean",
                    "description": _(
                        "param.close.description",
                        default="Whether to close the window after capture. Only effective if window_title is specified.",
                    ),
                },
            },
            "required": [],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    _ensure_screenshot_dependencies()
    if pyautogui is None:
        return make_std_response(
            False,
            _(
                "err.pyautogui_missing",
                default="[screenshot error] pyautogui module is not installed.",
            ),
        )

    window_title = str(args.get("window_title") or args.get("title") or "").strip()
    if window_title and pygetwindow is None:
        return make_std_response(
            False,
            _(
                "err.pygetwindow_missing",
                default="[screenshot error] pygetwindow module is not installed (required for window targeting).",
            ),
        )

    file_path = str(args.get("output_path") or "").strip()
    delay = args.get("delay", 1)
    close_window = bool(args.get("close_window", args.get("close", False)))

    if not file_path:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = "_window" if window_title else ""
        file_path = os.path.abspath(
            resolve_workspace_path(f"screenshot_{ts}{suffix}.png")
        )

    try:
        region = None
        target_win = None

        if window_title:
            windows = pygetwindow.getWindowsWithTitle(window_title)
            if not windows:
                return make_std_response(
                    False,
                    _(
                        "err.window_not_found",
                        default="[screenshot error] No window found matching title: '{title}'",
                    ).format(title=window_title),
                )

            target_win = windows[0]

            try:
                if target_win.isMinimized:
                    target_win.restore()
                target_win.activate()
            except Exception:
                pass

            time.sleep(delay)
            region = (
                target_win.left,
                target_win.top,
                target_win.width,
                target_win.height,
            )

        else:
            time.sleep(delay)

        pyautogui.screenshot(file_path, region=region)

        # Notify user (beep)
        print("\a", end="", flush=True)

        msg = _("out.ok", default="[screenshot] Successfully saved to {path}").format(
            path=file_path
        )

        if window_title and target_win and close_window:
            try:
                target_win.close()
                msg = _(
                    "out.ok_closed",
                    default="[screenshot] Successfully saved to {path} and closed the window.",
                ).format(path=file_path)
            except Exception as e:
                msg = _(
                    "err.close_fail",
                    default="[screenshot] Successfully saved to {path} but failed to close window: {err}",
                ).format(path=file_path, err=e)

        # Real backends create the file; keep mocked/test backends usable too.
        encoded_image = ""
        try:
            if os.path.isfile(file_path):
                with open(file_path, "rb") as image_file:
                    encoded_image = base64.b64encode(image_file.read()).decode("ascii")
        except OSError:
            encoded_image = ""

        data: dict[str, Any] = {
            "saved_path": file_path,
            "saved_files": [file_path],
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": os.path.basename(file_path),
                    "path": file_path,
                    "saved_path": file_path,
                    "data_base64": encoded_image,
                }
            ],
            "next_action": {
                "type": "user_message",
                "content": _(
                    "next_action.analyze_screenshot",
                    default="Please analyze this screenshot.",
                ),
            },
        }
        if window_title:
            data["window_title"] = window_title
        if region is not None:
            data["region"] = {
                "left": region[0],
                "top": region[1],
                "width": region[2],
                "height": region[3],
            }
        data["delay"] = delay
        data["close_window"] = close_window

        return make_std_response(True, msg, data)

    except Exception as e:
        return make_std_response(
            False,
            _(
                "err.capture_fail",
                default="[screenshot error] Failed to capture screenshot: {err}",
            ).format(err=e),
        )
