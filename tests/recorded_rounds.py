"""Results of whole turns, recorded once and compared by the tests.

``fixtures/rounds`` was recorded with the older round implementation before it
was removed, so it holds what the providers got and what the user saw then.
After an intended change run the tests with ``UAG_RECORD_ROUNDS=1`` and read the
difference.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from uagent import tools
from uagent.tools import _trace

FOLDER = Path(__file__).with_name("fixtures") / "rounds"


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _plain(value: Any, key: str = "") -> Any:
    """``value`` as JSON, without what depends on the machine or model catalog."""
    if key == "max_tokens" and isinstance(value, int):
        return "a limit"
    if isinstance(value, dict):
        return {str(name): _plain(child, name) for name, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    if isinstance(value, str):
        value = re.sub(r"\nTraceback.*", "\n(traceback)", value, flags=re.DOTALL)
        return re.sub(r" \(\d+\.\ds\)", "", value)
    if value is None or isinstance(value, (int, float)):
        return value
    return repr(value)


@pytest.fixture
def recorded(request, monkeypatch):
    """Compare values with those recorded for the same test."""
    run_tool = tools.run_tool

    def run(name, args, **kwargs):
        # What a real tool answers is not part of these tests.
        if name in {"generate_image", "tool_catalog"}:
            return f"[result of {name}]"
        return run_tool(name, args, **kwargs)

    monkeypatch.setattr(tools, "run_tool", run)
    # Calls that another test left open change how results are indented.
    monkeypatch.setattr(_trace, "_PENDING_TRACES", [])
    path = FOLDER / f"{Path(request.node.path).stem.removeprefix('test_')}.json"
    seen: Counter[str] = Counter()

    def check(**values: Any) -> None:
        name = request.node.name
        seen[name] += 1
        if seen[name] > 1:
            name += f" #{seen[name]}"
        found = _plain(values)
        if os.environ.get("UAG_RECORD_ROUNDS"):
            everything = {**_load(path), name: found}
            path.parent.mkdir(parents=True, exist_ok=True)
            # One line for each test keeps the file small and its changes readable.
            lines = [
                f"{json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}"
                for key, value in sorted(everything.items())
            ]
            text = "{\n" + ",\n".join(lines) + "\n}\n"
            path.write_text(text, encoding="utf-8", newline="\n")
        assert found == _load(path)[name]

    return check
