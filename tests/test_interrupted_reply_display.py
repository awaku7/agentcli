"""People read a translated mark on a stopped reply; the model reads the note."""

import pytest

from uagent.i18n import reset_contextvar_locale, set_contextvar_locale
from uagent.runtime.interrupted_reply import (
    INTERRUPTED_REPLY_NOTE,
    mark_interrupted_reply,
)
from uagent.util_mode import extract_last_assistant_text
from uagent.web_impl.rooms import (
    _prepare_display_message,
    _rebuild_history_display_message,
)


@pytest.fixture(params=[("en", "Stopped by user."), ("ja", "ユーザーが停止しました。")])
def mark(request):
    lang, text = request.param
    token = set_contextvar_locale(lang)
    yield f"[{text}]"
    reset_contextvar_locale(token)


@pytest.mark.parametrize(
    "show", [_prepare_display_message, _rebuild_history_display_message]
)
def test_the_browser_shows_the_translated_mark(show, mark) -> None:
    message = {"role": "assistant", "content": mark_interrupted_reply("Half an ans")}

    assert show(message)["content"] == f"Half an ans\n\n{mark}"
    # The history still holds the note for the model.
    assert message["content"].endswith(INTERRUPTED_REPLY_NOTE)


def test_an_automatic_reply_has_the_translated_mark(mark) -> None:
    messages = [{"role": "assistant", "content": mark_interrupted_reply("Half")}]

    assert extract_last_assistant_text(messages) == f"Half\n\n{mark}"


@pytest.mark.parametrize(
    "message",
    [
        {"role": "assistant", "content": "A whole answer"},
        {"role": "assistant", "content": f"{INTERRUPTED_REPLY_NOTE} is the note."},
        {"role": "user", "content": f"What is this? {INTERRUPTED_REPLY_NOTE}"},
    ],
)
def test_other_messages_stay_as_they_are(message) -> None:
    for show in (_prepare_display_message, _rebuild_history_display_message):
        assert show(message)["content"] == message["content"]
