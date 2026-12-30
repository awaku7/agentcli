"""Start UAG for a due OS timer. The OS runs this file by its path.

``python -m uagent`` needs an installed UAG, but UAG also runs from a source
folder that only its starter script knows. Starting from here uses the same
UAG as the one that set the timer.

The OS shows a console that closes with the process, so a run that fails
leaves a record, which a running UAG shows (``scheduler/os_failures.py``).
Anything beyond ``os`` and ``sys`` is imported after ``use_own_package()``: until
then, a module in this folder could be taken for one of the standard library.
"""

import os
import sys

_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
_TAIL_CHARS = 8000


def _same_path(first: str, second: str) -> bool:
    return os.path.normcase(os.path.realpath(first or os.curdir)) == os.path.normcase(
        os.path.realpath(second)
    )


def use_own_package() -> None:
    """Make ``import uagent`` find the UAG that this file belongs to."""
    # Python puts the folder of the file it runs first. Its modules would hide
    # others of the same name.
    sys.path[:] = [path for path in sys.path if not _same_path(path, _PACKAGE_DIR)]
    root = os.path.dirname(_PACKAGE_DIR)
    if not any(_same_path(path, root) for path in sys.path):
        sys.path.insert(0, root)


class _Tail:
    """Pass output through and keep its end, also in ``parent`` if given."""

    def __init__(self, stream, parent=None):
        self._stream = stream
        self._parent = parent
        self.text = ""

    def _keep(self, text):
        self.text = (self.text + text)[-_TAIL_CHARS:]

    def write(self, text):
        self._keep(str(text))
        if self._parent is not None:
            self._parent._keep(str(text))
        return self._stream.write(text) if self._stream is not None else len(text)

    def flush(self):
        if self._stream is not None:
            self._stream.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _argument(name: str) -> str:
    try:
        return sys.argv[sys.argv.index(name) + 1]
    except (ValueError, IndexError):
        return ""


def _read_payload(path: str) -> dict:
    import json

    try:
        with open(path, encoding="utf-8") as stream:
            payload = json.load(stream)
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def _record_failure(path: str, payload: dict, error: str, output: str) -> None:
    import json

    record = {
        "label": str(payload.get("on_timeout_prompt") or payload.get("message") or ""),
        "due_at": str(payload.get("due_at") or ""),
        "error": error[-_TAIL_CHARS:],
        "output": output,
    }
    pending = path + ".tmp"
    try:
        descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        os.replace(pending, path)
    except OSError:
        pass


def main() -> int:
    use_own_package()
    base = os.path.join(
        _argument("--scheduled-payload-dir"), _argument("--scheduled-payload-id")
    )
    # Read now: the run takes the payload away.
    payload = _read_payload(base + ".json")
    # A failed request to the model is printed to stdout, other errors to stderr.
    # ``output`` holds both in the order in which they were written.
    output = _Tail(sys.stdout)
    tail = _Tail(sys.stderr, parent=output)
    sys.stdout = output
    # The check for missing settings writes to ``__stderr__``.
    sys.stderr = sys.__stderr__ = tail
    try:
        from uagent.cli_entry import main as uag_main

        code = uag_main()
        error = ""
    except SystemExit as exc:
        code = exc.code
        error = code if isinstance(code, str) else ""
    except BaseException:
        import traceback

        code = 1
        error = traceback.format_exc()
        tail.write(error)
    finally:
        sys.stdout = output._stream
        sys.stderr = sys.__stderr__ = tail._stream
    if code is None or code == 0:
        return 0
    if error:
        _record_failure(base + ".failed", payload, error, "")
    else:
        _record_failure(base + ".failed", payload, tail.text, output.text)
    return code if isinstance(code, int) else 1


if __name__ == "__main__":
    raise SystemExit(main())
