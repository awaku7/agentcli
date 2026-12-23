from __future__ import annotations

import builtins
import io
import os
import sys

import pytest

from uagent.runtime import mxc_backend, sandbox_config


def test_notice_is_shown_only_where_the_sdk_sends_data(monkeypatch):
    monkeypatch.setattr(sandbox_config.sys, "platform", "win32")
    assert "Microsoft" in sandbox_config.sandbox_data_notice()
    for platform in ("linux", "darwin"):
        monkeypatch.setattr(sandbox_config.sys, "platform", platform)
        assert sandbox_config.sandbox_data_notice() == ""


def test_web_console_shows_the_notice_before_asking_to_install(monkeypatch):
    web_init = pytest.importorskip("uagent.web_impl.init")

    # Importing the Web host replaces sys.stderr.
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)

    class _Refused(Exception):
        pass

    class _Parser:
        def error(self, message):
            raise _Refused(message)

    shown_before_question: list[str] = []

    def _answer(_prompt):
        shown_before_question.append(stderr.getvalue())
        return "n"

    monkeypatch.setattr(mxc_backend, "mxc_sdk_is_installed", lambda: False)
    monkeypatch.setattr(sandbox_config, "sandbox_data_notice", lambda: "DATA NOTICE")
    monkeypatch.delitem(os.environ, "UAGENT_NON_INTERACTIVE", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(builtins, "input", _answer)
    with pytest.raises(_Refused):
        web_init._initialize_web_sandbox_on_console(_Parser(), sandbox_mode="mxc")
    assert "DATA NOTICE" in shown_before_question[0]


def test_sdk_version_is_the_same_everywhere():
    import json
    from pathlib import Path

    helper = Path(mxc_backend.__file__).parent / "mxc_node_helper"
    package = json.loads((helper / "package.json").read_text(encoding="utf-8"))
    pinned = package["dependencies"]["@microsoft/mxc-sdk"]
    assert pinned == mxc_backend.SDK_VERSION
    adapter = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")
    assert adapter.count("@microsoft/mxc-sdk@") == adapter.count(
        f"@microsoft/mxc-sdk@{pinned}"
    )
