"""User messages made of parts survive the session store and a resume."""

from __future__ import annotations

import base64

import pytest

from uagent.runtime import session_command_service
from uagent.runtime.message_text import restore_user_content
from uagent.runtime.session_command_service import SessionCommandService
from uagent.runtime.session_store import SessionStore
from uagent.runtime.structured_compaction import _resolve_source_window

TEXT = {"type": "text", "text": 'it\'s a\n"test" 確認'}
URL = "data:image/png;base64," + base64.b64encode(bytes(range(256)) * 9).decode()
IMAGE = {"type": "image_url", "image_url": {"url": URL}}
RESPONSES_IMAGE = {"type": "input_image", "image_url": URL}


@pytest.fixture
def store(tmp_path):
    db = SessionStore(tmp_path / "sessions.sqlite3")
    yield db
    db.close()


def _save(store, *contents) -> str:
    session = store.create_session(project="p", entry_point="gui")
    for content in contents:
        store.append_message(
            session.session_id,
            "user",
            str(content),
            payload={"role": "user", "content": content},
        )
    return session.session_id


def _contents(messages) -> list:
    return [message["content"] for message in messages if message["role"] == "user"]


def test_the_store_returns_the_original_content(store) -> None:
    images = [TEXT, IMAGE], [TEXT, RESPONSES_IMAGE]
    session_id = _save(store, [TEXT], *images, "plain")
    expected = [TEXT["text"], *images, "plain"]
    assert _contents(store.list_messages(session_id)) == expected
    indexed = store.list_indexed_messages(session_id)
    assert _contents([item["payload"] for item in indexed]) == expected

    # Writing a history back must not change it.
    store.replace_messages(session_id, store.list_messages(session_id))
    assert _contents(store.list_messages(session_id)) == expected


@pytest.mark.parametrize(
    "content",
    [
        "[{'type': broken}]",
        "[{'type': 'tool_use', 'name': 'x'}]",
        "[{'type': 'image_url', 'image_url': {'url': 'https://example.com/a.png'}}]",
        "[{'type': 'text'}]",
    ],
)
def test_other_strings_are_left_alone(content) -> None:
    assert restore_user_content(content) == content


def test_a_damaged_image_becomes_a_note() -> None:
    damaged = {"type": "image_url", "image_url": {"url": URL[:-9] + "[REDACTED]"}}
    assert restore_user_content(str([TEXT, damaged])) == TEXT["text"] + "\n\n[Image]"


@pytest.mark.parametrize("takes_images", [True, False])
def test_resume_fits_the_current_model(store, monkeypatch, takes_images) -> None:
    monkeypatch.setattr(
        session_command_service, "_model_takes_image_parts", lambda: takes_images
    )
    video = {
        "type": "input_video",
        "input_video": {"url": "data:video/mp4;base64,QUJD"},
    }
    session_id = _save(store, [TEXT, IMAGE], [TEXT, RESPONSES_IMAGE], [TEXT, video])
    plan = SessionCommandService(store).build_restore_plan(
        session_id, store.list_messages(session_id)
    )
    if takes_images:
        note = {"type": "text", "text": "[input_video]"}
        assert _contents(plan.messages) == [[TEXT, IMAGE], [TEXT, IMAGE], [TEXT, note]]
    else:
        assert _contents(plan.messages) == [
            TEXT["text"] + "\n\n[Image]",
            TEXT["text"] + "\n\n[Image]",
            TEXT["text"] + "\n\n[input_video]",
        ]
    # Compaction still finds the resumed messages in the store.
    assert len(_resolve_source_window(store, session_id, plan.messages).refs) == 3


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("openai", "gpt-5.4", True),
        ("gemini", "gemini-3-pro", False),
        ("sarashina", "any", False),
    ],
)
def test_images_go_only_to_models_that_read_them(
    monkeypatch, provider, model, expected
) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", provider)
    monkeypatch.setenv("UAGENT_DEPNAME", model)
    monkeypatch.setenv(f"UAGENT_{provider.upper()}_DEPNAME", model)
    assert session_command_service._model_takes_image_parts() is expected
