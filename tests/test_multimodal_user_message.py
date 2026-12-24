from __future__ import annotations

import pytest

from uagent.util_image import build_multimodal_user_message


@pytest.mark.parametrize("provider", ["openai", "claude", "gemini", "llama_cpp"])
@pytest.mark.parametrize("responses", [False, True])
def test_a_message_without_images_stays_plain_text(provider, responses) -> None:
    message = build_multimodal_user_message(
        "hello", [], provider=provider, use_responses_api=responses
    )
    assert message == {"role": "user", "content": "hello"}


def test_an_image_makes_the_message_a_list_of_parts(tmp_path) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    message = build_multimodal_user_message(
        "look", [str(image)], provider="openai", use_responses_api=True
    )
    assert [part["type"] for part in message["content"]] == ["text", "input_image"]
