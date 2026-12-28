"""Every shipped language translates the policy and pairing messages."""

from __future__ import annotations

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
HOST_MESSAGES = (
    "The enterprise policy denies the credential %(name)s.",
    "The credential %(name)s is refused because the enterprise policy cannot be read.",
    "The policy file set in UAGENT_POLICY_FILE does not exist: %(path)s. "
    "Tool calls and provider API keys are refused until it is restored. "
    "To run without rules, create it with the content {}.",
    "Pairing export failed: %(error)s",
    "Private pairing file created: %(path)s",
    "It contains secrets. Transfer securely and delete after Admin import.",
    "export UAG Admin pairing file",
    "optional remote Supervisor HTTPS URL for automatic Admin registration",
    "let UAG Admin read the enterprise policy (kept for later exports)",
    "UAG workdir containing .env/.env.sec",
    "explicitly replace existing pairing credentials",
)
SOURCES = "".join(
    re.sub(r'"\s+"', "", (ROOT / name).read_text(encoding="utf-8"))
    for name in (
        "admin_pairing.py",
        "auth/provider_credentials.py",
        "runtime/runtime_env.py",
    )
)


@pytest.mark.parametrize("locale", LOCALES)
def test_host_messages_are_translated(locale) -> None:
    catalog = gettext.translation("uag", ROOT / "locales", languages=[locale])
    for message in HOST_MESSAGES:
        assert message in SOURCES
        translated = catalog.gettext(message)
        assert translated != message
        values = {"name": "provider/openai", "path": "/p.yaml", "error": "ValueError"}
        shown = translated % values
        for key, value in values.items():
            assert (value in shown) == (f"%({key})s" in message)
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
