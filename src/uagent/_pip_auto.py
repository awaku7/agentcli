# src/uagent/_pip_auto.py
"""Auto-install optional Python packages on ImportError."""

from __future__ import annotations

from .i18n import _

import json
import subprocess
import sys
import os

_ALLOWED_PACKAGES = {
    pkg.lower()
    for pkg in {
        # Core/provider packages that may be installed on first use.
        "uag-envsec",
        "openai",
        "lmstudio",
        "anthropic",
        "google-genai",
        "xai-sdk",
        "keyring",
        "openrouter",
        "llmcapa",
        "laya",
        "python-dotenv",
        "pyyaml",
        "certifi",
        "tqdm",
        "prompt-toolkit",
        "websockets",
        "opentelemetry-api",
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp",
        # Web/server and protocol packages.
        "fastapi",
        "uvicorn",
        "httpx",
        "requests",
        "urllib3",
        "mcp",
        "pydantic",
        "python-multipart",
        "jinja2",
        "pyreadline3",
        "pywin32",
        # Data/document/media packages.
        "numpy",
        "pandas",
        "scipy",
        "pint",
        "openpyxl",
        "python-docx",
        "python-pptx",
        "odfpy",
        "pdfplumber",
        "pypdf",
        "pymupdf",
        "msoffcrypto-tool",
        "pillow",
        "opencv-python-headless",
        "qrcode",
        "beautifulsoup4",
        "python-magic",
        "python-magic-bin",
        "pycdlib",
        "xverter",
        "CairoSVG",
        # Computer/network/automation packages.
        "playwright",
        "pyautogui",
        "pygetwindow",
        "bleak",
        "scapy",
        "psutil",
        "boto3",
        "azure-identity",
        "google-api-python-client",
        "google-cloud-texttospeech",
        "bac0",
        "pymodbus",
        "asyncua",
        "upnpy",
        "winrt-Windows.Devices.Geolocation",
        "pyobjc-framework-corelocation",
        "dbus-next",
        # Developer/analysis packages.
        "pytest",
        "pygments",
        "coverage",
        "tree-sitter",
        "tree-sitter-language-pack",
        "mdformat",
        "markitdown",
        "oletools",
        "packaging",
        "mermaid-cli",
        "ecdsa",
        "cryptography",
        "bitchat-protocol",
        "zai-sdk",
        "together",
        "sounddevice",
        # Packages used by tool-level lazy installers.
        "PySide6",
        "catboost",
        "charset-normalizer",
        "chronos-forecasting",
        "ewmh",
        "exstruct",
        "feedparser",
        "holidays",
        "janome",
        "jieba",
        "kiwipiepy",
        "lightgbm",
        "mdformat-frontmatter",
        "cyclonedx-python-lib",
        "spdx-tools",
        "deepl",
        "pywebrtc-audio",
        "paho-mqtt",
        "prophet",
        "pyobjc",
        "pythainlp",
        "python-dali",
        "python-dateutil",
        "scikit-learn",
        "statsforecast",
        "striprtf",
        # Existing compatibility entries.
        "fastapi",
        "uvicorn",
        "pydantic",
        "packaging",
        "playwright",
        "pyautogui",
        "python-docx",
        "openpyxl",
        "beautifulsoup4",
        "pypdf",
        "python-pptx",
        "pymupdf",
        "pillow",
        "qrcode",
        "pandas",
        "numpy",
        "sounddevice",
        "dbus-next",
        "pyobjc-framework-corelocation",
        "zai-sdk",
        "tree-sitter",
        "tree-sitter-language-pack",
        "httpx",
        "requests",
    }
}


def _install_policy() -> str:
    value = (os.environ.get("UAGENT_AUTO_INSTALL", "allow") or "allow").strip().lower()
    return value if value in {"allow", "prompt", "off"} else "allow"


def _install_allowed(package_name: str) -> bool:
    normalized = package_name.split("[", 1)[0].split("=", 1)[0].strip().lower()
    return normalized in _ALLOWED_PACKAGES


def _policy_message(label: str, mode: str) -> None:
    _status(
        _(
            "Automatic installation is disabled for %(label)s (policy: %(mode)s).",
            default="Automatic installation is disabled for %(label)s (policy: %(mode)s).",
        )
        % {"label": label, "mode": mode}
    )


def _display_active() -> bool:
    """Whether a coordinated display (console view / spinner) owns output."""
    try:
        from .runtime.display_channel import _active_console_view, stream_relay

        if _active_console_view() is not None or stream_relay() is not None:
            return True
    except Exception:
        pass
    try:
        from .runtime import spinner

        return spinner.is_running()
    except Exception:
        return False


def _status(message: str) -> None:
    """Show an install status line without fighting the spinner or view.

    While a turn's display is active, the line goes through the display
    channel, which stops the spinner before printing (or appends to the
    console view's document); otherwise it prints to stderr as before.
    """
    if _display_active():
        try:
            from .runtime.display_channel import post_notice

            post_notice(message, source="auto-install")
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def _run_captured(argv: list[str], *, timeout: int) -> tuple[int | None, str]:
    """Run an installer command with its output captured, not inherited.

    pip and playwright draw progress bars with carriage returns on the
    terminal; inheriting stderr lets them scribble over the spinner or
    the console view. The caller surfaces a bounded tail on failure.
    """
    try:
        result = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        output = result.stdout if isinstance(result.stdout, str) else ""
        return result.returncode, output
    except Exception:
        return None, ""


def _output_tail(output: str) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-20:])[-1000:]


def _stream_isatty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _confirm_install(label: str) -> bool:
    if not _stream_isatty(sys.stdin) or not _stream_isatty(sys.stderr):
        _policy_message(label, "prompt-noninteractive")
        return False
    prompt = _(
        "Install %(package)s now? [y/N] ", default="Install %(package)s now? [y/N] "
    ) % {"package": label}
    # While the full-screen console view owns the terminal, a direct
    # input() races the view's own stdin reading: the answer can be
    # swallowed into the view's submission queue and the turn blocks.
    # Ask through human_ask instead — the input loop suspends the
    # view and routes the reply, like every other coordinated prompt.
    try:
        from .runtime.display_channel import _active_console_view

        view_active = _active_console_view() is not None
    except Exception:
        view_active = False
    if view_active:
        try:
            from . import tools

            result = tools.run_tool("human_ask", {"message": prompt})
            payload = result if isinstance(result, dict) else json.loads(result)
            if isinstance(payload, dict) and isinstance(payload.get("d"), dict):
                # Standard envelope: the reply lives in d.
                payload = payload["d"]
            reply = payload.get("user_reply") if isinstance(payload, dict) else None
        except Exception:
            return False
        return str(reply or "").strip().lower() in {"y", "yes"}
    answer = input(prompt)
    return answer.strip().lower() in {"y", "yes"}


def _may_install(
    package_name: str,
    *,
    display_name: str | None = None,
    policy_override: str | None = None,
    confirm_install=None,
) -> bool:
    label = display_name or package_name
    policy = policy_override if policy_override is not None else _install_policy()
    if policy == "off":
        _policy_message(label, policy)
        return False
    if not _install_allowed(package_name):
        _policy_message(label, "not-allowlisted")
        return False
    if policy == "prompt":
        if confirm_install is not None:
            try:
                return bool(confirm_install(label))
            except Exception:
                return False
        return _confirm_install(label)
    return True


def _version_satisfies(installed: str, version_spec: str) -> bool:
    """Return whether an installed version satisfies a pip-style specifier."""

    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    spec = version_spec.strip()
    if not spec:
        return True
    if spec[0].isdigit():
        spec = f">={spec}"
    return Version(installed) in SpecifierSet(spec)


def auto_install(package_name: str, module_name: str | None = None) -> bool:
    """Try to install a Python package via pip, then verify it's importable.

    Args:
        package_name: The pip package name (e.g. 'mermaid-cli').
        module_name: The module to import after install (defaults to package_name).

    Returns:
        True if the module is importable after the attempt, False otherwise.
    """
    target = module_name or package_name

    # Try importing first
    try:
        __import__(target)
        return True
    except ImportError:
        pass

    if not _may_install(package_name):
        return False

    # Attempt pip install (output captured: pip's progress bars would
    # otherwise overwrite the spinner / console view mid-turn)
    _code, output = _run_captured(
        [sys.executable, "-m", "pip", "install", package_name],
        timeout=120,
    )

    # Verify after install
    try:
        __import__(target)
        return True
    except ImportError:
        tail = _output_tail(output)
        if tail:
            _status(tail)
        return False


def install_with_status(
    package_name: str,
    module_name: str | None = None,
    display_name: str | None = None,
    verify_submodule: str | None = None,
    version_spec: str | None = None,
    confirm_install=None,
) -> bool:
    """Auto-install a package with progress messages.

    Displays localized status messages during install.
    Falls back to auto_install if i18n messages are unavailable.

    Args:
        package_name: The pip package name.
        module_name: The module to import after install (defaults to package_name).
        display_name: Human-readable name for messages (defaults to package_name).
        verify_submodule: If set, additionally import this submodule (e.g. "PySide6.QtCore")
                          to verify C extension DLLs actually load. Default None.
        version_spec: PEP 440 version requirement (e.g. ">=0.5.0,<1"). If set, the
                      installed version is checked via importlib.metadata and reinstall
                      is triggered if it does not satisfy the requirement.
        confirm_install: Optional callable replacing the terminal prompt under
                      the "prompt" policy; called with the display label and
                      returns whether to install. Entry points whose console
                      streams cannot prompt (e.g. the GUI) supply their own.

    Returns:
        True if all imports succeed after the attempt, False otherwise.
    """
    label = display_name or package_name
    target = module_name or package_name

    def _ensure_pytest_companion() -> bool:
        if package_name.lower() != "pytest":
            return True
        try:
            import pygments  # noqa: F401

            return True
        except ImportError:
            return install_with_status("pygments", "pygments", display_name="pygments")

    def _run_pip(*args: str) -> tuple[bool, str]:
        full_pkg = package_name
        if version_spec:
            full_pkg = f"{package_name}{version_spec}"
        code, output = _run_captured(
            [sys.executable, "-m", "pip", "install", *args, full_pkg],
            timeout=120,
        )
        return code == 0, output

    def _check_version() -> bool:
        if not version_spec:
            return True
        try:
            from importlib.metadata import version as _pkg_version

            # Extras are pip requirement syntax, not distribution names.
            # Query the base distribution for requirements like foo[bar].
            distribution_name = package_name.split("[", 1)[0]
            installed = _pkg_version(distribution_name)
            return _version_satisfies(installed, version_spec)
        except Exception:
            return True  # version check failed, assume OK

    def _verify(*, fresh: bool = False) -> bool:
        # Check the installed distribution first: importing an old native
        # extension before upgrading leaves its binary module loaded.
        if not _check_version():
            return False
        if fresh and target in sys.modules:
            del sys.modules[target]
            if verify_submodule and verify_submodule in sys.modules:
                del sys.modules[verify_submodule]
        try:
            __import__(target)
        except ImportError:
            return False
        if verify_submodule:
            try:
                __import__(verify_submodule, fromlist=[""])
            except Exception:
                return False
        return True

    # Already works; also repair pytest's display dependency if needed.
    if _verify():
        return _ensure_pytest_companion()

    if not _may_install(
        package_name, display_name=label, confirm_install=confirm_install
    ):
        return False

    # Try installing
    _status(_("Installing %(label)s...") % {"label": label})
    _ok, output = _run_pip()
    if _verify(fresh=True):
        _status(_("%(label)s installed successfully.") % {"label": label})
        return _ensure_pytest_companion()

    # One more try with --force-reinstall (e.g. stale/corrupted installation)
    _status(_("Retrying with --force-reinstall..."))
    _ok, output = _run_pip("--force-reinstall")
    if _verify(fresh=True):
        _status(_("%(label)s installed successfully.") % {"label": label})
        return _ensure_pytest_companion()

    _status(_("Failed to install %(label)s.") % {"label": label})
    tail = _output_tail(output)
    if tail:
        _status(tail)
    return False


def install_playwright_with_chromium() -> bool:
    """Ensure playwright and chromium browser are installed.

    Installs the pip package if missing, and installs the Chromium browser
    binary via 'playwright install chromium' if not already present.

    Returns True if playwright and chromium are available after the attempt,
    False otherwise.
    """
    try:
        import playwright  # noqa: F401
    except ImportError:
        ok = install_with_status("playwright", display_name="playwright")
        if not ok:
            return False
        try:
            import playwright  # noqa: F401
        except ImportError:
            return False

    # Ensure Chromium browser binary is installed (output captured for
    # the same reason as pip's: its progress bars own the terminal
    # otherwise). A failed download now reports False instead of
    # claiming success and letting the browser launch fail later.
    code, output = _run_captured(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        timeout=300,
    )
    if code != 0:
        tail = _output_tail(output)
        if tail:
            _status(tail)
        return False

    return True
