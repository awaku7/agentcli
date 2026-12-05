from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "tool_json_i18n_batch.py"
SPEC = importlib.util.spec_from_file_location("tool_json_i18n_batch", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
batch = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = batch
SPEC.loader.exec_module(batch)


def _write_catalog(path: Path, data: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_source(path: Path, defaults: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"_({key!r}, default={value!r})" for key, value in defaults.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_status_defaults_to_all_non_english_locales_without_adding_blocks(
    tmp_path: Path, capsys
) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    _write_catalog(tools_dir / "sample_tool.json", {})

    rc = batch.main(
        [
            "status",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert "tools_scanned: 1" in output
    assert len(batch.SUPPORTED_TOOL_LOCALES) == 38
    assert "supported_locales: 38" in output
    assert f"languages_scanned: {len(batch.SUPPORTED_TARGET_LOCALES)}" in output
    assert "missing_units: 0" in output
    assert "same_as_english_candidates: 0" in output
    assert "review_candidates: 0" in output


def test_status_add_lang_reports_missing_locale_blocks(tmp_path: Path, capsys) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    _write_catalog(tools_dir / "sample_tool.json", {})

    rc = batch.main(
        [
            "status",
            "--add-lang",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert f"missing_units: {len(batch.SUPPORTED_TARGET_LOCALES)}" in output


def test_status_reports_english_matches_as_review_candidates(
    tmp_path: Path, capsys
) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    catalog: dict[str, object] = {}
    for lang in batch.SUPPORTED_TARGET_LOCALES:
        catalog[lang] = {"tool.description": "Hello"}
    _write_catalog(tools_dir / "sample_tool.json", catalog)

    rc = batch.main(
        [
            "status",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert f"languages_scanned: {len(batch.SUPPORTED_TARGET_LOCALES)}" in output
    assert "missing_units: 0" in output
    assert (
        f"same_as_english_candidates: {len(batch.SUPPORTED_TARGET_LOCALES)}" in output
    )
    assert f"review_candidates: {len(batch.SUPPORTED_TARGET_LOCALES)}" in output
    assert (
        f"affected_tool_language_pairs: {len(batch.SUPPORTED_TARGET_LOCALES)}" in output
    )
    assert "same_as_english_by_language:" in output
    assert "ja       1" in output


def test_status_explicit_langs_still_limit_scope(tmp_path: Path, capsys) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    _write_catalog(
        tools_dir / "sample_tool.json",
        {"ja": {"tool.description": "Hello"}},
    )

    rc = batch.main(
        [
            "status",
            "--langs",
            "ja",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert "languages_scanned: 1" in output
    assert "missing_units: 0" in output
    assert "same_as_english_candidates: 1" in output
    assert "review_candidates: 1" in output


def test_status_ignores_empty_english_source_values(tmp_path: Path, capsys) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {
            "empty": "",
            "nonempty": "Hello",
        },
    )
    catalog: dict[str, object] = {
        "ja": {
            "empty": "",
            "nonempty": "こんにちは",
        },
    }
    _write_catalog(tools_dir / "sample_tool.json", catalog)

    rc = batch.main(
        [
            "status",
            "--langs",
            "ja",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert "missing_units: 0" in output
    assert "same_as_english_candidates: 0" in output
    assert "review_candidates: 0" in output


def test_status_allows_locale_specific_search_term_counts(
    tmp_path: Path, capsys
) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {
            "x_search_terms": [
                "current location",
                "gps coordinates",
                "geolocation",
            ]
        },
    )
    _write_catalog(
        tools_dir / "sample_tool.json",
        {"ja": {"x_search_terms": ["現在地", "位置情報"]}},
    )

    rc = batch.main(
        [
            "status",
            "--langs",
            "ja",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert "missing_units: 0" in output
    assert "same_as_english_candidates: 0" in output
    assert "review_candidates: 0" in output


def test_uagent_env_protect_terms_extract_identifiers() -> None:
    assert batch._uagent_env_protect_terms(
        [
            "Set UAGENT_BRAVE_API_KEY.",
            "Use UAGENT_AZURE_* or UAGENT_AZURE_IMG_ANALYSIS_*.",
            "Set UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME.",
            "Duplicate UAGENT_BRAVE_API_KEY.",
        ]
    ) == [
        "UAGENT_BRAVE_API_KEY",
        "UAGENT_AZURE_*",
        "UAGENT_AZURE_IMG_ANALYSIS_*",
        "UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME",
    ]


def test_translate_lang_protects_uagent_env_identifiers(
    tmp_path: Path, monkeypatch
) -> None:
    texts = [
        "Set UAGENT_AZURE_* or UAGENT_AZURE_IMG_ANALYSIS_*.",
        "Set UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME.",
    ]
    job_dir = tmp_path / "ja"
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

    payloads = []

    def fake_run_tool(payload):
        payloads.append(payload)
        return json.dumps({"ok": True, "translated": payload["texts"]})

    monkeypatch.setattr(batch, "_import_translate_run_tool", lambda: fake_run_tool)

    batch.translate_lang(
        "ja",
        tmp_path,
        source_lang="en",
        provider="google",
        max_chars=8000,
        max_items=40,
        sleep_s=0,
    )

    assert len(payloads) == 1
    protected = payloads[0]["extra_protect_terms"]
    assert "UAGENT_AZURE_*" in protected
    assert "UAGENT_AZURE_IMG_ANALYSIS_*" in protected
    assert "UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME" in protected


def test_translate_lang_unwraps_standard_envelope(tmp_path: Path, monkeypatch) -> None:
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
        provider="google",
        max_chars=8000,
        max_items=40,
        sleep_s=0,
    )

    out = json.loads((job_dir / "values_translated.json").read_text(encoding="utf-8"))
    assert out == ["fr:Hello", "fr:Goodbye"]


def test_pip_install_protect_terms_extract_complete_commands() -> None:
    assert batch._pip_install_protect_terms(
        [
            "Install it with: pip install bleak",
            "Then run pip install PySide6.",
            "Multiple: pip install foo bar",
            "Pinned: pip install foo==1.2",
            "Options: pip install --upgrade foo",
            "A bleak outlook should remain translatable.",
            "Duplicate: pip install bleak",
        ]
    ) == [
        "pip install bleak",
        "bleak",
        "pip install PySide6",
        "PySide6",
        "pip install foo bar",
        "foo",
        "bar",
        "pip install foo==1.2",
        "pip install --upgrade foo",
    ]


def test_pip_install_commands_keep_version_dots_but_drop_sentence_punctuation() -> None:
    assert batch._pip_install_commands("Run pip install foo==1.2.") == [
        "pip install foo==1.2"
    ]
    assert batch._pip_install_commands(
        "First line\nInstall: pip install foo[extra]>=1.2 bar~=2.0!\nDone"
    ) == ["pip install foo[extra]>=1.2 bar~=2.0"]


def test_pip_install_scope_isolates_protected_texts() -> None:
    texts = [
        "Install it with: pip install bleak",
        "A bleak outlook should remain translatable.",
        "Then run pip install PySide6.",
        "Ordinary prose",
    ]

    assert batch._scope_pip_install_groups(list(range(len(texts))), texts) == [
        [1, 3],
        [0],
        [2],
    ]


def test_translate_lang_sleeps_between_scoped_provider_calls(
    tmp_path: Path, monkeypatch
) -> None:
    texts = [
        "A bleak outlook should remain translatable.",
        "Install it with: pip install bleak",
        "Then run pip install PySide6.",
    ]
    job_dir = tmp_path / "ja"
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

    provider_calls = []

    def fake_run_tool(payload):
        provider_calls.append(payload["texts"])
        return json.dumps({"ok": True, "translated": payload["texts"]})

    sleep_calls = []
    monkeypatch.setattr(batch, "_import_translate_run_tool", lambda: fake_run_tool)
    monkeypatch.setattr(batch.time, "sleep", sleep_calls.append)

    batch.translate_lang(
        "ja",
        tmp_path,
        source_lang="en",
        provider="google",
        max_chars=8000,
        max_items=40,
        sleep_s=0.25,
    )

    assert provider_calls == [
        [texts[0]],
        [texts[1]],
        [texts[2]],
    ]
    assert sleep_calls == [0.25, 0.25]


def test_provider_overload_status_matches_structured_statuses() -> None:
    assert batch._provider_overload_status("provider returned 529 overloaded") == "529"
    assert batch._provider_overload_status("HTTP 429 Too Many Requests") == "429"
    assert batch._provider_overload_status("status_code=529") == "529"
    assert (
        batch._provider_overload_status(
            "translate error: Translation request failed: HTTP Error 429: Too Many Requests"
        )
        == "429"
    )


def test_provider_overload_status_matches_deepl_text_only_overload() -> None:
    assert (
        batch._provider_overload_status(
            "translate error: Translation request failed: Too many requests"
        )
        == "429"
    )


def test_provider_overload_status_ignores_unrelated_counts() -> None:
    assert (
        batch._provider_overload_status("bad translated length (got 529, expected 7)")
        is None
    )
    assert batch._provider_overload_status("processed 429 items") is None


def test_translate_lang_spaces_every_recursive_fallback_call(
    tmp_path: Path, monkeypatch
) -> None:
    texts = ["first", "second"]
    job_dir = tmp_path / "ja"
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

    provider_calls = []

    def fake_run_tool(payload):
        provider_calls.append(list(payload["texts"]))
        if len(payload["texts"]) > 1:
            raise RuntimeError("temporary provider error")
        return json.dumps({"ok": True, "translated": payload["texts"]})

    sleep_calls = []
    monkeypatch.setattr(batch, "_import_translate_run_tool", lambda: fake_run_tool)
    monkeypatch.setattr(batch.time, "sleep", sleep_calls.append)

    batch.translate_lang(
        "ja",
        tmp_path,
        source_lang="en",
        provider="google",
        max_chars=8000,
        max_items=40,
        sleep_s=2.0,
    )

    assert provider_calls == [texts, [texts[0]], [texts[1]]]
    assert sleep_calls == [2.0, 2.0]


def test_translate_lang_retries_529_with_backoff(tmp_path: Path, monkeypatch) -> None:
    texts = ["Translate this prompt."]
    job_dir = tmp_path / "ja"
    job_dir.mkdir()
    (job_dir / "values_en.json").write_text(
        json.dumps(texts, ensure_ascii=False),
        encoding="utf-8",
    )
    (job_dir / "manifest.json").write_text(
        json.dumps(
            {"items": [{"id": 0, "tool": "sample", "key": "prompt", "text": texts[0]}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    attempts = 0

    def fake_run_tool(payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("provider returned 529 overloaded")
        return json.dumps({"ok": True, "translated": payload["texts"]})

    sleep_calls = []
    monkeypatch.setattr(batch, "_import_translate_run_tool", lambda: fake_run_tool)
    monkeypatch.setattr(batch.time, "sleep", sleep_calls.append)

    batch.translate_lang(
        "ja",
        tmp_path,
        source_lang="en",
        provider="google",
        max_chars=8000,
        max_items=40,
        sleep_s=2.0,
    )

    assert attempts == 2
    assert sleep_calls == [15.0]


def test_translate_lang_honors_sleep_during_deep_single_item_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    texts = [f"text-{index}" for index in range(512)]
    job_dir = tmp_path / "ja"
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
        if len(payload["texts"]) > 1:
            raise RuntimeError("temporary provider error")
        return json.dumps({"ok": True, "translated": payload["texts"]})

    sleep_calls = []
    monkeypatch.setattr(batch, "_import_translate_run_tool", lambda: fake_run_tool)
    monkeypatch.setattr(batch.time, "sleep", sleep_calls.append)

    batch.translate_lang(
        "ja",
        tmp_path,
        source_lang="en",
        provider="google",
        max_chars=1_000_000,
        max_items=1000,
        sleep_s=2.0,
    )

    assert sleep_calls
    assert set(sleep_calls) == {2.0}


def test_parser_defaults_to_safe_translation_spacing() -> None:
    args = batch.build_parser().parse_args(["status"])

    assert args.sleep == 2.0


def test_non_search_term_lists_still_require_matching_length() -> None:
    assert batch._is_missing_or_stale(
        ["one", "two"],
        ["一"],
        key="choices",
        force=False,
        skip_same_as_en=False,
    )
    assert not batch._is_missing_or_stale(
        ["current location", "gps coordinates"],
        ["現在地"],
        key="x_search_terms",
        force=False,
        skip_same_as_en=False,
    )


def test_mutating_commands_still_require_langs(tmp_path: Path, capsys) -> None:
    rc = batch.main(
        [
            "extract",
            "--tools-dir",
            str(tmp_path / "tools"),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 2
    assert "error: --langs is required" in captured.err


def test_status_reads_named_python_default(tmp_path: Path, capsys) -> None:
    tools_dir = tmp_path / "tools"
    source = tools_dir / "sample_tool.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        'SEARCH_TERMS = ["current location", "gps coordinates"]\n'
        '_("x_search_terms", default=SEARCH_TERMS)\n',
        encoding="utf-8",
    )
    _write_catalog(
        tools_dir / "sample_tool.json",
        {"ja": {"x_search_terms": ["現在地", "位置情報"]}},
    )

    rc = batch.main(
        [
            "status",
            "--langs",
            "ja",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    output = capsys.readouterr().out
    assert rc == 0
    assert "review_candidates: 0" in output


def test_english_cannot_be_used_as_json_target(tmp_path: Path, capsys) -> None:
    rc = batch.main(
        [
            "status",
            "--langs",
            "en",
            "--tools-dir",
            str(tmp_path / "tools"),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 2
    assert "cannot be a JSON target locale" in captured.err


def test_english_source_follows_delegated_catalog_binding(tmp_path: Path) -> None:
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    (tools_dir / "sample_tool.py").write_text(
        "from .sample_impl import runner\n"
        '_("facade.description", default="Facade")\n',
        encoding="utf-8",
    )
    impl_dir = tools_dir / "sample_impl"
    impl_dir.mkdir()
    (impl_dir / "runner.py").write_text(
        "from pathlib import Path\n"
        "_ = make_tool_translator(\n"
        '    Path(__file__).resolve().parent.parent / "sample_tool.py"\n'
        ")\n"
        '_("tool.description", default="Hello")\n',
        encoding="utf-8",
    )

    source = batch._english_source(tools_dir / "sample_tool.json")

    assert source == {
        "facade.description": "Facade",
        "tool.description": "Hello",
    }


def test_non_english_source_language_is_rejected(tmp_path: Path, capsys) -> None:
    rc = batch.main(
        [
            "status",
            "--source-lang",
            "ja",
            "--tools-dir",
            str(tmp_path / "tools"),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 2
    assert "--source-lang must be en" in captured.err


def test_placeholder_qc_supports_brace_conversion_and_format_spec() -> None:
    assert batch._placeholders(
        "Value={name!r} amount={amount:.2f} count=%(count)03d"
    ) == {"name", "amount", "count"}


def test_placeholder_qc_ignores_numeric_braces_used_as_literal_aliases() -> None:
    assert batch._placeholders("Aliases @A{0} through @A{9}") == set()


def test_tool_label_supports_arbitrary_catalog_names() -> None:
    assert batch._tool_label(Path("safe_exec_ops.json")) == "safe_exec_ops"
    assert batch._tool_label(Path("vision_openai.json")) == "vision_openai"
    assert batch._tool_label(Path("sample_tool.json")) == "sample"


def test_status_require_complete_counts_absent_locale_blocks(
    tmp_path: Path, capsys
) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    _write_catalog(
        tools_dir / "sample_tool.json",
        {"ja": {"tool.description": "こんにちは"}},
    )

    rc = batch.main(
        [
            "status",
            "--require-complete",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 1
    assert f"missing_units: {len(batch.SUPPORTED_TARGET_LOCALES) - 1}" in captured.out
    assert "missing_by_tool:" in captured.out
    assert f"sample{(40 - len('sample')) * ' '}" in captured.out
    assert "tool i18n catalogs are incomplete" in captured.err


def test_status_require_complete_succeeds_for_complete_catalog(
    tmp_path: Path, capsys
) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    catalog = {
        lang: {"tool.description": f"{lang} translation"}
        for lang in batch.SUPPORTED_TARGET_LOCALES
    }
    _write_catalog(tools_dir / "sample_tool.json", catalog)

    rc = batch.main(
        [
            "status",
            "--require-complete",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 0
    assert "missing_units: 0" in captured.out
    assert captured.err == ""


def test_intentional_english_debug_value_is_scoped_to_pybitchat() -> None:
    value = "[bitchat] [debug] HS skip rs=%(rs)s attempts=%(a)d"

    assert batch._is_missing_or_stale(
        value,
        value,
        key="bitchat.debug_hs_skip",
        force=False,
        skip_same_as_en=True,
    )
    assert batch._is_intentional_english_tool_key(
        "pybitchat_shared", "bitchat.debug_hs_skip"
    )
    assert not batch._is_intentional_english_tool_key(
        "other_tool", "bitchat.debug_hs_skip"
    )


def test_status_can_report_same_as_english_keys(tmp_path: Path, capsys) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    _write_catalog(
        tools_dir / "sample_tool.json",
        {"ja": {"tool.description": "Hello"}},
    )

    rc = batch.main(
        [
            "status",
            "--langs",
            "ja",
            "--show-same-as-english-keys",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 0
    assert "same_as_english_by_tool_key:" in captured.out
    assert "tool.description" in captured.out


def test_status_can_report_same_as_english_units(tmp_path: Path, capsys) -> None:
    tools_dir = tmp_path / "tools"
    _write_source(
        tools_dir / "sample_tool.py",
        {"tool.description": "Hello"},
    )
    _write_catalog(
        tools_dir / "sample_tool.json",
        {"ja": {"tool.description": "Hello"}},
    )

    rc = batch.main(
        [
            "status",
            "--langs",
            "ja",
            "--show-same-as-english-units",
            "--tools-dir",
            str(tools_dir),
            "--tmp-dir",
            str(tmp_path / "tmp"),
        ]
    )

    captured = capsys.readouterr()
    assert rc == 0
    assert "same_as_english_units:" in captured.out
    assert "sample" in captured.out
    assert "ja" in captured.out
    assert "tool.description" in captured.out


def test_placeholder_only_passthrough_key_is_scoped_to_skill_history() -> None:
    value = "{message}"

    assert batch._is_missing_or_stale(
        value,
        value,
        key="skill.ok",
        force=False,
        skip_same_as_en=True,
    )
    assert batch._is_intentional_english_tool_key("skill_history", "skill.ok")
    assert not batch._is_intentional_english_tool_key("other_tool", "skill.ok")


def test_intentional_english_tool_key_is_limited_to_invariant_text() -> None:
    assert batch._is_intentional_english_tool_key(
        "ucp_checkout", "param.mode.description"
    )
    assert batch._is_intentional_english_tool_key("diff_files", "label.text_input")
    assert batch._is_intentional_english_tool_key(
        "pybitchat_shared", "bitchat.debug_hs_skip"
    )

    assert batch._is_intentional_english_tool_key("create_tool", "cmd.help")
    assert batch._is_intentional_english_tool_key("human_ask", "ui.footer")
    assert batch._is_intentional_english_tool_key("safe_exec_ops", "ui.fallback_prompt")
    assert batch._is_intentional_english_tool_key("safe_exec_ops", "ui.confirm.footer")
    assert batch._is_intentional_english_tool_key("safe_file_ops", "ui.confirm.footer")
    assert batch._is_intentional_english_tool_key(
        "pybitchat_subscribe", "cmd.node_started_nostr_failed"
    )
    assert not batch._is_intentional_english_tool_key("mdformat", "label.timeout")
    assert not batch._is_intentional_english_tool_key("search_files", "out.file")
    assert not batch._is_intentional_english_tool_key(
        "discord_channel", "param.message.description"
    )
    assert not batch._is_intentional_english_tool_key(
        "bluesky", "param.action.description"
    )
    assert not batch._is_intentional_english_tool_key("sub_agent", "status.error")


def test_exception_labels_remain_review_candidates() -> None:
    assert not batch._is_intentional_english_tool_key("a2a_poll", "err.exception")
    assert not batch._is_intentional_english_tool_key("bash_exec", "err.exception")
    assert not batch._is_intentional_english_tool_key("teams_webhook", "err.exception")
    assert not batch._is_intentional_english_tool_key(
        "unreviewed_tool", "err.exception"
    )


def test_collect_units_skips_only_tool_scoped_intentional_english(
    tmp_path: Path,
) -> None:
    tools = tmp_path / "tools"
    value = "[bitchat] [debug] HS skip rs=%(rs)s attempts=%(a)d"
    _write_source(
        tools / "pybitchat_shared.py",
        {"bitchat.debug_hs_skip": value},
    )
    _write_catalog(
        tools / "pybitchat_shared.json",
        {"ja": {"bitchat.debug_hs_skip": value}},
    )
    _write_source(
        tools / "other_tool.py",
        {"bitchat.debug_hs_skip": value},
    )
    _write_catalog(
        tools / "other_tool.json",
        {"ja": {"bitchat.debug_hs_skip": value}},
    )

    units = batch.collect_units(
        [tools / "pybitchat_shared.json", tools / "other_tool.json"],
        ["ja"],
        force=False,
        skip_same_as_en=True,
        only_missing=True,
    )

    assert [(unit.tool, unit.key) for unit in units] == [
        ("other", "bitchat.debug_hs_skip")
    ]


def test_discord_catalog_preserves_action_literals_and_safety_note() -> None:
    catalog_path = (
        Path(__file__).parents[1]
        / "src"
        / "uagent"
        / "tools"
        / "discord_channel_tool.json"
    )
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    action_literal = "send / send_and_wait / history."

    for lang, block in catalog.items():
        action_description = block["param.action.description"]
        assert action_literal in action_description, lang
        warning = action_description.split(action_literal, 1)[1].strip()
        assert len(warning) >= 20, lang

    assert catalog["es"]["param.message.description"] == "Mensaje."
    assert catalog["ru"]["param.message.description"] == "Сообщение."
    assert catalog["hi"]["param.message.description"] == "संदेश।"
    assert catalog["ar"]["param.message.description"] == "رسالة."
    assert catalog["uk"]["param.message.description"] == "Повідомлення."
    assert catalog["th"]["param.message.description"] == "ข้อความ"
    assert catalog["bn"]["param.message.description"] == "বার্তা।"
    assert catalog["bn"]["err.missing_action"] == "অনুপস্থিত 'action'।"
    assert (
        catalog["fr"]["param.exclude_bots.description"]
        == "Lors de l'attente, ignorez les messages des bots."
    )
    assert catalog["sw"]["err.missing_channel_id"] == "'channel_id' haipo."
    assert catalog["mn"]["err.missing_channel_id"] == '"channel_id" дутуу байна.'
    assert (
        catalog["pt"]["err.message_too_long"]
        == "O conteúdo da mensagem do Discord deve ter 2000 caracteres ou menos."
    )
    assert (
        catalog["pt_BR"]["err.message_too_long"]
        == "O conteúdo da mensagem do Discord deve ter 2.000 caracteres ou menos."
    )


def test_confirm_command_footer_is_invariant() -> None:
    tools_dir = Path(__file__).parents[1] / "src" / "uagent" / "tools"

    for filename in ("safe_exec_ops.json", "safe_file_ops.json"):
        catalog = json.loads((tools_dir / filename).read_text(encoding="utf-8"))
        for lang, block in catalog.items():
            assert block["ui.confirm.footer"] == "=== /confirm ===\n", (
                filename,
                lang,
            )
            howto = block["ui.confirm.howto"]
            assert "y=" in howto, (filename, lang, howto)
            assert "c=" in howto, (filename, lang, howto)
            if filename == "safe_exec_ops.json":
                assert block["ui.fallback_prompt"] == " [y/c/N]: ", (
                    filename,
                    lang,
                )


def test_pybitchat_nostr_status_format_is_invariant() -> None:
    catalog_path = (
        Path(__file__).parents[1]
        / "src"
        / "uagent"
        / "tools"
        / "pybitchat_subscribe_tool.json"
    )
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))

    for lang, block in catalog.items():
        assert block["cmd.node_started_nostr_failed"] == "  nostr: %(state)s", lang
        assert block["cmd.status_nostr_stopped"] == "  nostr: %(state)s", lang
