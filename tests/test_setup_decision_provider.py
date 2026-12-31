import os

from uagent import setup_cli


def _state(provider, values=None):
    return setup_cli._WizardState(
        provider="openai",
        decision_provider=provider,
        decision_values=dict(values or {}),
    )


def test_setup_defaults_decision_provider_to_openai_for_openai_llm(monkeypatch):
    state = _state("none")
    seen = {}

    def fake_menu(_title, options, *, default_index, allow_back):
        seen["options"] = options
        seen["default_index"] = default_index
        return str(default_index)

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)
    monkeypatch.setattr(
        setup_cli,
        "_ask_text",
        lambda _label, *, default, required, allow_back: ("ok", default),
    )

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["options"][seen["default_index"] - 1].startswith("openai ")
    assert state.decision_provider == "openai"
    assert state.decision_values["UAGENT_DECISION_OPENAI_DEPNAME"] == "gpt-6-luna"


def test_setup_defaults_decision_provider_to_google_for_gemini_llm(monkeypatch):
    state = _state("none")
    state.provider = "gemini"
    seen = {}

    def fake_menu(_title, options, *, default_index, allow_back):
        seen["options"] = options
        seen["default_index"] = default_index
        return str(default_index)

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)
    monkeypatch.setattr(
        setup_cli,
        "_ask_text",
        lambda _label, *, default, required, allow_back: ("ok", default),
    )

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["options"][seen["default_index"] - 1].startswith("google ")
    assert state.decision_provider == "google"
    assert (
        state.decision_values["UAGENT_DECISION_GOOGLE_DEPNAME"] == "gemini-decision-1"
    )


def test_setup_keeps_none_as_default_for_other_llm_providers(monkeypatch):
    state = _state("none")
    state.provider = "claude"
    seen = {}

    def fake_menu(_title, options, *, default_index, allow_back):
        seen["options"] = options
        seen["default_index"] = default_index
        return str(default_index)

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["options"][seen["default_index"] - 1].startswith("none ")
    assert state.decision_provider == "none"


def test_setup_defaults_azure_to_microsoft_foundry_decisions(monkeypatch):
    state = _state("none")
    state.provider = "azure"
    seen = {}

    def fake_menu(_title, options, *, default_index, allow_back):
        seen["options"] = options
        seen["default_index"] = default_index
        return str(default_index)

    asked = []
    required_blank_count = 0

    def fake_ask(label, *, default, required, allow_back):
        nonlocal required_blank_count
        asked.append((label, default, required))
        value = default
        if required and not value:
            required_blank_count += 1
            value = (
                "deployment-prod"
                if required_blank_count == 1
                else "https://foundry.example.test/providers/microsoft/v1/systemone"
            )
        return "ok", value

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)
    monkeypatch.setattr(setup_cli, "_ask_text", fake_ask)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["options"][seen["default_index"] - 1].startswith("auto ")
    assert state.decision_provider == "auto"
    assert state.decision_values["UAGENT_DECISION_MODEL"] == "Microsoft-Decision-1.1"
    assert state.decision_values["UAGENT_DECISION_MODEL_PROVIDER"] == "microsoft"
    assert state.decision_values["UAGENT_DECISION_DEPLOYMENT"] == "deployment-prod"
    assert state.decision_values["UAGENT_DECISION_ENDPOINT"].endswith(
        "/providers/microsoft/v1/systemone"
    )
    assert [required for _label, _default, required in asked] == [
        True,
        True,
        True,
        True,
        False,
    ]


def test_setup_preserves_explicit_none_for_gemini_llm(monkeypatch):
    state = _state("none")
    state.provider = "gemini"
    state.values = {"UAGENT_DECISION_PROVIDER": "none"}
    seen = {}

    def fake_menu(_title, _options, *, default_index, allow_back):
        seen["default_index"] = default_index
        return str(default_index)

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["default_index"] == 1
    assert state.decision_provider == "none"


def test_setup_preserves_explicit_none_for_openai_llm(monkeypatch):
    state = _state("none")
    state.values = {"UAGENT_DECISION_PROVIDER": "none"}
    seen = {}

    def fake_menu(_title, _options, *, default_index, allow_back):
        seen["default_index"] = default_index
        return str(default_index)

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["default_index"] == 1
    assert state.decision_provider == "none"


def test_setup_env_pins_bedrock_gateway_route():
    state = _state("none")
    state.provider = "bedrock"
    state.values = {
        "UAGENT_BEDROCK_BASE_URL": "https://gateway.example/v1",
        "UAGENT_BEDROCK_API_KEY": "bedrock-secret",
        "UAGENT_BEDROCK_DEPNAME": "openai.gpt-oss-120b",
    }
    lines = setup_cli._env_lines_from_state(state)

    assert "UAGENT_BEDROCK_API=gateway" in lines


def test_setup_env_comments_bedrock_api_for_other_providers():
    lines = setup_cli._env_lines_from_state(_state("none"))

    assert "UAGENT_BEDROCK_API=gateway" not in lines
    assert "# UAGENT_BEDROCK_API=" in lines


def _clear_aws(monkeypatch):
    from uagent.providers import bedrock_api_mode

    for name in (
        "UAGENT_BEDROCK_REGION",
        "UAGENT_BEDROCK_PROFILE",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(bedrock_api_mode, "_profile_region", lambda *_args: "")


def test_setup_env_writes_converse_without_a_base_url():
    state = _state("none")
    state.provider = "bedrock"
    state.values = {"UAGENT_BEDROCK_REGION": "us-west-2"}
    lines = setup_cli._env_lines_from_state(state)

    assert "UAGENT_BEDROCK_API=converse" in lines
    assert "UAGENT_BEDROCK_REGION=us-west-2" in lines
    assert sum(line.startswith("UAGENT_BEDROCK_API=") for line in lines) == 1


def test_setup_keeps_an_explicit_converse_route_with_an_endpoint():
    values = {
        "UAGENT_BEDROCK_API": "converse",
        "UAGENT_BEDROCK_BASE_URL": "https://vpce.example",
    }
    assert setup_cli.bedrock_setup_route(values) == "converse"


def test_missing_bedrock_fields_follow_the_route(monkeypatch):
    _clear_aws(monkeypatch)
    missing = setup_cli.missing_bedrock_fields

    assert missing({}) == ["UAGENT_BEDROCK_REGION"]
    assert missing({"UAGENT_BEDROCK_REGION": "us-west-2"}) == []
    assert missing({"UAGENT_BEDROCK_API": "gateway"}) == [
        "UAGENT_BEDROCK_BASE_URL",
        "UAGENT_BEDROCK_API_KEY",
    ]
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert missing({}) == []


def _realtime_values(monkeypatch, provider, saved):
    names = [name for name, _label in setup_cli.REALTIME_PROVIDERS]
    choices = iter(["2", str(names.index(provider) + 1)])
    monkeypatch.setattr(setup_cli, "_menu_choice", lambda *_a, **_k: next(choices))
    monkeypatch.setattr(
        setup_cli, "_ask_text", lambda _label, *, default, **_k: ("ok", default or "x")
    )
    state = _state("none")
    state.values = saved
    assert setup_cli._ask_realtime_values(state) == "ok"
    return state.realtime_values


def test_setup_azure_realtime_keeps_the_chat_deployment(monkeypatch):
    values = _realtime_values(
        monkeypatch,
        "azure",
        {
            "UAGENT_AZURE_DEPNAME": "chat",
            "UAGENT_AZURE_BASE_URL": "https://r.openai.azure.com/",
        },
    )
    assert values["UAGENT_AZURE_REALTIME_DEPNAME"] == "x"
    assert "UAGENT_AZURE_DEPNAME" not in values
    assert values["UAGENT_AZURE_BASE_URL"] == "https://r.openai.azure.com/"


def test_setup_bedrock_realtime_uses_uagent_region(monkeypatch):
    values = _realtime_values(monkeypatch, "bedrock", {})
    assert values["UAGENT_BEDROCK_REALTIME_REGION"] == "us-east-1"
    assert "AWS_REGION" not in values


def test_setup_env_emits_decision_provider_none():
    lines = setup_cli._env_lines_from_state(_state("none"))
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=none" in text
    assert "# UAGENT_DECISION_TYPESAFE_API_KEY=" in text


def test_setup_env_emits_google_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "google",
            {
                "UAGENT_DECISION_GOOGLE_DEPNAME": "gemini-custom",
                "UAGENT_DECISION_GOOGLE_BASE_URL": "https://google.example/v1beta",
                "UAGENT_DECISION_GOOGLE_API_KEY": "secret",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=google" in text
    assert "UAGENT_DECISION_GOOGLE_DEPNAME=gemini-custom" in text
    assert "UAGENT_DECISION_GOOGLE_BASE_URL=https://google.example/v1beta" in text
    assert "UAGENT_DECISION_GOOGLE_API_KEY=secret" in text
    assert "UAGENT_GOOGLE_API_KEY, GEMINI_API_KEY, or GOOGLE_API_KEY" in text
    assert "# UAGENT_DECISION_OPENAI_DEPNAME=gpt-6-luna" in text
    assert "# UAGENT_DECISION_LAYA_DEPNAME=laya-multilingual" in text


def test_setup_env_emits_cloudflare_clef_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "cloudflare",
            {
                "UAGENT_DECISION_CLOUDFLARE_MODEL": "@cf/cloudflare/clef-flash",
                "UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
                "UAGENT_DECISION_CLOUDFLARE_API_TOKEN": "secret-token",
                "UAGENT_DECISION_CLOUDFLARE_BASE_URL": "https://api.cloudflare.com/client/v4",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=cloudflare" in text
    assert "UAGENT_DECISION_CLOUDFLARE_MODEL=@cf/cloudflare/clef-flash" in text
    assert (
        "UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID=0123456789abcdef0123456789abcdef" in text
    )
    assert "UAGENT_DECISION_CLOUDFLARE_API_TOKEN=secret-token" in text
    assert (
        "UAGENT_DECISION_CLOUDFLARE_BASE_URL=https://api.cloudflare.com/client/v4"
        in text
    )


def test_setup_offers_cloudflare_as_a_decision_provider(monkeypatch):
    state = _state("none")
    selected = setup_cli.DECISION_PROVIDERS.index(
        ("cloudflare", "Cloudflare Workers AI / Clef")
    )
    monkeypatch.setattr(
        setup_cli,
        "_menu_choice",
        lambda _title, _options, *, default_index, allow_back: str(selected + 1),
    )
    responses = iter(
        [
            "@cf/cloudflare/clef",
            "0123456789abcdef0123456789abcdef",
            "secret-token",
            "https://api.cloudflare.com/client/v4",
        ]
    )
    asked = []

    def fake_ask(label, *, default, required, allow_back):
        asked.append((label, default, required))
        return "ok", next(responses)

    monkeypatch.setattr(setup_cli, "_ask_text", fake_ask)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert state.decision_provider == "cloudflare"
    assert state.values["UAGENT_DECISION_PROVIDER"] == "cloudflare"
    assert state.decision_values["UAGENT_DECISION_CLOUDFLARE_MODEL"] == (
        "@cf/cloudflare/clef"
    )
    assert [required for _label, _default, required in asked] == [
        False,
        True,
        True,
        False,
    ]


def test_setup_env_emits_vllm_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "vllm",
            {
                "UAGENT_DECISION_VLLM_DEPNAME": "clef:27b",
                "UAGENT_DECISION_VLLM_BASE_URL": ("http://aispark1.example.test/v1"),
                "UAGENT_DECISION_VLLM_API_KEY": "",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=vllm" in text
    assert "UAGENT_DECISION_VLLM_DEPNAME=clef:27b" in text
    assert "UAGENT_DECISION_VLLM_BASE_URL=http://aispark1.example.test/v1" in text
    assert "UAGENT_DECISION_VLLM_API_KEY=" in text


def test_setup_offers_vllm_as_a_decision_provider(monkeypatch):
    state = _state("none")
    selected = setup_cli.DECISION_PROVIDERS.index(("vllm", "vLLM Decisions API"))
    monkeypatch.setattr(
        setup_cli,
        "_menu_choice",
        lambda _title, _options, *, default_index, allow_back: str(selected + 1),
    )
    responses = iter(
        [
            "clef:27b",
            "http://aispark1.example.test/v1",
            "",
        ]
    )
    asked = []

    def fake_ask(label, *, default, required, allow_back):
        asked.append((label, default, required))
        return "ok", next(responses)

    monkeypatch.setattr(setup_cli, "_ask_text", fake_ask)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert state.decision_provider == "vllm"
    assert state.values["UAGENT_DECISION_PROVIDER"] == "vllm"
    assert state.decision_values["UAGENT_DECISION_VLLM_DEPNAME"] == "clef:27b"
    assert [required for _label, _default, required in asked] == [True, True, False]


def test_setup_offers_alibaba_model_studio_decision_provider(monkeypatch):
    state = _state("none")
    selected = setup_cli.DECISION_PROVIDERS.index(
        ("alibaba", "Alibaba Cloud Model Studio Decision Model")
    )
    monkeypatch.setattr(
        setup_cli,
        "_menu_choice",
        lambda _title, _options, *, default_index, allow_back: str(selected + 1),
    )
    responses = iter(
        [
            "decision-model-preview",
            "workspace-123",
            "ap-southeast-1",
            "",
            "secret-key",
        ]
    )
    asked = []

    def fake_ask(label, *, default, required, allow_back):
        asked.append((label, default, required))
        return "ok", next(responses)

    monkeypatch.setattr(setup_cli, "_ask_text", fake_ask)

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert state.decision_provider == "alibaba"
    assert state.values["UAGENT_DECISION_PROVIDER"] == "alibaba"
    assert state.decision_values["UAGENT_DECISION_ALIBABA_WORKSPACE_ID"] == (
        "workspace-123"
    )
    assert [required for _label, _default, required in asked] == [
        False,
        True,
        False,
        False,
        True,
    ]


def test_setup_env_emits_alibaba_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "alibaba",
            {
                "UAGENT_DECISION_ALIBABA_DEPNAME": "decision-model-preview",
                "UAGENT_DECISION_ALIBABA_WORKSPACE_ID": "workspace-123",
                "UAGENT_DECISION_ALIBABA_REGION": "ap-southeast-1",
                "UAGENT_DECISION_ALIBABA_ENDPOINT": "",
                "UAGENT_DECISION_ALIBABA_API_KEY": "secret-key",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=alibaba" in text
    assert "UAGENT_DECISION_ALIBABA_DEPNAME=decision-model-preview" in text
    assert "UAGENT_DECISION_ALIBABA_WORKSPACE_ID=workspace-123" in text
    assert "UAGENT_DECISION_ALIBABA_REGION=ap-southeast-1" in text
    assert "UAGENT_DECISION_ALIBABA_API_KEY=secret-key" in text


def test_setup_infers_openai_decision_adapter_for_vllm_main_provider(monkeypatch):
    state = _state("none", {"UAGENT_DECISION_OPENAI_DEPNAME": "clef:27b"})
    state.provider = "vllm"
    state.values = {"UAGENT_VLLM_BASE_URL": "http://aispark1.example.test/v1"}
    seen = {}

    def fake_menu(_title, options, *, default_index, allow_back):
        seen["default"] = options[default_index - 1]
        return str(default_index)

    monkeypatch.setattr(setup_cli, "_menu_choice", fake_menu)
    monkeypatch.setattr(
        setup_cli,
        "_ask_text",
        lambda _label, *, default, required, allow_back: ("ok", default),
    )

    assert setup_cli._ask_decision_provider(state) == "ok"
    assert seen["default"].startswith("openai ")
    assert state.decision_provider == "openai"
    assert state.decision_values["UAGENT_DECISION_OPENAI_DEPNAME"] == "clef:27b"
    assert state.decision_values["UAGENT_DECISION_OPENAI_BASE_URL"] == (
        "http://aispark1.example.test/v1"
    )


def test_setup_env_emits_auto_llmcapa_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "auto",
            {
                "UAGENT_DECISION_MODEL": "Microsoft-Decision-1.1",
                "UAGENT_DECISION_MODEL_PROVIDER": "microsoft",
                "UAGENT_DECISION_DEPLOYMENT": "ticket-router-prod",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=auto" in text
    assert "UAGENT_DECISION_MODEL=Microsoft-Decision-1.1" in text
    assert "UAGENT_DECISION_MODEL_PROVIDER=microsoft" in text
    assert "UAGENT_DECISION_DEPLOYMENT=ticket-router-prod" in text
    assert "UAGENT_DECISION_ENDPOINT=" in text


def test_setup_env_emits_typesafe_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "typesafe",
            {
                "UAGENT_DECISION_TYPESAFE_DEPNAME": "jev-latest",
                "UAGENT_DECISION_TYPESAFE_BASE_URL": "https://api.typesafe.ai",
                "UAGENT_DECISION_TYPESAFE_API_KEY": "secret",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=typesafe" in text
    assert "UAGENT_DECISION_TYPESAFE_DEPNAME=jev-latest" in text
    assert "UAGENT_DECISION_TYPESAFE_BASE_URL=https://api.typesafe.ai" in text
    assert "UAGENT_DECISION_TYPESAFE_API_KEY=secret" in text
    assert "# UAGENT_DECISION_LAYA_DEVICE=auto" in text


def test_setup_env_emits_openrouter_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "openrouter",
            {
                "UAGENT_DECISION_OPENROUTER_DEPNAME": "~typesafe/jev-latest",
                "UAGENT_DECISION_OPENROUTER_BASE_URL": "https://openrouter.ai/api",
                "UAGENT_DECISION_OPENROUTER_API_KEY": "",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=openrouter" in text
    assert "UAGENT_DECISION_OPENROUTER_DEPNAME=~typesafe/jev-latest" in text
    assert "UAGENT_DECISION_OPENROUTER_BASE_URL=https://openrouter.ai/api" in text
    assert "UAGENT_DECISION_OPENROUTER_API_KEY=" in text
    assert "# UAGENT_DECISION_TYPESAFE_API_KEY=" in text
    assert "# UAGENT_DECISION_LAYA_DEVICE=auto" in text


def test_setup_env_emits_openai_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "openai",
            {
                "UAGENT_DECISION_OPENAI_DEPNAME": "gpt-6-luna",
                "UAGENT_DECISION_OPENAI_BASE_URL": "https://api.openai.com/v1",
                "UAGENT_DECISION_OPENAI_API_KEY": "secret",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=openai" in text
    assert "UAGENT_DECISION_OPENAI_DEPNAME=gpt-6-luna" in text
    assert "UAGENT_DECISION_OPENAI_BASE_URL=https://api.openai.com/v1" in text
    assert "UAGENT_DECISION_OPENAI_API_KEY=secret" in text
    assert "# UAGENT_DECISION_TYPESAFE_API_KEY=" in text


def test_setup_env_emits_laya_decision_settings():
    lines = setup_cli._env_lines_from_state(
        _state(
            "laya",
            {
                "UAGENT_DECISION_LAYA_DEPNAME": "laya-multilingual",
                "UAGENT_DECISION_LAYA_DEVICE": "cuda",
            },
        )
    )
    text = "\n".join(lines)

    assert "UAGENT_DECISION_PROVIDER=laya" in text
    assert "UAGENT_DECISION_LAYA_DEPNAME=laya-multilingual" in text
    assert "UAGENT_DECISION_LAYA_DEVICE=cuda" in text
    assert "# UAGENT_DECISION_TYPESAFE_API_KEY=" in text


def test_setup_preserves_auto_install_policy_in_generated_env():
    st = _state("none")
    st.values = {"UAGENT_AUTO_INSTALL": "off"}

    text = "\n".join(setup_cli._env_lines_from_state(st))

    assert "UAGENT_AUTO_INSTALL=off" in text


def test_setup_laya_runtime_uses_configured_auto_install_policy(monkeypatch):
    attempts = []
    st = _state("laya")
    st.values = {"UAGENT_AUTO_INSTALL": "off"}
    monkeypatch.setenv("UAGENT_AUTO_INSTALL", "allow")

    from uagent import _pip_auto

    def fake_install(package, module, **kwargs):
        attempts.append(
            (
                package,
                module,
                kwargs,
                os.environ.get("UAGENT_AUTO_INSTALL"),
            )
        )
        return False

    monkeypatch.setattr(_pip_auto, "install_with_status", fake_install)

    assert not setup_cli._ensure_decision_provider_runtime(st)
    assert attempts == [
        (
            "laya",
            "laya",
            {
                "display_name": "Laya Decision Provider",
                "version_spec": ">=0.3.23,<0.4",
            },
            "off",
        )
    ]
    assert os.environ["UAGENT_AUTO_INSTALL"] == "allow"


def test_setup_installs_laya_runtime_with_shared_policy(monkeypatch):
    attempts = []

    from uagent import _pip_auto

    monkeypatch.setattr(
        _pip_auto,
        "install_with_status",
        lambda package, module, **kwargs: attempts.append((package, module, kwargs))
        or True,
    )

    assert setup_cli._ensure_decision_provider_runtime(_state("laya"))
    assert attempts == [
        (
            "laya",
            "laya",
            {
                "display_name": "Laya Decision Provider",
                "version_spec": ">=0.3.23,<0.4",
            },
        )
    ]


def test_setup_skips_runtime_install_for_non_laya(monkeypatch):
    from uagent import _pip_auto

    def fail_install(*_args, **_kwargs):
        raise AssertionError("installer must not run")

    monkeypatch.setattr(_pip_auto, "install_with_status", fail_install)

    assert setup_cli._ensure_decision_provider_runtime(_state("none"))
    assert setup_cli._ensure_decision_provider_runtime(_state("typesafe"))
    assert setup_cli._ensure_decision_provider_runtime(_state("openrouter"))
    assert setup_cli._ensure_decision_provider_runtime(_state("openai"))
