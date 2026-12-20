"""Regression checks for the Web human_ask choice buttons.

The server broadcasts ``choices`` (plain label strings) with every
human_ask payload, and resolves a numeric reply by 1-based position
(and an exact label back to that choice), but the frontend used to
drop the field, so the user could only answer by typing the label
or its number. These checks pin the wiring from the WS handler
through the store to the modal buttons.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_store_carries_choices_into_human_ask_state() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")

    assert "choices: []" in source
    assert "choices: Array.isArray(data.choices) ? data.choices : []" in source
    # sendHumanAskResponse resets the state, choices included.
    assert (
        "_state.humanAskState = { visible: false, message: '', "
        "isPassword: false, choices: [], resolve: null };" in source
    )


def test_app_passes_choices_to_human_ask() -> None:
    source = _read("frontend/src/App.svelte")

    assert "choices={humanAskState.choices}" in source


def test_human_ask_renders_choice_buttons() -> None:
    source = _read("frontend/src/lib/components/HumanAsk.svelte")

    assert "choices = []" in source
    assert "{#if choices.length}" in source
    assert "{#each choices as choice, index}" in source
    # Clicking a button submits its 1-based position immediately, not
    # the label: a numeric label (e.g. "2" in ["2", "4", "8"]) would
    # otherwise be read by the server as a different position.
    assert "onclick={() => choose(index)}" in source
    assert "if (onSubmit) onSubmit(String(index + 1));" in source
    # Free text, Enter-to-submit and Skip stay available.
    assert "bind:value={reply}" in source
    assert "onclick={skip}" in source


def test_shipped_bundle_contains_choice_wiring() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "Array.isArray(" in bundle
    assert ".choices)" in bundle
    assert "choices:[]" in bundle
