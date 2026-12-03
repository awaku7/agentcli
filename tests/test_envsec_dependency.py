from __future__ import annotations

from pathlib import Path

from uagent.runtime import runtime_env


def test_runtime_envsec_uses_external_uag_envsec(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")

    sec_path = runtime_env.save_uagent_envsec(
        env={"UAGENT_TEST_SECRET": "dependency-backed"}
    )

    assert sec_path == tmp_path / ".env.sec"
    encrypted = sec_path.read_text(encoding="utf-8").strip()
    # The wire format is owned by the external dependency and may be versioned.
    assert "dependency-backed" not in encrypted
    assert runtime_env._read_envsec_plaintext(sec_path) == (
        "UAGENT_TEST_SECRET=dependency-backed\n"
    )


def test_save_uagent_envsec_writes_values_only_format(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")

    secret = "dependency-backed"
    sec_path = runtime_env.save_uagent_envsec(env={"UAGENT_TEST_SECRET": secret})

    encrypted = sec_path.read_text(encoding="utf-8")
    assert encrypted.startswith("# uag-envsec:values-only:v1;format=1\n")
    assert "UAGENT_TEST_SECRET" in encrypted
    assert secret not in encrypted
    assert runtime_env._read_envsec_plaintext(sec_path) == (
        "UAGENT_TEST_SECRET" + "=" + secret + "\n"
    )


def test_session_secret_is_not_saved_or_compared(tmp_path: Path, monkeypatch) -> None:
    # UAGENT_SESSION_SECRET is minted fresh on every launch; persisting it
    # or counting it in the sync comparison makes the startup prompt
    # reappear forever, because the next launch's secret always differs.
    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")

    sec_path = runtime_env.save_uagent_envsec(
        env={
            "UAGENT_KEEP": "1",
            "UAGENT_SESSION_SECRET": "launch-one",
            "UAGENT_EMBEDDED": "1",
            "UAGENT_A2A_PORT": "8765",
        }
    )
    assert runtime_env._read_envsec_plaintext(sec_path) == "UAGENT_KEEP=1\n"

    before = sec_path.read_bytes()
    offered = runtime_env._maybe_offer_envsec_sync(
        env_snapshot={
            "UAGENT_KEEP": "1",
            "UAGENT_SESSION_SECRET": "launch-two",
            "UAGENT_EMBEDDED": "1",
            "UAGENT_A2A_PORT": "9999",
        },
    )
    assert offered is False
    assert sec_path.read_bytes() == before


def test_sync_update_preserves_stored_runtime_only_keys(
    tmp_path: Path, monkeypatch
) -> None:
    # A runtime-only key the user already persisted (here: session store
    # disabled) must survive a sync rewrite triggered by another key.
    from uag_envsec import ensure_key_file

    from uagent.envsec_util import encrypt_env_document

    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")
    ensure_key_file()

    sec_path = tmp_path / ".env.sec"
    sec_path.write_text(
        encrypt_env_document("UAGENT_KEEP=1\nUAGENT_SESSION_STORE=0\n"),
        encoding="utf-8",
    )

    offered = runtime_env._maybe_offer_envsec_sync(
        env_snapshot={"UAGENT_KEEP": "2"},
    )
    assert offered is True
    assert runtime_env._read_envsec_plaintext(sec_path) == (
        "UAGENT_KEEP=2\nUAGENT_SESSION_STORE=0\n"
    )


def test_save_preserves_stored_runtime_only_keys(tmp_path: Path, monkeypatch) -> None:
    # :env save replaces the file with the current values, but a
    # runtime-only key already stored in .env.sec must survive, and the
    # live environment's transient value must not overwrite it.
    from uag_envsec import ensure_key_file

    from uagent.envsec_util import encrypt_env_document

    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")
    ensure_key_file()

    sec_path = tmp_path / ".env.sec"
    sec_path.write_text(
        encrypt_env_document("UAGENT_KEEP=1\nUAGENT_SESSION_STORE=0\n"),
        encoding="utf-8",
    )

    runtime_env.save_uagent_envsec(
        env={"UAGENT_KEEP": "2", "UAGENT_SESSION_STORE": "1"}
    )
    assert runtime_env._read_envsec_plaintext(sec_path) == (
        "UAGENT_KEEP=2\nUAGENT_SESSION_STORE=0\n"
    )


def test_save_preserves_single_quoted_stored_path(tmp_path: Path, monkeypatch) -> None:
    # A hand-written .env.sec may single-quote values; startup loads
    # them with dotenv semantics, so a save must recover the bare value
    # instead of re-wrapping the quotes into the path itself.
    from uag_envsec import ensure_key_file

    from uagent.envsec_util import encrypt_env_document

    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")
    ensure_key_file()

    sec_path = tmp_path / ".env.sec"
    sec_path.write_text(
        encrypt_env_document("UAGENT_SESSION_STORE_PATH='/tmp/my sessions.sqlite3'\n"),
        encoding="utf-8",
    )

    runtime_env.save_uagent_envsec(env={"UAGENT_KEEP": "1"})
    parsed = runtime_env._parse_uagent_env_text(
        runtime_env._read_envsec_plaintext(sec_path)
    )
    assert parsed["UAGENT_SESSION_STORE_PATH"] == "/tmp/my sessions.sqlite3"


def test_encrypt_env_document_falls_back_for_trailing_backslash(
    tmp_path: Path, monkeypatch
) -> None:
    from uag_envsec import decrypt_text, ensure_key_file

    from uagent.envsec_util import encrypt_env_document

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")
    ensure_key_file()

    document = "UAGENT_WORKDIR=C:\\work\\\n"
    encrypted = encrypt_env_document(document)

    assert not encrypted.startswith("# uag-envsec:values-only:")
    assert decrypt_text(encrypted.strip()) == document


def test_describe_error_names_type_for_empty_message() -> None:
    from cryptography.exceptions import InvalidTag

    from uagent.runtime.runtime_env import describe_error

    assert describe_error(InvalidTag()) == "InvalidTag"
    assert describe_error(ValueError("boom")) == "ValueError: boom"


def test_startup_decrypt_warning_names_error_type(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from uag_envsec import encrypt_env_values, ensure_key_file

    from uagent.runtime.runtime_init import load_dotenv_custom

    home_a = tmp_path / "home_a"
    home_b = tmp_path / "home_b"
    workdir = tmp_path / "work"
    for d in (home_a, home_b, workdir):
        d.mkdir()
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")

    name = "UAGENT_" + "PROVIDER"
    doc = f"{name}=openai\n"
    monkeypatch.setattr(Path, "home", lambda: home_a)
    ensure_key_file()
    (workdir / ".env.sec").write_text(
        encrypt_env_values(doc), encoding="utf-8", newline="\n"
    )

    # A different key at the default location: decryption must fail, and
    # the warning must name the exception type (InvalidTag's message is
    # empty, so printing the exception alone would show a blank reason).
    monkeypatch.setattr(Path, "home", lambda: home_b)
    ensure_key_file()
    monkeypatch.chdir(workdir)
    load_dotenv_custom()
    err = capsys.readouterr().err
    assert "Failed to decrypt .env.sec: InvalidTag" in err


def test_sync_updates_mismatch_without_prompting(tmp_path: Path, monkeypatch) -> None:
    # Startup never asks about .env.sec anymore: a mismatch is updated
    # with the current values, exactly as answering "y" used to do.
    from uag_envsec import ensure_key_file

    from uagent.envsec_util import encrypt_env_document

    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")
    ensure_key_file()

    def _no_input(*args, **kwargs):
        raise AssertionError("startup must not prompt for .env.sec sync")

    monkeypatch.setattr("builtins.input", _no_input)

    sec_path = tmp_path / ".env.sec"
    sec_path.write_text(encrypt_env_document("UAGENT_KEEP=1\n"), encoding="utf-8")

    offered = runtime_env._maybe_offer_envsec_sync(
        env_snapshot={"UAGENT_KEEP": "2"},
    )
    assert offered is True
    assert runtime_env._read_envsec_plaintext(sec_path) == "UAGENT_KEEP=2\n"


def test_sync_creates_missing_envsec_without_prompting(
    tmp_path: Path, monkeypatch
) -> None:
    # A missing .env.sec is created from the current values without
    # asking (the old CLI prompt's "y").
    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")

    def _no_input(*args, **kwargs):
        raise AssertionError("startup must not prompt for .env.sec sync")

    monkeypatch.setattr("builtins.input", _no_input)

    offered = runtime_env._maybe_offer_envsec_sync(
        env_snapshot={"UAGENT_KEEP": "1"},
    )
    assert offered is True
    sec_path = tmp_path / ".env.sec"
    assert runtime_env._read_envsec_plaintext(sec_path) == "UAGENT_KEEP=1\n"


def test_sync_result_line_goes_through_sys_stderr(tmp_path: Path, monkeypatch) -> None:
    # The CLI's startup output capture wraps sys.stderr, and only what
    # passes through it is seeded into the console view. The sync's
    # result lines must not bypass it via sys.__stderr__.
    import io
    import sys

    from uag_envsec import ensure_key_file

    from uagent.envsec_util import encrypt_env_document

    monkeypatch.setattr(runtime_env, "get_startup_workdir", lambda: tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_ENVSEC_KEY_BACKEND", "file")
    ensure_key_file()

    captured = io.StringIO()
    bypassed = io.StringIO()
    monkeypatch.setattr(sys, "stderr", captured)
    monkeypatch.setattr(sys, "__stderr__", bypassed)

    sec_path = tmp_path / ".env.sec"
    sec_path.write_text(encrypt_env_document("UAGENT_KEEP=1\n"), encoding="utf-8")

    offered = runtime_env._maybe_offer_envsec_sync(
        env_snapshot={"UAGENT_KEEP": "2"},
    )
    assert offered is True
    assert "Updated .env.sec" in captured.getvalue()
    assert "Updated .env.sec" not in bypassed.getvalue()
