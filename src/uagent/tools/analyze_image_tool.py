# tools/analyze_image_tool.py
from __future__ import annotations

from ..auth.provider_credentials import require_env_key_allowed
from ..env_utils import env_get
from ..providers.provider_caps import canonical_provider_name
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


BUSY_LABEL = True


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "analyze_image",
        "description": _(
            "tool.description",
            default="Load an image file and have AI (Vision) describe its contents. Useful for analyzing screenshots or reading charts/tables.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "analyze_image",
                "analyze image",
                "image",
                "picture",
                "photo",
                "diagram",
                "ocr",
                "vision",
            ],
        ),
        "x_search_terms_en": [
            "analyze_image",
            "analyze image",
            "image",
            "picture",
            "photo",
            "diagram",
            "ocr",
            "vision",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "img": {
                    "type": "string",
                    "description": _(
                        "param.img.description",
                        default="Path to the image file to analyze.",
                    ),
                },
                "prompt": {
                    "type": "string",
                    "description": _(
                        "param.prompt.description",
                        default="What you want to know about the image (e. g.",
                    ),
                },
            },
            "required": ["img"],
        },
    },
}

# Hide analyze_image when the main chat path can already attach images
# (Responses-enabled providers, or chat-vision providers with a vision model).
try:
    from uagent.util_tools import provider_allows_chat_vision

    _prov = (env_get("UAGENT_PROVIDER") or "").strip().lower()
    _use_resp = (env_get("UAGENT_RESPONSES", "") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if provider_allows_chat_vision(_prov, use_responses_api=_use_resp):
        TOOL_SPEC = None  # type: ignore[assignment]
except Exception:
    if (env_get("UAGENT_RESPONSES", "") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    ) and (env_get("UAGENT_PROVIDER") or "").strip().lower() in (
        "azure",
        "openai",
        "bedrock",
        "openrouter",
        "ollama",
    ):
        TOOL_SPEC = None  # type: ignore[assignment]


# This tool delegates to a separate vision API.  llama.cpp is not one of its
# backends; its native image input, when supported, is handled by the main
# chat path instead.  Mark unsupported configurations as non-loadable so the
# catalog does not offer a tool that will fail only after execution.
_IMAGE_ANALYSIS_PROVIDERS = {
    "ollama",
    "openai",
    "azure",
    "alibaba",
    "moonshot",
    "gemini",
    "vertexai",
    "deepseek",
    "zai",
}


def is_loadable() -> bool:
    """Check backend availability using the current runtime environment."""
    explicit_provider = canonical_provider_name(
        env_get("UAGENT_IMG_ANALYSIS_PROVIDER") or ""
    )
    # Preserve the historical behavior when no dedicated image provider is
    # configured: the tool can load and report its runtime error.
    if not explicit_provider:
        return True
    return explicit_provider in _IMAGE_ANALYSIS_PROVIDERS


LOAD_DISABLED_REASON = ""


def _env_first(keys: list[str], *, required: bool, default: str = "") -> str:
    for k in keys:
        v = (env_get(k) or "").strip()
        if v:
            require_env_key_allowed(k)
            return v
    if required:
        raise RuntimeError(f"Missing required env var(s): {keys}")
    return default


def _run_tool_impl(args: dict[str, Any]) -> str:
    image_path = str(args.get("img") or "")
    prompt = args.get("prompt")
    if prompt is not None:
        prompt = str(prompt)

    provider = _env_first(
        [
            "UAGENT_IMG_ANALYSIS_PROVIDER",
            "UAGENT_PROVIDER",
        ],
        required=False,
        default="",
    )

    if not provider:
        raise RuntimeError(
            "UAGENT_IMG_ANALYSIS_PROVIDER (or UAGENT_PROVIDER) is required for analyze_image"
        )

    provider_l = canonical_provider_name(provider)

    if provider_l == "ollama":
        from .vision_ollama import analyze_image_ollama

        return analyze_image_ollama(
            image_path=image_path,
            prompt=prompt,
        )

    if provider_l in ("openai", "azure", "alibaba", "moonshot"):
        from .vision_openai import analyze_image_openai

        return analyze_image_openai(
            provider=provider_l,
            image_path=image_path,
            prompt=prompt,
        )

    if provider_l in ("gemini", "vertexai"):
        from .vision_gemini import analyze_image_gemini

        return analyze_image_gemini(
            provider=provider_l,
            image_path=image_path,
            prompt=prompt,
        )

    if provider_l in ("deepseek",):
        from .vision_deepseek import analyze_image_deepseek

        return analyze_image_deepseek(
            image_path=image_path,
            prompt=prompt,
        )

    if provider_l in ("zai",):
        from .vision_zai import analyze_image_zai

        return analyze_image_zai(
            image_path=image_path,
            prompt=prompt,
        )

    raise RuntimeError(f"Unsupported provider: {provider}")


def describe(args: dict[str, Any]) -> str:
    """Describe image analysis without echoing user prompts or file paths."""
    return str(
        _(
            "describe.analyze_image",
            default="Analyze an image: %(img)s",
            img=_("param.img.description", default="image"),
        )
    )


TOOL_DESCRIBER = describe


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: the provider helpers return analysis text (a
    ToolExecutionText when they flag a failure); both become the
    standard envelope with the text in d."""
    raw = _run_tool_impl(args)
    status = getattr(raw, "_uag_execution_status", None)
    text = raw if isinstance(raw, str) else str(raw)
    if status and status != "success":
        mapped = {"timeout": "timeout", "cancelled": "cancelled"}.get(status)
        return make_std_response(
            False, text.splitlines()[0] if text else "", {"text": text}, status=mapped
        )
    return make_std_response(True, text.splitlines()[0] if text else "", {"text": text})
