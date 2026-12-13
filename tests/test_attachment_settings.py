"""Configurable attachment limits (runtime/attachment_settings.py)."""

from __future__ import annotations

import argparse

import pytest

from uagent.runtime import attachment_settings as st

_ENVS = (
    st.ENV_MAX_COUNT,
    st.ENV_MAX_TOTAL_BYTES,
    st.ENV_INLINE_MAX_CHARS,
    st.ENV_NATIVE,
    st.ENV_NATIVE_MAX_BYTES,
    st.ENV_NATIVE_MAX_PAGES,
    st.ENV_TRANSCRIBE_MAX_BYTES,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    # setenv first so monkeypatch records the original state (absent or
    # not) and restores it after the test, including values exported by
    # apply_attachment_arguments through os.environ.
    for name in _ENVS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_defaults_match_the_previous_constants():
    settings = st.attachment_settings()

    assert settings == st.AttachmentSettings(
        max_count=8,
        max_total_bytes=10 * 1024 * 1024,
        inline_max_chars=100_000,
        native="auto",
        native_max_bytes=0,
        native_max_pages=0,
    )


def test_environment_values_are_read(monkeypatch):
    monkeypatch.setenv(st.ENV_MAX_COUNT, "3")
    monkeypatch.setenv(st.ENV_MAX_TOTAL_BYTES, "1_000")
    monkeypatch.setenv(st.ENV_INLINE_MAX_CHARS, "0")
    monkeypatch.setenv(st.ENV_NATIVE, "OFF")
    monkeypatch.setenv(st.ENV_NATIVE_MAX_BYTES, "500")
    monkeypatch.setenv(st.ENV_NATIVE_MAX_PAGES, "600")

    assert st.attachment_settings() == st.AttachmentSettings(
        max_count=3,
        max_total_bytes=1000,
        inline_max_chars=0,
        native="off",
        native_max_bytes=500,
        native_max_pages=600,
    )


@pytest.mark.parametrize(
    "name,value",
    [
        (st.ENV_MAX_COUNT, "0"),
        (st.ENV_MAX_COUNT, "many"),
        (st.ENV_MAX_TOTAL_BYTES, "-1"),
        (st.ENV_INLINE_MAX_CHARS, "x"),
        (st.ENV_NATIVE, "sometimes"),
        (st.ENV_NATIVE_MAX_BYTES, str(2 * 1024 * 1024 * 1024)),
        (st.ENV_NATIVE_MAX_PAGES, "-1"),
        (st.ENV_NATIVE_MAX_PAGES, "lots"),
    ],
)
def test_an_invalid_environment_value_falls_back_to_the_default(
    monkeypatch, name, value
):
    monkeypatch.setenv(name, value)

    assert st.attachment_settings() == st.AttachmentSettings()


def _parser():
    parser = argparse.ArgumentParser()
    st.add_attachment_arguments(parser)
    return parser


def test_options_override_the_environment(monkeypatch):
    monkeypatch.setenv(st.ENV_MAX_COUNT, "3")
    args = _parser().parse_args(
        [
            "--attachment-max-count",
            "5",
            "--attachment-max-total-bytes",
            "2048",
            "--attachment-inline-max-chars",
            "10",
            "--attachment-native",
            "off",
            "--attachment-native-max-bytes",
            "100",
            "--attachment-native-max-pages",
            "300",
        ]
    )

    st.apply_attachment_arguments(args)

    assert st.attachment_settings() == st.AttachmentSettings(
        max_count=5,
        max_total_bytes=2048,
        inline_max_chars=10,
        native="off",
        native_max_bytes=100,
        native_max_pages=300,
    )


def test_options_not_given_leave_the_environment_alone(monkeypatch):
    monkeypatch.setenv(st.ENV_MAX_COUNT, "3")

    st.apply_attachment_arguments(_parser().parse_args([]))

    assert st.attachment_settings().max_count == 3


@pytest.mark.parametrize(
    "argv",
    [
        ["--attachment-max-count", "0"],
        ["--attachment-max-count", "x"],
        ["--attachment-native", "maybe"],
        ["--attachment-inline-max-chars", "-5"],
    ],
)
def test_out_of_range_options_are_rejected(argv):
    with pytest.raises(SystemExit):
        _parser().parse_args(argv)


def test_apply_accepts_a_dict(monkeypatch):
    st.apply_attachment_arguments({"attachment_native": "off"})

    assert st.attachment_settings().native == "off"


def test_the_cli_parser_takes_the_options(monkeypatch):
    from uagent import util_common

    monkeypatch.setattr("sys.argv", ["uag", "--attachment-native", "off", "notes.txt"])

    parsed, unknown = util_common.parse_startup_args()

    assert parsed["attachment_native"] == "off"
    # Not mistaken for the initial file argument.
    assert unknown == ["notes.txt"]


def test_an_option_applied_before_dotenv_wins_and_survives_reloads(
    monkeypatch, tmp_path
):
    pytest.importorskip("dotenv")
    from uagent.runtime import runtime_init

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("UAGENT_ATTACHMENT_NATIVE=auto\n")
    monkeypatch.setattr(runtime_init, "_STARTUP_UAGENT_ENV_SNAPSHOT", None)

    st.apply_attachment_arguments({"attachment_native": "off"})
    runtime_init.load_dotenv_custom()
    runtime_init.load_dotenv_custom()

    assert st.attachment_settings().native == "off"


def test_the_transcription_size_cap(monkeypatch):
    assert st.attachment_settings().transcribe_max_bytes == 25 * 1024 * 1024

    args = _parser().parse_args(["--attachment-transcribe-max-bytes", "1000"])
    st.apply_attachment_arguments(args)

    assert st.attachment_settings().transcribe_max_bytes == 1000
    with pytest.raises(SystemExit):
        _parser().parse_args(["--attachment-transcribe-max-bytes", "0"])
