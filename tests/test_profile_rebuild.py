"""Rebuilding the profile must work with a thinking model, or say why not."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from uagent import profile_manager
from uagent.providers import util_providers

OLD = {"environment": {"os": "Windows"}, "preferences": ["old"], "constraints": []}
NEW = {"environment": {"shell": "pwsh"}, "preferences": ["簡潔に"], "constraints": []}


class _Store:
    def __init__(self, sessions: list[list[dict]]) -> None:
        self.sessions = sessions
        self.read: list[str] = []

    def list_sessions(self, **_kwargs) -> list[dict]:
        return [
            {"session_id": str(i), "entry_point": "cli"}
            for i in range(len(self.sessions))
        ]

    def list_messages(self, session_id: str) -> list[dict]:
        self.read.append(session_id)
        return self.sessions[int(session_id)]


@pytest.fixture
def rebuild(tmp_path, monkeypatch):
    monkeypatch.setenv("UAGENT_PROFILE_FILE", str(tmp_path / "profile.jsonl"))
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    profile_manager.save_profile(OLD)

    def run(sessions, answers, **kwargs):
        requests: list[dict] = []

        def create(**request):
            requests.append(request)
            answer = answers[min(len(requests), len(answers)) - 1]
            if isinstance(answer, Exception):
                raise answer
            message = SimpleNamespace(content=answer)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        monkeypatch.setattr(
            util_providers, "make_client", lambda core: ("deepseek", client, "m")
        )
        store = _Store(sessions)
        core = SimpleNamespace(session_store=store)
        try:
            result = profile_manager.profile_from_logs(core, **kwargs)
        except RuntimeError as exc:
            result = exc
        return result, requests, store

    return run


def _user(text) -> dict:
    return {"role": "user", "content": text}


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "sorry",
        "[]",
        RuntimeError("context too long"),
        json.dumps({"environment": {}, "preferences": [], "constraints": []}),
    ],
)
def test_a_failed_rebuild_reports_it_and_keeps_the_profile(rebuild, answer) -> None:
    result, _requests, _store = rebuild([[_user("hello")]], [answer])

    assert isinstance(result, RuntimeError)
    if isinstance(answer, Exception):
        assert "context too long" in str(result)
    assert profile_manager.load_profile() == OLD


def test_a_rebuild_replaces_the_profile_but_keeps_a_known_environment(rebuild) -> None:
    result, requests, _store = rebuild([[_user("hello")]], [json.dumps(NEW)])

    assert result["preferences"] == ["簡潔に"]
    assert result["environment"] == {"os": "Windows", "shell": "pwsh"}
    assert profile_manager.load_profile() == result
    assert requests[0]["extra_body"] == {"thinking": {"type": "disabled"}}


def test_only_the_users_words_are_sent_in_bounded_requests(rebuild) -> None:
    session = [
        {"role": "system", "content": "SYSTEM"},
        {"role": "assistant", "content": "REPLY " + "r" * 5000},
        {"role": "tool", "content": "TOOL RESULT" * 1000},
        _user([{"type": "text", "text": "LOOK"}, {"type": "image_url", "url": "PIC"}]),
        *[_user("u" * 5000) for _ in range(100)],
    ]
    _result, requests, _store = rebuild([session], [json.dumps(NEW)])

    prompts = [r["messages"][1]["content"] for r in requests[:-1]]
    text = "".join(prompts)
    assert len(prompts) == 4
    assert max(map(len, prompts)) < 65_000
    assert "LOOK" in text and "REPLY" in text
    assert text.count("u" * 2000) == 100
    for absent in ("SYSTEM", "TOOL RESULT", "PIC", "r" * 400):
        assert absent not in text


def test_only_the_newest_sessions_are_read_oldest_first(rebuild) -> None:
    sessions = [[_user(f"session-{i}")] for i in range(5)]
    _result, requests, store = rebuild(sessions, [json.dumps(NEW)], max_log_files=2)

    assert store.read == ["0", "1"]
    prompt = requests[0]["messages"][1]["content"]
    assert prompt.index("session-1") < prompt.index("session-0")


def test_the_answer_of_a_thinking_messages_model_is_read(monkeypatch) -> None:
    content = [SimpleNamespace(thinking="hm"), SimpleNamespace(text="answer")]
    client = SimpleNamespace(
        messages=SimpleNamespace(create=lambda **_: SimpleNamespace(content=content))
    )
    text = profile_manager._llm_simple_text(
        provider="claude",
        client=client,
        model_name="m",
        system_prompt="",
        user_prompt="",
    )
    assert text == "answer"


class _StrictOpenAI:
    """Refuses what a current OpenAI reasoning model refuses."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **request):
        self.requests.append(request)
        if "max_tokens" in request:
            raise RuntimeError(
                "Error code: 400 - Unsupported parameter: 'max_tokens' is not supported "
                "with this model. Use 'max_completion_tokens' instead."
            )
        if "temperature" in request:
            raise RuntimeError(
                "Error code: 400 - Unsupported value: 'temperature' does not support "
                "0.0 with this model. Only the default (1) value is supported."
            )
        message = SimpleNamespace(content="answer")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


@pytest.mark.parametrize(
    ("provider", "model", "count"),
    [("openai", "gpt-5", 1), ("azure", "my-deployment", 3), ("other", "new", 3)],
)
def test_a_model_without_max_tokens_and_temperature_answers(
    provider, model, count
) -> None:
    client = _StrictOpenAI()
    text = profile_manager._llm_simple_text(
        provider=provider,
        client=client,
        model_name=model,
        system_prompt="",
        user_prompt="",
        max_tokens=128,
    )

    assert text == "answer"
    assert len(client.requests) == count
    # The limit also covers the reasoning, so a small one is raised.
    assert client.requests[-1]["max_completion_tokens"] > 128


def test_any_other_error_is_not_retried() -> None:
    calls = []

    def create(**request):
        calls.append(request)
        raise RuntimeError("401 invalid key; max_tokens")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    with pytest.raises(RuntimeError, match="401"):
        profile_manager._llm_simple_text(
            provider="openai",
            client=client,
            model_name="gpt-4o",
            system_prompt="",
            user_prompt="",
        )
    assert len(calls) == 1
