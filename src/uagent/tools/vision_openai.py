# -*- coding: utf-8 -*-
"""vision_openai.py

Image analysis backend for OpenAI/Azure OpenAI (Chat Completions).

This module is used by tools/analyze_image_tool.py when UAGENT_RESPONSES is OFF.

Notes:
- Uses OpenAI SDK (OpenAI/AzureOpenAI).
- Sends the image as a data URL (base64) in the standard OpenAI multimodal format.
"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any

from ..auth.provider_credentials import (
    get_provider_api_key,
    require_env_key_allowed,
    require_provider_key_allowed,
)
from ..env_utils import env_get
from ..providers.provider_caps import canonical_provider_name
from .i18n_helper import make_tool_translator
from ..runtime.tool_execution_result import ToolExecutionText

_ = make_tool_translator(__file__)


def _image_file_to_data_url(path: str, *, max_bytes: int = 10_000_000) -> str:
    p = Path(str(path))
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(
            _("err.image_not_found", default="image file not found: {path}").format(
                path=path
            )
        )

    size = p.stat().st_size
    if size > int(max_bytes):
        raise ValueError(
            _(
                "err.image_too_large",
                default="image file too large: {size} bytes (limit={max_bytes})",
            ).format(size=size, max_bytes=int(max_bytes))
        )

    mt, _enc = mimetypes.guess_type(str(p))
    mime_type = mt or "application/octet-stream"

    data = p.read_bytes()
    b64 = base64.b64encode(data).decode("ascii")
    return "data:{mime_type};base64,{b64}".format(mime_type=mime_type, b64=b64)


def _env_first(keys: list[str], *, default: str = "") -> str:
    for k in keys:
        v = (env_get(k) or "").strip()
        if v:
            require_env_key_allowed(k)
            return v
    return default


def _img_env(provider: str, mode: str, name: str, *, default: str = "") -> str:
    """Resolve image env vars with fallback to main provider env vars.

    Example (provider=openai, mode=analysis, name=depname):
      - UAGENT_OPENAI_IMG_ANALYSIS_DEPNAME
      - UAGENT_OPENAI_DEPNAME
    """

    p = provider.strip().upper()
    m = mode.strip().upper()
    n = name.strip().upper()
    value = _env_first(
        [
            f"UAGENT_IMG_{m}_{n}",
            f"UAGENT_{p}_IMG_{m}_{n}",
            f"UAGENT_{p}_{n}",
        ],
        default=default,
    )
    if n == "API_KEY":
        if value:
            require_provider_key_allowed(provider)
        else:
            value = get_provider_api_key(provider) or ""
    return value


def _record_tool_error(exc: BaseException, *, provider: str, model: str) -> None:
    # No span marking here: the exception re-raises to the centralized
    # tool runner, whose tool.failed event marks the execute_tool span.
    try:
        from ..runtime.llm_error_log import record_tool_error

        record_tool_error(provider=provider, model=model, error=exc)
    except Exception:
        # Diagnostics must never interfere with tool error handling.
        pass


def analyze_image_openai(
    *,
    provider: str,
    image_path: str,
    prompt: str | None,
) -> str:
    """Analyze an image using OpenAI/Azure OpenAI Chat Completions."""

    provider_l = canonical_provider_name(provider)
    if provider_l not in ("openai", "azure", "alibaba", "moonshot"):
        raise RuntimeError(
            _(
                "err.unsupported_provider",
                default="Unsupported provider for analyze_image (chat): {provider!r}",
            ).format(provider=provider)
        )

    try:
        from openai import AzureOpenAI, OpenAI
    except Exception as e:
        raise RuntimeError(
            _(
                "err.import_openai",
                default="Failed to import openai package: {err}",
            ).format(err=repr(e))
        )

    text = (prompt or "").strip() or _(
        "prompt.default",
        default="Please describe this image in detail.",
    )
    data_url = _image_file_to_data_url(image_path)

    # Provider-specific client + model
    if provider_l == "azure":
        base_url = _img_env("azure", "analysis", "base_url") or _env_first(
            [
                "UAGENT_AZURE_BASE_URL",
            ]
        )
        api_key = _img_env("azure", "analysis", "api_key") or _env_first(
            [
                "UAGENT_AZURE_API_KEY",
            ]
        )
        api_version = _img_env("azure", "analysis", "api_version") or _env_first(
            [
                "UAGENT_AZURE_API_VERSION",
            ]
        )
        model = _img_env("azure", "analysis", "depname") or _env_first(
            [
                "UAGENT_AZURE_DEPNAME",
            ]
        )
        if not (base_url and api_key and api_version and model):
            raise RuntimeError(
                _(
                    "err.missing_env.azure",
                    default=(
                        "Missing required env vars for azure image analysis. "
                        "Need base_url/api_key/api_version/model (UAGENT_AZURE_* or UAGENT_AZURE_IMG_ANALYSIS_*)."
                    ),
                )
            )
        client = AzureOpenAI(
            azure_endpoint=base_url,
            api_key=api_key,
            api_version=api_version,
        )
    else:
        if provider_l == "alibaba":
            api_key = _img_env("alibaba", "analysis", "api_key") or _env_first(
                ["UAGENT_ALIBABA_API_KEY", "UAGENT_OPENAI_API_KEY"]
            )
            base_url = (
                _img_env("alibaba", "analysis", "base_url")
                or env_get("UAGENT_ALIBABA_BASE_URL")
                or "https://dashscope.aliyuncs.com/compatible-mode/v1"
            )
            model = env_get("UAGENT_IMG_ANALYSIS_DEPNAME") or "qwen-vl-max"
            if not api_key:
                raise RuntimeError(
                    _(
                        "vision.alibaba_missing_env",
                        default=(
                            "Missing required env vars for alibaba image analysis. "
                            "Need api_key/model (UAGENT_ALIBABA_*)."
                        ),
                    )
                )
        elif provider_l == "moonshot":
            api_key = _img_env("moonshot", "analysis", "api_key") or _env_first(
                ["UAGENT_MOONSHOT_API_KEY", "UAGENT_OPENAI_API_KEY"]
            )
            base_url = (
                _img_env("moonshot", "analysis", "base_url")
                or env_get("UAGENT_MOONSHOT_BASE_URL")
                or "https://api.moonshot.cn/v1"
            )
            model = _img_env("moonshot", "analysis", "depname") or _env_first(
                ["UAGENT_MOONSHOT_DEPNAME"], default="kimi-k3.1-pro"
            )
            if not (api_key and model):
                raise RuntimeError(
                    _(
                        "vision.moonshot_missing_env",
                        default=(
                            "Missing required env vars for moonshot image analysis. "
                            "Need api_key/model (UAGENT_MOONSHOT_*)."
                        ),
                    )
                )
        else:  # openai
            api_key = _img_env("openai", "analysis", "api_key") or _env_first(
                ["UAGENT_OPENAI_API_KEY"]
            )
            base_url = (
                _img_env("openai", "analysis", "base_url")
                or env_get("UAGENT_OPENAI_BASE_URL")
                or "https://api.openai.com/v1"
            )
            model = _img_env("openai", "analysis", "depname") or _env_first(
                ["UAGENT_OPENAI_DEPNAME"], default="gpt-6-luna"
            )
        client = OpenAI(api_key=api_key, base_url=base_url)

    # Chat Completions multimodal
    try:
        from uagent.llmcapa_util import (
            check_vision_support,
            vision_completion_max_tokens,
        )

        vision_err = check_vision_support(model, provider)
        if vision_err:
            return ToolExecutionText(
                _("vision.error_prefix", default="[ERROR] {error}", error=vision_err),
                status="failed",
            )
        max_tokens = vision_completion_max_tokens(model, provider, default=1024)
    except Exception:
        max_tokens = 1024

    try:
        from uagent.providers.simple_chat import create_simple_chat

        resp = create_simple_chat(
            client,
            provider=provider,
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": text},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            max_tokens=max_tokens,
            temperature=0.0,
        )
    except Exception as e:
        _record_tool_error(e, provider=provider_l, model=model)
        raise

    out: Any = None
    try:
        out = resp.choices[0].message.content
    except Exception:
        out = None

    return ToolExecutionText(
        (str(out or "").strip())
        or _("warn.empty_response", default="[WARN] empty response")
    )
