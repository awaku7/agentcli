from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
SCRIPT_PATH = SCRIPTS_DIR / "repair_tool_json_i18n.py"
SPEC = importlib.util.spec_from_file_location("repair_tool_json_i18n", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
repair = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = repair
SPEC.loader.exec_module(repair)


def test_translate_batch_unwraps_standard_envelope(monkeypatch) -> None:
    """The migrated translate_text returns {"ok", "msg", "d": {...}}.

    Regression: reading top-level "translated" missed every successful
    translation and kept the English input instead.
    """

    def fake_run_tool(payload):
        return json.dumps({"ok": True, "msg": "ok", "d": {"translated": ["Bonjour"]}})

    monkeypatch.setattr(repair, "run_tool", fake_run_tool)
    assert repair.translate_batch("fr", ["Hello"]) == ["Bonjour"]


def test_translate_batch_envelope_failure_keeps_source(monkeypatch) -> None:
    def fake_run_tool(payload):
        return json.dumps({"ok": False, "msg": "boom", "d": {}})

    monkeypatch.setattr(repair, "run_tool", fake_run_tool)
    assert repair.translate_batch("fr", ["Hello"]) == ["Hello"]
