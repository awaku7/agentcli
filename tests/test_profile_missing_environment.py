"""What a log does not show must not enter the profile, nor replace a known value."""

from __future__ import annotations

from uagent.profile_manager import _normalize_profile_snapshot, smart_merge_profiles


def _environment(**values) -> dict:
    return {"environment": values, "preferences": [], "constraints": []}


def test_an_unknown_value_keeps_the_known_one() -> None:
    known = _environment(os="Windows", shell="pwsh")
    merged = smart_merge_profiles(known, _environment(os=None), skip_llm_dedup=True)
    assert merged["environment"] == {"os": "Windows", "shell": "pwsh"}

    merged = smart_merge_profiles(known, _environment(), skip_llm_dedup=True)
    assert merged["environment"] == {"os": "Windows", "shell": "pwsh"}


def test_a_stored_none_text_is_dropped() -> None:
    stored = _environment(os="Windows", shell="None", editor="None")
    assert _normalize_profile_snapshot(stored)["environment"] == {"os": "Windows"}
