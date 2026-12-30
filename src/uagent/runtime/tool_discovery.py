"""Provider-neutral boundaries for discovering, selecting, and delivering tools.

Tool origin is metadata, not a delivery decision: MCP/A2A/skills may have
different permission and invocation paths even when their schemas look alike.
Keeping these phases separate prevents the LLM round loop from becoming a tool
catalog again.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Protocol

if TYPE_CHECKING:
    from .capability_resolver import CapabilityResolverPort


class ToolSource(str, Enum):
    BUILTIN = "builtin"
    MCP = "mcp"
    SKILL = "skill"
    A2A = "a2a"
    PROVIDER_NATIVE = "provider_native"


class ToolDeliveryMode(str, Enum):
    LOADED_SPECS = "loaded_specs"
    MANAGEMENT_TOOLS = "management_tools"
    PROVIDER_NATIVE_SEARCH = "provider_native_search"


class ToolDiscoveryMode(str, Enum):
    """Provider-facing decision for how tools are discovered and delivered."""

    SELECTED_SCHEMAS = "selected_schemas"
    LEGACY_CATALOG = "legacy_catalog"
    NATIVE_SEARCH = "native_search"


MANAGEMENT_TOOL_NAMES = frozenset({"tool_catalog", "tool_load", "unload_tool"})

# Recent ``tool_search`` calls of a model, which UAG runs as ``tool_catalog``.
_CLIENT_TOOL_SEARCH_CALLS: deque[str] = deque(maxlen=256)


def note_client_tool_search(call_id: str) -> None:
    """Remember that a ``tool_catalog`` call is the model's own tool search."""
    if call_id and call_id not in _CLIENT_TOOL_SEARCH_CALLS:
        _CLIENT_TOOL_SEARCH_CALLS.append(call_id)


def displayed_tool_name(name: str, call_id: str | None) -> str:
    """The name to show for a call: the one the model used."""
    if name == "tool_catalog" and call_id and call_id in _CLIENT_TOOL_SEARCH_CALLS:
        return "tool_search"
    return name


def provider_messages_api_enabled(provider: str | None) -> bool:
    """Return whether an explicitly selected Anthropic Messages route is active.

    OpenRouter and DeepSeek use OpenAI-compatible clients by default, and
    Bedrock uses the Converse API by default. Their Messages
    endpoints are opt-in so merely adding a Messages capability to
    llmcapa cannot silently change the API used by an existing installation.
    """
    provider_name = (provider or "").strip().lower()
    env_names = {
        "openrouter": "UAGENT_OPENROUTER_API",
        "deepseek": "UAGENT_DEEPSEEK_API",
        "bedrock": "UAGENT_BEDROCK_API",
    }
    env_name = env_names.get(provider_name)
    if not env_name:
        return provider_name in {"claude", "anthropic"}
    try:
        from ..env_utils import env_get

        value = (env_get(env_name) or "").strip().lower()
    except Exception:
        return False
    return value in {"messages", "anthropic", "anthropic_messages"}


def provider_converse_api_enabled(provider: str | None) -> bool:
    """Return whether the Bedrock Converse route is the active route.

    Converse is Bedrock's default route (see
    ``providers.bedrock_api_mode.bedrock_api_mode``); it is active
    unless the Messages or gateway route was explicitly selected. The
    Converse API has no server-side tool search, so discovery on this
    route fails closed to selected schemas.
    """
    if (provider or "").strip().lower() != "bedrock":
        return False
    try:
        from ..providers.bedrock_api_mode import bedrock_api_mode

        return bedrock_api_mode() == "converse"
    except Exception:
        return False


def native_message_api(provider: str | None) -> str:
    """The provider-native message API in use: "messages", "converse" or "".

    Their adapters send the request themselves and return the complete answer.
    An empty result means one of the OpenAI-compatible APIs, or another adapter.
    """
    if provider_converse_api_enabled(provider):
        return "converse"
    return "messages" if provider_messages_api_enabled(provider) else ""


@dataclass(frozen=True)
class ToolDiscoveryDecision:
    """The single discovery decision shared by round and command paths."""

    mode: ToolDiscoveryMode
    reason: str

    @property
    def uses_native_search(self) -> bool:
        return self.mode is ToolDiscoveryMode.NATIVE_SEARCH

    @property
    def uses_legacy_catalog(self) -> bool:
        return self.mode is ToolDiscoveryMode.LEGACY_CATALOG

    @property
    def uses_selected_schemas(self) -> bool:
        return self.mode is ToolDiscoveryMode.SELECTED_SCHEMAS

    def uses_management_bootstrap(self, *, use_responses_api: bool) -> bool:
        """Return whether bootstrap should expose management catalog tools."""

        return self.uses_legacy_catalog or (
            self.uses_native_search and not use_responses_api
        )

    def needs_catalog_steering(self) -> bool:
        """Return whether prompts should steer the model to tool_catalog."""

        return not self.uses_native_search


def get_tool_search_mode(raw: str | None = None, *, provider: str | None = None) -> str:
    """Normalize the user-facing native tool-search mode setting.

    OpenRouter and DeepSeek have separate switches because their provider
    protocols differ from the OpenAI GPT-5.4 tool-search mode. Bedrock is
    deliberately not listed here: its gateway route has always followed
    the shared switch, and the Messages gate reads its own
    UAGENT_BEDROCK_TOOL_SEARCH first (see
    anthropic_messages_tool_search_variant) before falling back to it.
    """

    if raw is None:
        try:
            from ..env_utils import env_get

            env_name = (
                "UAGENT_OPENROUTER_TOOL_SEARCH"
                if (provider or "").strip().lower() == "openrouter"
                else (
                    "UAGENT_DEEPSEEK_TOOL_SEARCH"
                    if (provider or "").strip().lower() == "deepseek"
                    else "UAGENT_GPT54_TOOL_SEARCH"
                )
            )
            raw = env_get(env_name)
        except Exception:
            raw = None
    value = (raw or "").strip().lower()
    if value in {"legacy", "old"}:
        return "legacy"
    if value in {"off", "0", "false", "no"}:
        return "off"
    return "native"


def gemini_interactions_tool_retrieval_enabled(
    provider: str | None, depname: str | None
) -> bool:
    """Return True only when llmcapa documents Gemini Interactions retrieval.

    Gemini's Interactions API uses the same ``tool_search`` capability name as
    other provider APIs, but its transport and request format are different.
    Keep this gate separate from the Responses API discovery decision below.
    Unknown capability data is deliberately treated as unsupported.
    """
    provider_name = (provider or "").strip().lower()
    model_name = (depname or "").strip()
    if provider_name not in {"gemini", "vertexai", "vertex-ai", "google"}:
        return False
    if not model_name:
        return False
    try:
        from ..providers.gemini_api_mode import gemini_api_mode

        if gemini_api_mode(model_name, provider_name) != "interactions":
            return False
    except Exception:
        return False
    try:
        from ..llmcapa_util import get_capability, supports_feature

        feature_value = supports_feature(
            "tool_search", model_name, provider_name, default=None
        )
        if feature_value is not None:
            return feature_value is True
        # Some llmcapa releases expose this provider-native field directly
        # before including it in Capability.supports().
        capability = get_capability(model_name, provider_name)
        return getattr(capability, "supports_tool_search", None) is True
    except Exception:
        return False


def anthropic_messages_tool_search_variant(
    provider: str | None,
    depname: str | None,
    *,
    configured_mode: str | None = None,
) -> str | None:
    """Return a documented Anthropic Messages search variant, if supported.

    This is deliberately separate from the Responses and Gemini Interactions
    routes: Anthropic's Messages API has its own server-tool names and requires
    the complete tool catalog with ``defer_loading`` on deferred definitions.
    Unknown llmcapa details fail closed rather than inferring support from a
    model name.
    """
    provider_name = (provider or "").strip().lower()
    if provider_name not in {"claude", "openrouter", "bedrock"}:
        return None
    model_name = (depname or "").strip()
    if not model_name:
        return None

    if configured_mode is None and provider_name in {"claude", "bedrock"}:
        try:
            from ..env_utils import env_get

            configured_mode = env_get(
                "UAGENT_ANTHROPIC_TOOL_SEARCH"
                if provider_name == "claude"
                else "UAGENT_BEDROCK_TOOL_SEARCH"
            )
        except Exception:
            configured_mode = None
    raw_mode = (configured_mode or "").strip().lower()
    requested_variant = raw_mode if raw_mode in {"bm25", "regex"} else None
    mode = get_tool_search_mode(configured_mode, provider=provider_name)
    if mode in {"off", "0", "false", "no", "legacy", "old"}:
        return None
    if mode not in {"", "native", "auto"}:
        return None

    try:
        from ..llmcapa_util import get_capability, supports_feature

        if (
            supports_feature("tool_search", model_name, provider_name, default=None)
            is not True
        ):
            return None
        capability = get_capability(model_name, provider_name)
        details = getattr(capability, "tool_search", None)
        if isinstance(details, dict):
            execution = details.get("execution")
            surfaces = details.get("api_surfaces")
            variants = details.get("variants")
            extra = details.get("extra")
        else:
            execution = getattr(details, "execution", None)
            surfaces = getattr(details, "api_surfaces", None)
            variants = getattr(details, "variants", None)
            extra = getattr(details, "extra", None)
        if not details:
            return None

        if provider_name == "bedrock" and (
            getattr(capability, "supports_responses_api", None) is True
        ):
            # Model-family check, Bedrock only. The Amazon tool_search
            # profile is provider-level, so it cannot keep the families
            # apart: OpenAI models on Bedrock are served through the
            # Responses endpoint, never InvokeModel Messages. The model's
            # own supports_responses_api flag separates them (True for
            # the OpenAI family, False for Claude models). Only a
            # positive True closes this gate; an absent flag preserves
            # the previous behavior, because the positive Messages
            # evidence below is still required — and every
            # tool-search-capable Bedrock record in llmcapa 0.6.22
            # carries the flag explicitly, so the absent case does not
            # arise there. Other providers are untouched: on OpenRouter
            # the same flag is True for Claude models that its Messages
            # alias legitimately serves.
            return None

        # A profile spanning several surfaces may keep only the
        # cross-surface intersection at the top level and record the
        # per-surface detail under extra (llmcapa's Amazon profile:
        # execution_by_surface / variants_by_surface). Prefer the
        # Messages-surface record when present, so evidence recorded
        # for another surface can neither open nor close this gate.
        if isinstance(extra, Mapping):
            by_surface = extra.get("execution_by_surface")
            if isinstance(by_surface, Mapping) and "messages" in by_surface:
                execution = by_surface.get("messages")
            variants_by_surface = extra.get("variants_by_surface")
            if (
                isinstance(variants_by_surface, Mapping)
                and "messages" in variants_by_surface
            ):
                variants = variants_by_surface.get("messages")

        def _values(value: Any) -> set[str]:
            if isinstance(value, str):
                return {value.strip().lower()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return {str(item).strip().lower() for item in value}
            return set()

        if "server" not in _values(execution) or "messages" not in _values(surfaces):
            return None
        available = _values(variants)
        if provider_name == "openrouter":
            # OpenRouter's Messages alias is regex-only, even if the upstream
            # model also advertises an Anthropic BM25 implementation.
            return "regex" if "regex" in available else None
        if requested_variant is not None:
            return requested_variant if requested_variant in available else None
        if "bm25" in available:
            return "bm25"
        if "regex" in available:
            return "regex"
    except Exception:
        return None


def openrouter_responses_tool_search_variant(
    provider: str | None,
    depname: str | None,
    *,
    configured_mode: str | None = None,
) -> str | None:
    """Return OpenRouter's documented Responses server-tool variant, if allowed."""
    if (provider or "").strip().lower() != "openrouter":
        return None
    model_name = (depname or "").strip()
    if not model_name:
        return None
    if get_tool_search_mode(configured_mode, provider="openrouter") != "native":
        return None

    try:
        from ..llmcapa_util import get_capability, supports_feature

        if (
            supports_feature("tool_search", model_name, "openrouter", default=None)
            is not True
        ):
            return None
        capability = get_capability(model_name, "openrouter")
        detail = getattr(capability, "tool_search", None)
        if detail is None:
            return None

        def values(name: str) -> set[str]:
            value = (
                detail.get(name)
                if isinstance(detail, Mapping)
                else getattr(detail, name, None)
            )
            if isinstance(value, str):
                return {value.strip().lower()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return {str(item).strip().lower() for item in value}
            return set()

        if "server" not in values("execution"):
            return None
        if "responses" not in values("api_surfaces"):
            return None
        if "regex" not in values("variants"):
            return None
        return "regex"
    except Exception:
        return None
    return None


def deepseek_messages_tool_search_enabled(
    provider: str | None,
    depname: str | None,
    *,
    configured_mode: str | None = None,
) -> bool:
    """Return True for DeepSeek Flash's client-executed Messages deferral."""
    if (provider or "").strip().lower() != "deepseek":
        return False
    model_name = (depname or "").strip()
    if not model_name or not provider_messages_api_enabled("deepseek"):
        return False
    if get_tool_search_mode(configured_mode, provider="deepseek") != "native":
        return False
    try:
        from ..env_utils import env_get

        if (env_get("UAGENT_EMBEDDED") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            return False
        from .execution_broker import current_sandbox_enabled

        if current_sandbox_enabled():
            return False
    except Exception:
        pass

    try:
        from ..llmcapa_util import get_capability, supports_feature

        if (
            supports_feature("tool_search", model_name, "deepseek", default=None)
            is not True
        ):
            return False
        capability = get_capability(model_name, "deepseek")
        detail = getattr(capability, "tool_search", None)
        if detail is None:
            return False

        def values(name: str) -> set[str]:
            value = (
                detail.get(name)
                if isinstance(detail, Mapping)
                else getattr(detail, name, None)
            )
            if isinstance(value, str):
                return {value.strip().lower()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return {str(item).strip().lower() for item in value}
            return set()

        return "client" in values("execution") and "messages" in values("api_surfaces")
    except Exception:
        return False


def deepseek_responses_tool_search_enabled(
    provider: str | None,
    depname: str | None,
    *,
    configured_mode: str | None = None,
) -> bool:
    """Return True for DeepSeek's client-executed Responses tool search."""
    if (provider or "").strip().lower() != "deepseek":
        return False
    model_name = (depname or "").strip()
    if not model_name:
        return False
    if get_tool_search_mode(configured_mode, provider="deepseek") != "native":
        return False
    try:
        from ..env_utils import env_get

        if (env_get("UAGENT_EMBEDDED") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            return False
        from .execution_broker import current_sandbox_enabled

        if current_sandbox_enabled():
            return False
    except Exception:
        # The ordinary non-sandbox route is still resolved from model metadata
        # when the optional host execution policy is unavailable.
        pass

    try:
        from ..llmcapa_util import get_capability, supports_feature

        if (
            supports_feature("tool_search", model_name, "deepseek", default=None)
            is not True
        ):
            return False
        capability = get_capability(model_name, "deepseek")
        detail = getattr(capability, "tool_search", None)
        if detail is None:
            return False

        def values(name: str) -> set[str]:
            value = (
                detail.get(name)
                if isinstance(detail, Mapping)
                else getattr(detail, name, None)
            )
            if isinstance(value, str):
                return {value.strip().lower()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return {str(item).strip().lower() for item in value}
            return set()

        return "client" in values("execution") and "responses" in values("api_surfaces")
    except Exception:
        return False


def meta_responses_tool_search_enabled(
    provider: str | None,
    depname: str | None,
    *,
    configured_mode: str | None = None,
) -> bool:
    """Return True for Meta's hosted Responses tool search.

    Meta's Model API runs the search server-side (hosted): the request
    declares a ``tool_search`` tool and marks deferred function tools with
    ``defer_loading``; the API returns the loaded definitions in the same
    response. Unknown llmcapa evidence fails closed.
    """
    if (provider or "").strip().lower() != "meta":
        return False
    model_name = (depname or "").strip()
    if not model_name:
        return False
    if get_tool_search_mode(configured_mode, provider="meta") != "native":
        return False
    try:
        from ..llmcapa_util import get_capability, supports_feature

        if (
            supports_feature("tool_search", model_name, "meta", default=None)
            is not True
        ):
            return False
        capability = get_capability(model_name, "meta")
        detail = getattr(capability, "tool_search", None)
        if detail is None:
            return False

        def values(name: str) -> set[str]:
            value = (
                detail.get(name)
                if isinstance(detail, Mapping)
                else getattr(detail, name, None)
            )
            if isinstance(value, str):
                return {value.strip().lower()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return {str(item).strip().lower() for item in value}
            return set()

        return "server" in values("execution") and "responses" in values("api_surfaces")
    except Exception:
        return False


def bedrock_responses_tool_search_enabled(
    provider: str | None,
    depname: str | None,
    *,
    configured_mode: str | None = None,
    base_url: str | None = None,
) -> bool:
    """Return True for client-executed tool search on Bedrock's Responses route.

    Bedrock's official OpenAI-compatible Responses endpoints
    (bedrock-runtime / bedrock-mantle) serve OpenAI models with
    client-executed tool search only; hosted search is unavailable there.
    The gateway route accepts any base URL, so besides
    positive llmcapa evidence for the Responses surface with client
    execution, the configured endpoint must be identified as the official
    one (see bedrock_official_responses_endpoint). The model's record
    must also mark it as a Responses-API model: the Amazon tool_search
    profile is provider-level, and without that family check the gate
    would open for Claude models too, which these endpoints do not
    serve. Claude models, unknown endpoints, and missing records fail
    closed. The opt-in Messages route is untouched: it resolves its
    search through anthropic_messages_tool_search_variant instead. The
    default Converse route also fails closed here: this gate describes
    the gateway route's Responses surface only, and Converse has no
    tool search at all.
    """
    if (provider or "").strip().lower() != "bedrock":
        return False
    model_name = (depname or "").strip()
    if not model_name:
        return False
    if provider_messages_api_enabled("bedrock"):
        return False
    if provider_converse_api_enabled("bedrock"):
        return False
    try:
        from ..env_utils import env_get

        dedicated_mode = env_get("UAGENT_BEDROCK_TOOL_SEARCH")
    except Exception:
        dedicated_mode = None
    if dedicated_mode:
        # The dedicated Bedrock switch is read first; the shared switch
        # is only the fallback when it is unset (the #754 convention).
        configured_mode = dedicated_mode
    if get_tool_search_mode(configured_mode, provider="bedrock") != "native":
        return False
    try:
        from ..providers.bedrock_api_mode import bedrock_official_responses_endpoint

        if not bedrock_official_responses_endpoint(base_url):
            return False
    except Exception:
        return False
    try:
        from ..llmcapa_util import get_capability, supports_feature

        if (
            supports_feature("tool_search", model_name, "bedrock", default=None)
            is not True
        ):
            return False
        capability = get_capability(model_name, "bedrock")
        if getattr(capability, "supports_responses_api", None) is not True:
            # Model-family check: the Amazon tool_search profile is
            # provider-level, so without this the gate would also open
            # for Claude models, which Bedrock's OpenAI-compatible
            # Responses endpoints do not serve. The model's own
            # supports_responses_api flag separates the families (True
            # for the OpenAI family, False for Claude models). This gate
            # requires positive evidence throughout, so an absent flag
            # fails closed like every other missing record here.
            return False
        detail = getattr(capability, "tool_search", None)
        if detail is None:
            return False

        def raw(name: str) -> Any:
            return (
                detail.get(name)
                if isinstance(detail, Mapping)
                else getattr(detail, name, None)
            )

        def lowered(value: Any) -> set[str]:
            if isinstance(value, str):
                return {value.strip().lower()}
            if isinstance(value, (tuple, list, set, frozenset)):
                return {str(item).strip().lower() for item in value}
            return set()

        if "responses" not in lowered(raw("api_surfaces")):
            return False
        # The Amazon profile records execution per surface under
        # extra.execution_by_surface: Messages also allows server
        # execution, while Responses is client-only. Prefer the
        # per-surface record when present so Messages evidence can
        # never enable the Responses route.
        executions = lowered(raw("execution"))
        extra = raw("extra")
        by_surface = (
            extra.get("execution_by_surface") if isinstance(extra, Mapping) else None
        )
        if isinstance(by_surface, Mapping) and "responses" in by_surface:
            executions = lowered(by_surface.get("responses"))
        return "client" in executions
    except Exception:
        return False


def anthropic_messages_tool_search_variant_from_environment() -> str | None:
    """Resolve Anthropic Messages tool search for the active provider/model."""
    try:
        from ..env_utils import env_get
        from ..llmcapa_util import current_model

        provider = (env_get("UAGENT_PROVIDER") or "").strip().lower()
        model = current_model(provider) if provider else ""
        if provider in {"openrouter", "bedrock"} and not provider_messages_api_enabled(
            provider
        ):
            return None
        return anthropic_messages_tool_search_variant(provider, model)
    except Exception:
        return None


def gemini_interactions_tool_retrieval_enabled_from_environment() -> bool:
    """Resolve Gemini tool retrieval from the active provider/model settings."""
    try:
        from ..env_utils import env_get
        from ..llmcapa_util import current_model

        provider = (env_get("UAGENT_PROVIDER") or "").strip().lower()
        if not provider:
            return False
        model = current_model(provider)
        return gemini_interactions_tool_retrieval_enabled(provider, model)
    except Exception:
        return False


def resolve_tool_discovery_from_environment(
    *,
    provider: str | None = None,
    depname: str | None = None,
    use_responses_api: bool | None = None,
    capability_resolver: CapabilityResolverPort | None = None,
) -> ToolDiscoveryDecision:
    """Resolve discovery using the common environment policy.

    Callers may provide values already resolved by a round. When omitted,
    this function reads only discovery-related settings and does not create a
    provider client.
    """

    try:
        from ..env_utils import env_get
    except Exception:

        def env_get(*_args: Any, **_kwargs: Any) -> str:
            return ""

    provider_name = (provider or env_get("UAGENT_PROVIDER") or "").strip().lower()
    if depname is None:
        try:
            from ..llmcapa_util import current_model

            depname = current_model(provider_name)
        except Exception:
            depname = ""
    model_name = (depname or "").strip()

    if use_responses_api is None:
        raw_responses = (env_get("UAGENT_RESPONSES") or "").strip().lower()
        if raw_responses in {"1", "true", "yes", "on"}:
            from .capability_resolver import responses_api_explicit_enabled

            use_responses_api = responses_api_explicit_enabled(
                provider_name,
                model_name,
                resolver=capability_resolver,
            )
        elif raw_responses in {"0", "false", "no", "off"}:
            use_responses_api = False
        else:
            from .capability_resolver import responses_api_auto_enabled

            use_responses_api = responses_api_auto_enabled(
                provider_name,
                model_name,
                resolver=capability_resolver,
            )

    return resolve_tool_discovery(
        provider=provider_name,
        depname=model_name,
        use_responses_api=bool(use_responses_api),
        configured_mode=get_tool_search_mode(provider=provider_name),
        capability_resolver=capability_resolver,
    )


def messages_tool_search_enabled_from_environment() -> bool:
    """Return whether the selected Messages route has native/client deferral."""
    try:
        from ..env_utils import env_get
        from ..llmcapa_util import current_model

        provider = (env_get("UAGENT_PROVIDER") or "").strip().lower()
        if not provider_messages_api_enabled(provider):
            return False
        model = current_model(provider) if provider else ""
        if provider == "deepseek":
            return deepseek_messages_tool_search_enabled(provider, model)
        return anthropic_messages_tool_search_variant(provider, model) is not None
    except Exception:
        return False


def select_tool_specs_for_discovery(
    decision: ToolDiscoveryDecision,
    *,
    legacy_specs: list[dict[str, Any]] | None,
    native_specs: list[dict[str, Any]] | None,
    selected_specs: Any,
) -> Any:
    """Select the already-built provider surface for one discovery decision."""

    if decision.uses_legacy_catalog:
        return legacy_specs
    if decision.uses_native_search:
        return native_specs
    return selected_specs


def resolve_tool_discovery(
    *,
    provider: str,
    depname: str,
    use_responses_api: bool,
    configured_mode: str | None = None,
    capability_resolver: CapabilityResolverPort | None = None,
) -> ToolDiscoveryDecision:
    """Resolve native search, legacy catalog, or selected schemas once.

    Native search is fail-closed and requires a Responses route plus positive
    ``tool_search`` evidence from the selected capability resolver.
    """

    provider_name = (provider or "").strip().lower()
    mode = (configured_mode or "native").strip().lower()
    if provider_name == "bedrock":
        # The dedicated Bedrock switch is read first and overrides the
        # shared switch (the bedrock_responses_tool_search_enabled
        # convention). It must be resolved here, before the early mode
        # checks below: callers pass the shared UAGENT_GPT54_TOOL_SEARCH
        # value in as configured_mode, so a dedicated "native" would
        # otherwise lose to a shared "off" and discovery would return
        # selected schemas while the request builder enables native
        # search on that narrowed set.
        try:
            from ..env_utils import env_get

            dedicated_mode = env_get("UAGENT_BEDROCK_TOOL_SEARCH")
        except Exception:
            dedicated_mode = None
        if dedicated_mode and str(dedicated_mode).strip():
            mode = get_tool_search_mode(str(dedicated_mode), provider="bedrock")
    if mode in {"off", "0", "false", "no"}:
        return ToolDiscoveryDecision(ToolDiscoveryMode.SELECTED_SCHEMAS, "disabled")
    if not use_responses_api:
        return ToolDiscoveryDecision(
            ToolDiscoveryMode.SELECTED_SCHEMAS, "responses_api_disabled"
        )
    if (
        provider_name == "openrouter"
        and mode == "native"
        and capability_resolver is None
        and openrouter_responses_tool_search_variant(
            provider_name, depname, configured_mode=mode
        )
        is None
    ):
        # A caller-supplied resolver is authoritative for this decision. The
        # default path still requires OpenRouter's documented wire variant.
        return ToolDiscoveryDecision(
            ToolDiscoveryMode.SELECTED_SCHEMAS, "tool_search_unavailable"
        )
    if mode in {"legacy", "old"} and provider_name in {"openrouter", "deepseek"}:
        return ToolDiscoveryDecision(ToolDiscoveryMode.LEGACY_CATALOG, "legacy_mode")
    if provider_name == "deepseek":
        if not deepseek_responses_tool_search_enabled(
            provider_name, depname, configured_mode=mode
        ):
            return ToolDiscoveryDecision(
                ToolDiscoveryMode.SELECTED_SCHEMAS, "tool_search_unavailable"
            )
    try:
        if capability_resolver is None:
            from .capability_resolver import CapabilityResolver

            capability_resolver = CapabilityResolver()
        snapshot = capability_resolver.resolve(
            provider_name, depname, transport="responses"
        )
        tool_search = getattr(snapshot, "tool_search", None)
    except Exception:
        tool_search = None
    if tool_search is None or not tool_search.is_native_allowed():
        return ToolDiscoveryDecision(
            ToolDiscoveryMode.SELECTED_SCHEMAS, "tool_search_unavailable"
        )
    if mode in {"legacy", "old"}:
        return ToolDiscoveryDecision(ToolDiscoveryMode.LEGACY_CATALOG, "legacy_mode")
    if provider_name == "bedrock":
        # This decision governs the Responses route only. Client-executed
        # tool search runs there solely on Bedrock's official
        # OpenAI-compatible endpoints for models whose llmcapa record
        # covers the Responses surface with client execution; the gate
        # checks both the endpoint identity and the record. Everything
        # else keeps failing closed: the Amazon profile's Messages
        # evidence describes the opt-in InvokeModel route
        # (UAGENT_BEDROCK_API=messages), whose tool search resolves
        # through anthropic_messages_tool_search_variant instead.
        if bedrock_responses_tool_search_enabled(
            provider_name, depname, configured_mode=mode
        ):
            return ToolDiscoveryDecision(ToolDiscoveryMode.NATIVE_SEARCH, "native_mode")
        return ToolDiscoveryDecision(
            ToolDiscoveryMode.SELECTED_SCHEMAS, "tool_search_unavailable"
        )
    return ToolDiscoveryDecision(ToolDiscoveryMode.NATIVE_SEARCH, "native_mode")


@dataclass(frozen=True)
class ToolCandidate:
    """One discoverable tool, without granting it execution permission."""

    name: str
    description: str
    source: ToolSource
    schema: Mapping[str, Any]
    loaded: bool = False
    executable: bool = True
    permission_scope: str = "default"
    delivery_hint: str | None = None


class CapabilityCatalog(Protocol):
    """Read-only source of candidates; it must not load or execute tools."""

    def discover(self, query: str = "") -> tuple[ToolCandidate, ...]: ...


@dataclass(frozen=True)
class ToolSelection:
    """Policy result. Delivery and execution remain separate decisions."""

    selected: tuple[ToolCandidate, ...]
    used_fallback: bool = False


class ToolSelectionPolicy:
    """Select candidates deterministically while preserving management tools."""

    def __init__(self, management_names: Iterable[str] = ()) -> None:
        self._management_names = frozenset(management_names)

    def select(
        self, candidates: Iterable[ToolCandidate], names: Iterable[str] | None = None
    ) -> ToolSelection:
        candidates_tuple = tuple(candidates)
        requested = None if names is None else frozenset(name for name in names if name)
        selected = tuple(
            candidate
            for candidate in candidates_tuple
            if candidate.executable
            and (
                candidate.name in self._management_names
                or requested is None
                or candidate.name in requested
            )
        )
        # A zero-hit query intentionally fails open for the legacy catalog path.
        if requested and not any(item.name in requested for item in selected):
            return ToolSelection(
                tuple(item for item in candidates_tuple if item.executable),
                used_fallback=True,
            )
        return ToolSelection(selected)


@dataclass(frozen=True)
class ToolDelivery:
    mode: ToolDeliveryMode
    tool_specs: tuple[Mapping[str, Any], ...]
    selected_names: tuple[str, ...]


class ToolDeliveryStrategy:
    """Turn an approved selection into provider input, never tool execution."""

    def deliver(
        self,
        selection: ToolSelection,
        *,
        native_search: bool = False,
    ) -> ToolDelivery:
        candidates = selection.selected
        if native_search:
            return ToolDelivery(
                mode=ToolDeliveryMode.PROVIDER_NATIVE_SEARCH,
                tool_specs=tuple(item.schema for item in candidates),
                selected_names=tuple(item.name for item in candidates),
            )
        mode = (
            ToolDeliveryMode.MANAGEMENT_TOOLS
            if all(item.name in MANAGEMENT_TOOL_NAMES for item in candidates)
            else ToolDeliveryMode.LOADED_SPECS
        )
        return ToolDelivery(
            mode=mode,
            tool_specs=tuple(item.schema for item in candidates),
            selected_names=tuple(item.name for item in candidates),
        )


def tool_discovery_debug_enabled() -> bool:
    """True when the opt-in tool-discovery diagnostic is enabled.

    Set UAGENT_DEBUG_TOOL_DISCOVERY=1 to record each round's
    discovery decision (see record_tool_discovery_debug). Off by
    default; the round path pays only this env check.
    """
    try:
        from ..env_utils import env_get

        raw = env_get("UAGENT_DEBUG_TOOL_DISCOVERY")
    except Exception:
        return False
    return (raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _tool_discovery_debug_path() -> Any:
    from ..utils.paths import get_log_dir

    return get_log_dir() / "tool_discovery.jsonl"


def record_tool_discovery_debug(
    decision: ToolDiscoveryDecision,
    *,
    provider: str = "",
    depname: str = "",
    use_responses_api: bool = False,
    tool_names: Iterable[str] = (),
    where: str = "",
    session_id: str = "",
) -> None:
    """Append one JSON line describing a round's discovery decision.

    Opt-in only (UAGENT_DEBUG_TOOL_DISCOVERY=1); a no-op otherwise.
    The record carries the decision mode and reason plus whether
    tool_catalog was among the sent tools, so a round where the
    model called tool_catalog unexpectedly can be checked after
    the fact: native rounds never send it, other modes may.
    """
    if not tool_discovery_debug_enabled():
        return
    try:
        import json
        import time

        names = list(tool_names)
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "session_id": session_id,
            "where": where,
            "provider": provider,
            "model": depname,
            "use_responses_api": bool(use_responses_api),
            "mode": decision.mode.value,
            "reason": decision.reason,
            "tool_count": len(names),
            "catalog_sent": "tool_catalog" in names,
        }
        path = _tool_discovery_debug_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass
