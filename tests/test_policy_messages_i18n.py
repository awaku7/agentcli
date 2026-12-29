"""Every shipped language translates the policy and pairing messages."""

from __future__ import annotations

import ast
import gettext
import json
import re
from pathlib import Path

import pytest

import uagent
from uagent.tools import enterprise_policy

ROOT = Path(uagent.__file__).parent
LOCALES = sorted(
    path.name
    for path in (ROOT / "locales").iterdir()
    if path.is_dir() and path.name != "en"
)


def _messages(name: str) -> list[str]:
    """Every literal that the module passes to ``_()``."""
    return [
        node.args[0].value
        for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_"
        and isinstance(node.args[0], ast.Constant)
    ]


HOST_MESSAGES = [
    *_messages("admin_pairing.py"),
    *_messages("auth/provider_credentials.py"),
    *(
        message
        for message in _messages("runtime/runtime_env.py")
        if "UAGENT_POLICY_FILE" in message
    ),
]


@pytest.mark.parametrize("locale", LOCALES)
def test_host_messages_are_translated(locale) -> None:
    assert len(HOST_MESSAGES) > 20
    catalog = gettext.translation("uag", ROOT / "locales", languages=[locale])
    for message in HOST_MESSAGES:
        translated = catalog.gettext(message)
        assert translated != message
        fields = {name: f"<{name}>" for name in re.findall(r"%\((\w+)\)s", message)}
        shown = translated % fields if fields else translated
        assert all(value in shown for value in fields.values())
        assert ("{}" in shown) == ("{}" in message)


@pytest.mark.parametrize("locale", LOCALES)
def test_tool_messages_are_translated(monkeypatch, tmp_path, locale) -> None:
    catalog = json.loads(
        (ROOT / "tools/enterprise_policy.json").read_text(encoding="utf-8")
    )[locale]
    monkeypatch.setenv("UAGENT_LANG", locale)
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "missing.yaml"))
    with pytest.raises(ValueError) as missing:
        enterprise_policy.EnterprisePolicy.from_environment()
    assert str(missing.value) == catalog["err.policy_file_missing"]
    with pytest.raises(ValueError) as unsupported:
        enterprise_policy.EnterprisePolicy.from_mapping({"tools": {"shell": "x"}})
    assert str(unsupported.value) == catalog["err.unsupported_policy_action"].format(
        action="x"
    )
