# src/uagent/_pip_auto.py
"""Auto-install optional Python packages on ImportError."""

from __future__ import annotations

from .i18n import _

import json
import os
import re
import subprocess
import sys
import threading
import time
from functools import lru_cache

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
        "fonttools",
        "mermaidx",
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
        "markdown-it-py",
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
        "hidapi",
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
        "pynacl",
        "pyserial",
        "python-dali",
        "python-dateutil",
        "pyusb",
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

_INSTALL_LOCKS: dict[str, threading.Lock] = {}
_INSTALL_LOCKS_GUARD = threading.Lock()


def _install_lock(package_name: str) -> threading.Lock:
    """Return a process-local lock shared by installers for one distribution."""
    key = package_name.split("[", 1)[0].strip().lower().replace("_", "-")
    with _INSTALL_LOCKS_GUARD:
        return _INSTALL_LOCKS.setdefault(key, threading.Lock())


# A failed background install is not repeated at every start: the next attempt
# waits an hour, and twice as long after each further failure, up to a day.
_RETRY_FIRST_SECONDS = 60 * 60
_RETRY_LAST_SECONDS = 24 * 60 * 60


def _failures_path() -> str:
    from .utils.paths import get_cache_dir

    return os.path.join(str(get_cache_dir()), "failed_installs.json")


def _read_failures() -> dict[str, dict[str, float]]:
    try:
        with open(_failures_path(), encoding="utf-8") as stream:
            data = json.load(stream)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if isinstance(value, dict)}


def _failure_key(requirement: str) -> str:
    # Another environment or another required version is a new attempt.
    return f"{sys.prefix}|{requirement}"


def _failed_recently(requirement: str) -> bool:
    entry = _read_failures().get(_failure_key(requirement))
    if not entry:
        return False
    try:
        count = max(1, int(entry["count"]))
        elapsed = time.time() - float(entry["time"])
    except Exception:
        return False
    wait = min(_RETRY_LAST_SECONDS, _RETRY_FIRST_SECONDS * 2 ** min(count - 1, 10))
    # A negative age means that the clock was set back: try again.
    return 0 <= elapsed < wait


def _remember_result(requirement: str, installed: bool) -> None:
    """Record a background install; problems with the record are ignored."""
    try:
        failures = _read_failures()
        key = _failure_key(requirement)
        previous = failures.pop(key, None)
        if installed:
            if previous is None:
                return
        else:
            try:
                count = int((previous or {}).get("count", 0))
            except Exception:
                count = 0
            failures[key] = {"count": count + 1, "time": time.time()}
        path = _failures_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = f"{path}.{os.getpid()}.tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(failures, stream)
        os.replace(temporary, path)
    except Exception:
        return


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


# uag's own distribution: its Requires-Dist (pyproject.toml's dependencies
# and extras) is the single source of the supported minimum versions.
_OWN_DISTRIBUTION = "uag"
_EXTRA_MARKER = re.compile(r"""extra\s*==\s*["']([^"']+)["']""")


@lru_cache(maxsize=1)
def _declared_requirements() -> dict[str, str]:
    """Canonical package name -> version specifier declared by uag.

    Read from the installed uag metadata, so it follows pyproject.toml.
    Entries whose environment marker does not match this platform are
    skipped; a package listed in several extras gets the intersection of
    its specifiers.  Empty when uag is not installed (a source checkout
    on PYTHONPATH) or the metadata cannot be read.
    """
    try:
        from importlib.metadata import PackageNotFoundError, requires

        from packaging.requirements import Requirement
        from packaging.specifiers import SpecifierSet
        from packaging.utils import canonicalize_name
    except Exception:
        return {}
    try:
        lines = requires(_OWN_DISTRIBUTION) or []
    except PackageNotFoundError:
        return {}
    except Exception:
        return {}
    merged: dict[str, SpecifierSet] = {}
    for line in lines:
        try:
            req = Requirement(line)
        except Exception:
            continue
        if req.marker is not None:
            extras = _EXTRA_MARKER.findall(str(req.marker)) or [""]
            try:
                applies = any(req.marker.evaluate({"extra": e}) for e in extras)
            except Exception:
                applies = False
            if not applies:
                continue
        if not str(req.specifier):
            continue
        name = canonicalize_name(req.name)
        merged[name] = merged.get(name, SpecifierSet()) & req.specifier
    return {name: str(spec) for name, spec in merged.items()}


def declared_version_spec(package_name: str) -> str | None:
    """The version specifier uag declares for ``package_name``, if any.

    ``package_name`` may carry pip extras (``google-genai[httpx]``).
    """
    try:
        from packaging.utils import canonicalize_name

        name = canonicalize_name(package_name.split("[", 1)[0].strip())
    except Exception:
        return None
    return _declared_requirements().get(name) or None


def below_declared_minimum(package_name: str) -> bool:
    """Whether the installed ``package_name`` is older than uag declares.

    False when the package is not installed, not declared, or cannot be
    checked.  One metadata read; never imports the package.
    """
    declared = declared_version_spec(package_name)
    if not declared:
        return False
    lower = _lower_bounds(declared)
    if not lower:
        return False
    try:
        from importlib.metadata import version as _pkg_version

        installed = _pkg_version(package_name.split("[", 1)[0].strip())
        return not _version_satisfies(installed, lower)
    except Exception:
        return False


def _lower_bounds(version_spec: str) -> str:
    """Only the lower-bound clauses of ``version_spec``.

    The installer raises a package to uag's minimum but never downgrades
    one the user installed above an upper bound: the installed version is
    checked against the lower bounds only, while an upgrade installs the
    full specifier.  ``==`` / ``~=`` count as their lower bound.
    """
    try:
        from packaging.specifiers import SpecifierSet
    except Exception:
        return ""
    clauses = []
    for clause in SpecifierSet(version_spec):
        if clause.operator in (">=", ">"):
            clauses.append(str(clause))
        elif clause.operator in ("==", "~=", "===") and "*" not in clause.version:
            clauses.append(f">={clause.version}")
    return ",".join(clauses)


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


# Packages that were installed but can only be loaded by a new process.
_RESTART_NEEDED: set[str] = set()
_RELAUNCHED_ENV = "UAGENT_RELAUNCHED_AFTER_INSTALL"


def relaunch_after_install(package_name: str) -> None:
    """Run the current command again if only a new process can use the package.

    Exits with the new process's exit code. Returns when a restart would not help
    or has been tried already, so that a lasting problem cannot start processes
    forever.
    """
    if package_name not in _RESTART_NEEDED or _RELAUNCHED_ENV in os.environ:
        return
    environment = {**os.environ, _RELAUNCHED_ENV: "1"}
    sys.exit(subprocess.call([sys.executable, *sys.orig_argv[1:]], env=environment))


def _imports_in_new_process(modules: list[str]) -> bool:
    """Check an installation without this process's loader state."""
    code = "; ".join(f"import {module}" for module in modules)
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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
    background: bool = False,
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
                      is triggered if it does not satisfy the requirement.  When
                      omitted, uag's own declared requirement for the package
                      (pyproject.toml, via :func:`declared_version_spec`) applies:
                      an install below its minimum is upgraded, one above an
                      upper bound is left alone.
        confirm_install: Optional callable replacing the terminal prompt under
                      the "prompt" policy; called with the display label and
                      returns whether to install. Entry points whose console
                      streams cannot prompt (e.g. the GUI) supply their own.
        background: The caller works without the package (a check at startup),
                      so an install that failed recently is not tried again yet.
                      Leave it out when the user needs the package now.

    Returns:
        True if all imports succeed after the attempt, False otherwise.
    """
    label = display_name or package_name
    target = module_name or package_name
    loaded_before = target in sys.modules
    install_spec = version_spec
    check_spec = version_spec
    if not version_spec:
        declared = declared_version_spec(package_name)
        if declared:
            install_spec = declared
            check_spec = _lower_bounds(declared)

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
        if install_spec:
            full_pkg = f"{package_name}{install_spec}"
        code, output = _run_captured(
            [sys.executable, "-m", "pip", "install", *args, full_pkg],
            timeout=120,
        )
        return code == 0, output

    def _check_version() -> bool:
        if not check_spec:
            return True
        try:
            from importlib.metadata import version as _pkg_version

            # Extras are pip requirement syntax, not distribution names.
            # Query the base distribution for requirements like foo[bar].
            distribution_name = package_name.split("[", 1)[0]
            installed = _pkg_version(distribution_name)
            return _version_satisfies(installed, check_spec)
        except Exception:
            return True  # version check failed, assume OK

    import_error = ""

    def _verify() -> bool:
        nonlocal import_error
        # Check the installed distribution first: importing an old native
        # extension before upgrading leaves its binary module loaded.
        if not _check_version():
            return False
        # A package this process had already imported is never evicted:
        # its submodules and native extensions cannot be reloaded safely
        # (NumPy: "cannot load module more than once per process"). It
        # keeps running the old version until restart (see below).
        # Do not evict a module from sys.modules here. Another thread may be
        # importing it (provider SDKs are preloaded during startup), and
        # deleting it mid-import can corrupt importlib's module bookkeeping.
        # Failed imports are removed by Python itself; the next import will
        # naturally retry against the installed files.
        try:
            __import__(target)
            if verify_submodule:
                __import__(verify_submodule, fromlist=[""])
        except Exception as exc:
            import_error = f"{type(exc).__name__}: {exc}"
            return False
        return True

    # Already works; also repair pytest's display dependency if needed.
    if _verify():
        return _ensure_pytest_companion()

    def _installed() -> bool:
        _status(_("%(label)s installed successfully.") % {"label": label})
        if loaded_before:
            _status(
                _(
                    "%(label)s was upgraded; restart to use the new version.",
                    default="%(label)s was upgraded; restart to use the new version.",
                )
                % {"label": label}
            )
        return _ensure_pytest_companion()

    def _needs_restart(pip_succeeded: bool) -> bool:
        """Report an install that works, only not in this process.

        On Windows, a native package replaced while the process runs can fail
        to load its DLLs there although a new process loads them.
        """
        modules = [target, *([verify_submodule] if verify_submodule else [])]
        if not (
            pip_succeeded and _check_version() and _imports_in_new_process(modules)
        ):
            return False
        _RESTART_NEEDED.add(package_name)
        _status(
            _(
                "%(label)s was upgraded; restart to use the new version.",
                default="%(label)s was upgraded; restart to use the new version.",
            )
            % {"label": label}
        )
        return True

    # Several startup/plugin paths can discover the same missing dependency
    # concurrently. Serialize the install and re-check after acquiring the
    # lock so only the first caller invokes pip.
    with _install_lock(package_name):
        if _verify():
            return _ensure_pytest_companion()
        requirement = f"{package_name}{install_spec or ''}"
        if background and _failed_recently(requirement):
            _status(_("Failed to install %(label)s.") % {"label": label})
            return False
        if not _may_install(
            package_name, display_name=label, confirm_install=confirm_install
        ):
            return False

        # Try installing
        _status(_("Installing %(label)s...") % {"label": label})
        ok, output = _run_pip()
        if _verify():
            if background:
                _remember_result(requirement, True)
            return _installed()
        if _needs_restart(ok):
            return False

        # One more try with --force-reinstall (e.g. stale/corrupted installation)
        _status(_("Retrying with --force-reinstall..."))
        ok, output = _run_pip("--force-reinstall")
        if _verify():
            if background:
                _remember_result(requirement, True)
            return _installed()
        if _needs_restart(ok):
            return False

        if background:
            _remember_result(requirement, False)
        _status(_("Failed to install %(label)s.") % {"label": label})
        tail = _output_tail(output)
        if tail:
            _status(tail)
        # pip can succeed while the import fails; say why.
        if import_error:
            _status(import_error)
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
    # Nothing is said when the browser is there already, which is quick.
    notice = threading.Timer(
        3, _status, (_("Installing %(label)s...") % {"label": "Chromium"},)
    )
    notice.daemon = True
    notice.start()
    try:
        code, output = _run_captured(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            timeout=300,
        )
    finally:
        notice.cancel()
    if code != 0:
        tail = _output_tail(output)
        if tail:
            _status(tail)
        return False

    return True
