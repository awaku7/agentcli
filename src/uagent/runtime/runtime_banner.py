from __future__ import annotations

from typing import Any

from ..decision.settings import (
    default_decision_model_for_llm,
    get_decision_settings,
)
from ..env_utils import env_get
from ..image_defaults import default_image_model
from ..i18n import _
from ..providers.provider_caps import RESPONSES_PROVIDERS
from .startup_timing import measure_detail


def _normalize_url(core: Any, url: str) -> str:
    try:
        return core.normalize_url(url)
    except Exception:
        return (url or "").strip().rstrip("/")


def _env(name: str, default: str = "") -> str:
    return (env_get(name, default) or "").strip()


def _env_first(keys: list[str], *, default: str = "") -> str:
    for key in keys:
        value = _env(key)
        if value:
            return value
    return default


def _has_all(keys: list[str]) -> bool:
    return all(_env(key) for key in keys)


def _provider_env(provider: str, suffix: str) -> str:
    return _env(f"UAGENT_{provider.upper()}_{suffix.upper()}")


def _embedding_model_info() -> tuple[str, str] | None:
    provider = _env_first(["UAGENT_EMBEDDING_PROVIDER", "UAGENT_PROVIDER"]).lower()
    if provider not in {"openai", "azure", "bedrock", "openrouter", "ollama", "nvidia"}:
        return None

    depname = _provider_env(provider, "EMBEDDING_DEPNAME")
    if not depname:
        return None

    prefix = f"UAGENT_{provider.upper()}_EMBEDDING"
    if provider == "azure":
        required = [
            f"{prefix}_BASE_URL",
            f"{prefix}_API_KEY",
            f"{prefix}_API_VERSION",
        ]
        if not _has_all(required):
            return None
    elif provider in {"openai", "bedrock", "openrouter", "nvidia"}:
        if not _env(f"{prefix}_API_KEY"):
            return None

    return provider, depname


def _configured_api_key(provider: str, core: Any) -> str | None:
    """The provider's configured API key, resolved like the factories do.

    Mirrors ``util_providers._provider_api_key`` (CredentialStore first,
    then the provider's env names) so the banner reports the auth method
    the client will actually use. Only the presence is ever reported,
    never the key itself.
    """
    try:
        from ..auth.credential_store import get_default_credential_store
        from ..auth.provider_credentials import get_provider_api_key

        store = (
            getattr(core, "credential_store", None) or get_default_credential_store()
        )
        getter = getattr(core, "get_env", None)
        return get_provider_api_key(
            provider,
            store=store,
            env_getter=getter if callable(getter) else None,
        )
    except Exception:
        return None


def _provider_auth_method(provider: str, core: Any) -> str | None:
    """The configured auth method for the cloud providers, for the banner.

    Mirrors each client factory's credential selection without building
    a client or loading credential files:

    - bedrock: resolved per API route, like ``make_client``. Converse
      and Messages: a configured API key (or
      ``AWS_BEARER_TOKEN_BEDROCK``, which the AnthropicBedrock SDK also
      reads itself on the Messages route) is used as a bearer token;
      otherwise the AWS credential chain signs requests. Gateway:
      the configured API key is what the OpenAI client sends; with no
      configured key the client falls back to a dummy key and
      ``AWS_BEARER_TOKEN_BEDROCK`` is never read, so there is no auth
      method to report.
    - vertexai: an API key (Express mode), else the credentials file
      named by ``UAGENT_GOOGLE_CREDENTIALS``, else Application Default
      Credentials (which themselves honour
      ``GOOGLE_APPLICATION_CREDENTIALS``).
    - azure: API key only; no line when none is configured.
    """
    if provider == "bedrock":
        try:
            from ..providers.bedrock_api_mode import bedrock_api_mode

            mode = bedrock_api_mode()
        except Exception:
            mode = "converse"
        if mode == "gateway":
            if _configured_api_key(provider, core):
                return "API key (Bearer)"
            return None
        if _configured_api_key(provider, core) or _env("AWS_BEARER_TOKEN_BEDROCK"):
            return "API key (Bearer)"
        return "AWS credential chain (SigV4)"
    if provider == "vertexai":
        if _configured_api_key(provider, core):
            return "API key"
        if _env("UAGENT_GOOGLE_CREDENTIALS"):
            return "credentials file"
        if _env("GOOGLE_APPLICATION_CREDENTIALS"):
            return "credentials file (ADC)"
        return "ADC (Google Cloud credentials)"
    if provider == "azure":
        if _configured_api_key(provider, core):
            return "API key"
        return None
    return None


def _vertexai_iam_configured() -> bool:
    from ..providers.util_providers import vertexai_iam_configured

    return vertexai_iam_configured()


def _vertexai_target(core: Any) -> dict[str, str]:
    """The project and location that Vertex AI requests really use."""
    from ..providers.util_providers import (
        _vertexai_explicit_location,
        vertexai_express_mode,
        vertexai_project,
    )

    if vertexai_express_mode(core):
        location = "(not used)"
    else:
        location = _vertexai_explicit_location() or "global"
    return {"project": vertexai_project() or "(not set)", "location": location}


def _google_audio_credentials_present(provider: str, mode: str) -> bool:
    if mode == "speech":
        return bool(
            _env("UAGENT_GOOGLE_CREDENTIALS") or _env("GOOGLE_APPLICATION_CREDENTIALS")
        )
    if provider == "gemini":
        return bool(_env("UAGENT_GEMINI_API_KEY"))
    if provider == "vertexai":
        return bool(
            _env("UAGENT_GEMINI_API_KEY")
            or _env("UAGENT_VERTEXAI_API_KEY")
            or _vertexai_iam_configured()
        )
    return False


def _audio_model_info(mode: str) -> tuple[str, str] | None:
    if mode == "speech":
        provider = _env_first(
            ["UAGENT_AUDIO_SPEECH_PROVIDER", "UAGENT_PROVIDER"], default="openai"
        ).lower()
        default_model = "gpt-4o-mini-tts"
        default_google_model = "ja-JP-Neural2-B"
        default_grok_model = "grok-tts"
    else:
        provider = _env_first(
            ["UAGENT_AUDIO_TRANSCRIBE_PROVIDER", "UAGENT_PROVIDER"], default="openai"
        ).lower()
        default_model = "gpt-transcribe"
        default_google_model = "gemini-3.5-transcribe"
        default_grok_model = "grok-stt-batch"

    # Align with audio_speech / audio_transcribe tools (xai is an alias of grok).
    if provider == "xai":
        provider = "grok"

    # Meta Model API currently exposes speech-to-text, but not text-to-speech.
    if provider not in {"openai", "azure", "gemini", "vertexai", "grok", "meta"}:
        return None

    if provider == "meta":
        if mode == "speech" or not _env("UAGENT_META_API_KEY"):
            return None
        return provider, _env(
            "UAGENT_META_TRANSCRIBE_DEPNAME", "muse-voice-transcribe-1.0"
        )

    if provider == "azure":
        depname = _env(f"UAGENT_AZURE_{mode.upper()}_DEPNAME")
        if not depname or not _has_all(
            [
                "UAGENT_AZURE_BASE_URL",
                "UAGENT_AZURE_API_KEY",
                "UAGENT_AZURE_API_VERSION",
            ]
        ):
            return None
        return provider, depname

    if provider == "openai":
        if not _env("UAGENT_OPENAI_API_KEY"):
            return None
        depname = _env(f"UAGENT_OPENAI_{mode.upper()}_DEPNAME", default_model)
        return provider, depname

    if provider == "grok":
        if not (_env("UAGENT_GROK_API_KEY") or _env("XAI_API_KEY")):
            return None
        if mode == "speech":
            depname = _env_first(
                ["UAGENT_GROK_SPEECH_DEPNAME", "UAGENT_GROK_TTS_MODEL"],
                default=default_grok_model,
            )
        else:
            depname = _env_first(
                ["UAGENT_GROK_TRANSCRIBE_DEPNAME", "UAGENT_GROK_STT_MODEL"],
                default=default_grok_model,
            )
        return provider, depname

    if not _google_audio_credentials_present(provider, mode):
        return None
    depname = _env_first(
        [f"UAGENT_GEMINI_{mode.upper()}_DEPNAME", "UAGENT_GEMINI_MODEL"],
        default=default_google_model,
    )
    return provider, depname


def _img_env(
    provider: str, mode: str, name: str, *, include_global: bool = False
) -> str:
    p = provider.upper()
    m = mode.upper()
    n = name.upper()
    keys: list[str] = []
    if include_global:
        keys.append(f"UAGENT_IMG_{m}_{n}")
    keys.extend([f"UAGENT_{p}_IMG_{m}_{n}", f"UAGENT_{p}_{n}"])
    return _env_first(keys)


def _image_generation_depname(provider: str) -> str:
    """Resolve the startup display model for image generation.

    Match generate_image_tool: image generation must not fall back to
    UAGENT_<PROVIDER>_DEPNAME because that is commonly the chat model.
    """
    p = provider.upper()
    depname = _env(f"UAGENT_{p}_IMG_GENERATE_DEPNAME")
    if depname:
        return depname
    return default_image_model(provider) or ""


def _image_generation_model_info() -> tuple[str, str] | None:
    provider = _env_first(
        ["UAGENT_IMG_GENERATE_PROVIDER", "UAGENT_PROVIDER"], default="azure"
    ).lower()
    if provider not in {
        "azure",
        "openai",
        "bedrock",
        "openrouter",
        "gemini",
        "nvidia",
        "vertexai",
        "zai",
        "grok",
        "meta",
    }:
        return None

    depname = _image_generation_depname(provider)
    if not depname:
        return None

    if provider == "azure":
        if not (
            _img_env("azure", "generate", "base_url")
            and _img_env("azure", "generate", "api_key")
            and _img_env("azure", "generate", "api_version")
        ):
            return None
    elif provider == "bedrock":
        if not (
            _img_env("bedrock", "generate", "base_url")
            and _img_env("bedrock", "generate", "api_key")
        ):
            return None
    elif provider in {"openai", "openrouter", "gemini", "nvidia", "zai", "meta"}:
        if not _img_env(provider, "generate", "api_key"):
            return None
    elif provider == "grok":
        # Accept image-specific key or shared chat key
        if not (_img_env("grok", "generate", "api_key") or _env("UAGENT_GROK_API_KEY")):
            return None

    return provider, depname


def _image_analysis_model_info() -> tuple[str, str] | None:
    provider = _env_first(["UAGENT_IMG_ANALYSIS_PROVIDER", "UAGENT_PROVIDER"]).lower()
    if provider not in {
        "openai",
        "azure",
        "gemini",
        "vertexai",
        "ollama",
        "deepseek",
    }:
        return None

    if provider == "ollama":
        if _env("UAGENT_PROVIDER").lower() != "ollama":
            return None
        return provider, _env("UAGENT_OLLAMA_DEPNAME", "llama3.3") or "llama3.3"

    include_global = provider in {"openai", "azure"}
    depname = _img_env(provider, "analysis", "depname", include_global=include_global)
    if provider in {"gemini", "vertexai"} and not depname:
        depname = "gemini-4-hydrogen"
    if provider == "deepseek" and not depname:
        depname = "deepseek-flash"
    if not depname:
        return None

    if provider == "azure":
        if not (
            _img_env("azure", "analysis", "base_url", include_global=True)
            and _img_env("azure", "analysis", "api_key", include_global=True)
            and _img_env("azure", "analysis", "api_version", include_global=True)
        ):
            return None
    elif provider == "openai":
        if not _img_env("openai", "analysis", "api_key", include_global=True):
            return None
    elif provider == "deepseek":
        if not _img_env("deepseek", "analysis", "api_key"):
            return None
    elif provider == "gemini":
        if not (
            _img_env("gemini", "analysis", "api_key") or _env("UAGENT_GEMINI_API_KEY")
        ):
            return None
    elif provider == "vertexai":
        if not (
            _img_env("vertexai", "analysis", "api_key")
            or _env("UAGENT_VERTEXAI_API_KEY")
            or _vertexai_iam_configured()
        ):
            return None

    return provider, depname


def _startup_optional_model_infos() -> list[tuple[str, str, str]]:
    infos: list[tuple[str, str, str]] = []
    resolvers = [
        (_("embedding"), _embedding_model_info),
        (_("audio speech"), lambda: _audio_model_info("speech")),
        (_("audio transcribe"), lambda: _audio_model_info("transcribe")),
        (_("image generation"), _image_generation_model_info),
        (_("image analysis"), _image_analysis_model_info),
    ]
    for label, resolver in resolvers:
        try:
            resolved = resolver()
        except Exception:
            resolved = None
        if resolved:
            provider, model = resolved
            infos.append((label, provider, model))
    return infos


def _decision_model_info() -> tuple[str, str]:
    """Describe resolved configuration without creating a decision adapter."""
    provider = get_decision_settings().provider
    default_models = {
        "auto": "-",
        "typesafe": "jev-latest",
        "openrouter": "~typesafe/jev-latest",
        "openai": "gpt-6-luna",
        "google": "gemini-decision-1",
        "laya": "laya-multilingual",
    }
    if provider == "none":
        return provider, "-"
    if provider == "auto":
        model = _env("UAGENT_DECISION_MODEL") or default_decision_model_for_llm(
            _env("UAGENT_PROVIDER")
        )
        return provider, model or default_models[provider]
    model = _env(f"UAGENT_DECISION_{provider.upper()}_DEPNAME")
    return provider, model or default_models[provider]


def build_startup_banner(
    *, core: Any, workdir: str, workdir_source: str, llmcapa_checks: bool = True
) -> str:
    """Build startup info lines as a single text block.

    With ``llmcapa_checks`` False, the two catalog-backed lookups (the
    per-model Responses verdict and the deprecation warning) are skipped:
    the first catalog load parses the whole bundled catalog and must not
    sit on a startup path that has to reach the prompt quickly. The
    Responses verdict then uses the static provider set, and the caller
    surfaces the deprecation warning separately once startup is done.
    """

    lines: list[str] = []

    lines.append(
        _("[INFO] workdir = %(workdir)s (source: %(source)s)")
        % {"workdir": workdir, "source": workdir_source}
    )

    decision_provider, decision_model = _decision_model_info()
    lines.append(
        _("[INFO] %(label)s = %(provider)s; model = %(model)s")
        % {
            "label": _("Decision Provider"),
            "provider": decision_provider,
            "model": decision_model,
        }
    )

    provider = (env_get("UAGENT_PROVIDER", "(unknown)") or "(unknown)").lower()

    if provider == "azure":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core, env_get("UAGENT_AZURE_BASE_URL", "(not set)")
                )
            }
        )
        lines.append(
            _("[INFO] api_version = %(api_version)s")
            % {"api_version": env_get("UAGENT_AZURE_API_VERSION", "(not set)")}
        )
    elif provider in {"openai", "meta"}:
        if provider == "meta":
            val = env_get("UAGENT_META_BASE_URL") or "https://api.meta.ai/v1"
        else:
            val = env_get("UAGENT_OPENAI_BASE_URL") or "https://api.openai.com/v1"
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {"base_url": _normalize_url(core, val)}
        )
    elif provider == "nvidia":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
                    ),
                )
            }
        )
    elif provider == "openrouter":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
                    ),
                )
            }
        )
    elif provider == "perplexity":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_PERPLEXITY_BASE_URL",
                        "https://api.perplexity.ai/orchestrator/v1",
                    ),
                )
            }
        )
    elif provider == "grok":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core, env_get("UAGENT_GROK_BASE_URL", "https://api.x.ai/v1")
                )
            }
        )
    elif provider == "deepseek":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get("UAGENT_DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                )
            }
        )
    elif provider == "zai":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_ZAI_BASE_URL",
                        "https://api.z.ai/api/paas/v4/",
                    ),
                )
            }
        )
    elif provider == "alibaba":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_ALIBABA_BASE_URL",
                        "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    ),
                )
            }
        )
    elif provider == "bedrock":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core, env_get("UAGENT_BEDROCK_BASE_URL", "(not set)")
                )
            }
        )
    elif provider == "ollama":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core, env_get("UAGENT_OLLAMA_BASE_URL", "http://localhost:11434/v1")
                )
            }
        )
    elif provider == "vllm":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get("UAGENT_VLLM_BASE_URL", "http://localhost:8000/v1"),
                )
            }
        )
    elif provider == "muse_inference":
        from ..providers.llm_muse_inference import muse_inference_base_url

        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {"base_url": _normalize_url(core, muse_inference_base_url())}
        )
    elif provider == "mimo":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_MIMO_BASE_URL",
                        "https://api.xiaomimimo.com/v1",
                    ),
                )
            }
        )
    elif provider == "foundry_local":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core, env_get("UAGENT_FOUNDRY_LOCAL_BASE_URL", "(not set)")
                )
            }
        )
    elif provider == "lmstudio":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_LMSTUDIO_BASE_URL",
                        "http://localhost:1234/v1",
                    ),
                )
            }
        )
    elif provider == "hf":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_HF_BASE_URL",
                        "https://router.huggingface.co/v1",
                    ),
                )
            }
        )
    elif provider == "vertexai":
        lines.append(
            _("[INFO] vertexai = project=%(project)s, location=%(location)s")
            % _vertexai_target(core)
        )
    elif provider == "pfn":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_PFN_BASE_URL",
                        "https://api.platform.preferredai.jp/v1",
                    ),
                )
            }
        )
    elif provider == "sakura":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_SAKURA_BASE_URL",
                        "https://api.ai.sakura.ad.jp/v1",
                    ),
                )
            }
        )
    elif provider == "sarashina":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get("UAGENT_SARASHINA_BASE_URL", "https://api.sarashina.ai/v1"),
                )
            }
        )
    elif provider == "together":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_TOGETHER_BASE_URL",
                        "https://api.together.ai/v1",
                    ),
                )
            }
        )
    elif provider == "inception":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_INCEPTION_BASE_URL",
                        "https://api.inceptionlabs.ai/v1",
                    ),
                )
            }
        )
    elif provider == "vercel":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_VERCEL_BASE_URL",
                        "https://gateway.vercel.ai/v1",
                    ),
                )
            }
        )
    elif provider == "novita":
        lines.append(
            _("[INFO] base_url = %(base_url)s")
            % {
                "base_url": _normalize_url(
                    core,
                    env_get(
                        "UAGENT_NOVITA_BASE_URL",
                        "https://api.novita.ai/openai",
                    ),
                )
            }
        )

    for label, opt_provider, model in _startup_optional_model_infos():
        lines.append(
            _("[INFO] %(label)s = %(provider)s; model = %(model)s")
            % {"label": label, "provider": opt_provider, "model": model}
        )

    _use_responses_flag = provider == "meta" or (
        (env_get("UAGENT_RESPONSES", "") or "").lower() in ("1", "true")
    )
    _streaming_flag = (env_get("UAGENT_STREAMING", "") or "").lower() in (
        "1",
        "true",
    )
    _banner_model = ""
    with measure_detail("banner.llmcapa.total"):
        try:
            with measure_detail("banner.llmcapa.import"):
                from ..llmcapa_util import (
                    current_model,
                    deprecated_model_warning,
                    provider_allows_responses_api,
                )

            with measure_detail("banner.llmcapa.current_model"):
                _banner_model = current_model(provider)
                if provider == "foundry_local" and not _banner_model:
                    _banner_model = (
                        env_get("UAGENT_FOUNDRY_LOCAL_DEPNAME", "phi-4-mini")
                        or "phi-4-mini"
                    )
            if provider in {"gemini", "vertexai"} and not _banner_model:
                try:
                    from ..providers.util_providers import get_model_name

                    _banner_model = get_model_name()
                except Exception:
                    pass
            if provider == "lmstudio":
                with measure_detail("banner.llmcapa.lmstudio_endpoint"):
                    from ..providers.llm_lmstudio import responses_endpoint_available

                    _responses_supported = responses_endpoint_available(core)
            elif llmcapa_checks:
                with measure_detail("banner.llmcapa.responses_support"):
                    _responses_supported = provider_allows_responses_api(
                        provider, _banner_model
                    )
            else:
                _responses_supported = provider in RESPONSES_PROVIDERS
            if llmcapa_checks:
                with measure_detail("banner.llmcapa.deprecation"):
                    _dep_warn = deprecated_model_warning(_banner_model, provider)
                    if _dep_warn:
                        lines.append("[WARN] " + _dep_warn)
        except Exception:
            _responses_supported = provider in RESPONSES_PROVIDERS

    _lmstudio_transport = (
        (env_get("UAGENT_LMSTUDIO_TRANSPORT", "") or "").strip().lower()
    )
    try:
        from .tool_discovery import provider_messages_api_enabled

        _messages_api_selected = provider in {
            "openrouter",
            "deepseek",
        } and provider_messages_api_enabled(provider)
    except Exception:
        _messages_api_selected = False
    _bedrock_api_mode = ""
    if provider == "bedrock":
        try:
            from ..providers.bedrock_api_mode import bedrock_api_mode

            _bedrock_api_mode = bedrock_api_mode()
        except Exception:
            _bedrock_api_mode = ""
    if provider == "lmstudio" and _lmstudio_transport == "sdk":
        _mode_msg = _("LM Studio Python SDK (ChatCompletions)")
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif provider in {"gemini", "vertexai"}:
        try:
            from ..providers.gemini_api_mode import gemini_api_mode

            _google_api_mode = gemini_api_mode(_banner_model or None, provider)
        except Exception:
            _google_api_mode = "invalid"
        if provider == "vertexai":
            _mode_msg = (
                "Vertex AI Interactions API"
                if _google_api_mode == "interactions"
                else (
                    "Vertex AI GenerateContent API"
                    if _google_api_mode == "generate_content"
                    else "Invalid UAGENT_GEMINI_API_MODE"
                )
            )
        else:
            _mode_msg = (
                "Gemini Interactions API"
                if _google_api_mode == "interactions"
                else (
                    "Gemini GenerateContent API"
                    if _google_api_mode == "generate_content"
                    else "Invalid UAGENT_GEMINI_API_MODE"
                )
            )
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif provider == "claude":
        _mode_msg = "Anthropic Messages API"
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif _messages_api_selected:
        _mode_msg = (
            "OpenRouter Messages API"
            if provider == "openrouter"
            else "DeepSeek Anthropic Messages API"
        )
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
        _streaming_flag = False
    elif provider == "bedrock" and _bedrock_api_mode == "converse":
        _mode_msg = "Bedrock Converse"
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif provider == "bedrock" and _bedrock_api_mode == "messages":
        _mode_msg = "Bedrock Messages API (InvokeModel)"
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif _use_responses_flag and _responses_supported:
        _mode_msg = _("Responses (UAGENT_RESPONSES is enabled)")
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif _use_responses_flag and provider not in (
        "grok",
        "gemini",
        "claude",
        "vertexai",
    ):
        _mode_msg = _(
            "ChatCompletions (provider '%(provider)s' does not support Responses API)"
        ) % {"provider": provider}
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})
    elif provider not in ("grok", "gemini", "claude", "vertexai"):
        _mode_msg = _("ChatCompletions (UAGENT_RESPONSES is disabled)")
        lines.append("[INFO] " + _("LLM API mode = %(mode)s") % {"mode": _mode_msg})

    lines.append(
        "[INFO] "
        + _("LLM streaming = %(state)s")
        % {"state": _("enabled") if _streaming_flag else _("disabled")}
    )

    if provider in {"bedrock", "vertexai", "azure"}:
        try:
            _auth_method = _provider_auth_method(provider, core)
        except Exception:
            _auth_method = None
        if _auth_method:
            lines.append("[INFO] " + _("auth = %(method)s") % {"method": _auth_method})

    return "\n".join(lines) + "\n"
