from __future__ import annotations

from pathlib import Path

import pytest

from uagent import setup_cli

SECRET = "sk-must-not-leak"


@pytest.fixture
def wizard(monkeypatch, tmp_path):
    """Run the whole wizard for OpenAI, accepting its defaults."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(setup_cli, "_detect_env_vars", dict)
    monkeypatch.setattr(setup_cli, "ensure_key_file", lambda: None)
    # Reversible stand-ins, so the tests need neither a keyring nor a key.
    monkeypatch.setattr(setup_cli, "encrypt_env_document", lambda text: text[::-1])
    monkeypatch.setattr(setup_cli, "decrypt_text", lambda text: text[::-1])
    monkeypatch.setattr(
        setup_cli, "_ask_decision_provider", lambda st, **kwargs: "__ok__"
    )

    def run(outputs=("env",)) -> int:
        titles: list[str] = []

        def menu(title, options, default_index=1, allow_back=False):
            titles.append(title)
            assert len(titles) < 60, "the wizard is looping"
            if title == setup_cli._("Generate files with this configuration?"):
                return "1"
            if title == setup_cli._("Select provider"):
                return str([p for p, _label in setup_cli.PROVIDERS].index("openai") + 1)
            return str(default_index)

        def text(label, default="", required=False, allow_back=True):
            if label == setup_cli._("OpenAI API key"):
                return "ok", default or SECRET
            return "ok", default

        monkeypatch.setattr(setup_cli, "_menu_choice", menu)
        monkeypatch.setattr(setup_cli, "_ask_text", text)
        monkeypatch.setattr(
            setup_cli, "_ask_outputs", lambda **kwargs: ("ok", set(outputs))
        )
        return setup_cli.main()

    return run


def _files(path: Path) -> list[str]:
    return sorted(p.name for p in path.iterdir())


def test_wizard_saves_only_the_encrypted_file(wizard, tmp_path) -> None:
    assert wizard() == 0

    assert _files(tmp_path) == [".env.sec"]
    saved = (tmp_path / ".env.sec").read_text(encoding="utf-8")
    assert SECRET not in saved
    assert f"UAGENT_OPENAI_API_KEY={SECRET}" in saved[::-1]


def test_wizard_replaces_an_existing_plain_file(wizard, tmp_path) -> None:
    (tmp_path / ".env").write_text(
        "UAGENT_PROVIDER=openai\nUAGENT_OPENAI_API_KEY=sk-from-plain\n",
        encoding="utf-8",
    )

    assert wizard() == 0

    assert _files(tmp_path) == [".env.sec"]
    saved = (tmp_path / ".env.sec").read_text(encoding="utf-8")
    assert "UAGENT_OPENAI_API_KEY=sk-from-plain" in saved[::-1]


def test_failed_encryption_saves_nothing_and_keeps_existing_files(
    monkeypatch, wizard, tmp_path
) -> None:
    def fail(_text):
        raise RuntimeError("no key")

    original = "UAGENT_PROVIDER=openai\n"
    (tmp_path / ".env").write_text(original, encoding="utf-8")
    monkeypatch.setattr(setup_cli, "encrypt_env_document", fail)

    assert wizard(outputs=("env", "sh")) == 1

    assert _files(tmp_path) == [".env"]
    assert (tmp_path / ".env").read_text(encoding="utf-8") == original


def test_existing_encrypted_settings_win_over_plain_ones(wizard, tmp_path) -> None:
    (tmp_path / ".env").write_text("UAGENT_A=plain\nUAGENT_B=plain\n", encoding="utf-8")
    (tmp_path / ".env.sec").write_text("UAGENT_A=secret\n"[::-1], encoding="utf-8")

    assert setup_cli._load_existing_env() == {
        "UAGENT_A": "secret",
        "UAGENT_B": "plain",
    }
