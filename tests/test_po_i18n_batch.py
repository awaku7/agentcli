from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "po_i18n_batch.py"
SPEC = importlib.util.spec_from_file_location("po_i18n_batch", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
batch = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = batch
SPEC.loader.exec_module(batch)


def test_translate_lang_unwraps_standard_envelope(tmp_path, monkeypatch) -> None:
    """The migrated translate_text returns {"ok", "msg", "d": {...}}.

    Regression: reading top-level "translated" treated every success as
    a length mismatch and fell back to the English input.
    """
    texts = ["Hello", "Goodbye"]
    job_dir = tmp_path / "fr"
    job_dir.mkdir()
    (job_dir / "values_en.json").write_text(
        json.dumps(texts, ensure_ascii=False),
        encoding="utf-8",
    )
    (job_dir / "manifest.json").write_text(
        json.dumps(
            {
                "items": [
                    {"id": index, "tool": "sample", "key": f"k{index}", "text": text}
                    for index, text in enumerate(texts)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def fake_run_tool(payload):
        return json.dumps(
            {
                "ok": True,
                "msg": "ok",
                "d": {"translated": [f"fr:{text}" for text in payload["texts"]]},
            }
        )

    monkeypatch.setattr(batch, "_import_translate_run_tool", lambda: fake_run_tool)

    batch.translate_lang(
        "fr",
        tmp_path,
        source_lang="en",
        max_chars=8000,
        max_items=40,
        sleep_s=0,
    )

    out = json.loads((job_dir / "values_translated.json").read_text(encoding="utf-8"))
    assert out == ["fr:Hello", "fr:Goodbye"]
