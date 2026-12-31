"""Text embeddings through the configured embedding provider.

One implementation for every caller: the semantic-search tools
(``tools/semantic_search_files_tool.py``) and the AG-UI endpoint for
SDK clients (``a2a/agui_embeddings.py``).  The provider, model and
credentials come from ``UAGENT_EMBEDDING_PROVIDER`` (default:
``UAGENT_PROVIDER``) and ``UAGENT_<PROVIDER>_EMBEDDING_*``.

A call may carry many texts.  They are split over as many provider
requests as needed, and the vectors come back in input order.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from .auth.provider_credentials import (
    CredentialDeniedError,
    get_provider_api_key,
    require_provider_key_allowed,
)
from .env_utils import env_get
from .lazy_import import lazy_module

requests = lazy_module("requests")

ALLOWED_PROVIDERS = frozenset(
    {
        "openai",
        "azure",
        "bedrock",
        "openrouter",
        "ollama",
        "nvidia",
        "gemini",
        "vertexai",
    }
)
_DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "azure": "https://api.openai.com/v1",
    "bedrock": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://localhost:11434/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
}

# What one provider request may carry.  Gemini accepts 100 texts; the
# character bound keeps a request under OpenAI's 300,000-token total.
REQUEST_MAX_TEXTS = 100
REQUEST_MAX_CHARS = 200_000
_CONNECT_TIMEOUT_SECONDS = 10


def _read_timeout(texts: list[str]) -> int:
    """A local model without a GPU can take seconds for each text."""
    return 30 + 3 * len(texts)


class EmbeddingError(RuntimeError):
    """The embedding call failed.

    ``status_code`` is the provider's HTTP status when it answered with
    an error, else ``None``.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class EmbeddingNotConfiguredError(EmbeddingError):
    """No usable embedding provider, model or credential is set."""


@dataclass(frozen=True)
class EmbeddingResult:
    provider: str
    model: str
    vectors: list[list[float]]
    # None when the provider did not report it for every request.
    input_tokens: int | None = None


def embedding_provider() -> str:
    """The configured provider key, read on each call."""
    raw = env_get("UAGENT_EMBEDDING_PROVIDER") or env_get("UAGENT_PROVIDER") or ""
    return raw.strip().lower()


def _embedding_env(provider: str, suffix: str, *, default: str = "") -> str:
    key = f"UAGENT_{provider.upper()}_EMBEDDING_{suffix.upper()}"
    value = env_get(key)
    if suffix == "api_key":
        value = value or get_provider_api_key(provider) or env_get("UAGENT_API_KEY")
        if value:
            require_provider_key_allowed(provider)
    elif not value and provider == "openai" and suffix == "base_url":
        value = env_get("UAGENT_OPENAI_BASE_URL")
    return (value or default).strip()


def resolve_embedding_config(provider: str | None = None) -> dict[str, Any]:
    """The request settings of ``provider``; empty when incomplete or refused."""
    try:
        return _resolve_embedding_config(provider)
    except CredentialDeniedError:
        return {}


def _resolve_embedding_config(provider: str | None) -> dict[str, Any]:
    provider = embedding_provider() if provider is None else provider
    if provider not in ALLOWED_PROVIDERS:
        return {}

    cfg: dict[str, Any] = {"provider": provider}

    if provider == "azure":
        base_url = _embedding_env(provider, "base_url")
        api_key = _embedding_env(provider, "api_key")
        api_version = _embedding_env(provider, "api_version")
        depname = _embedding_env(provider, "depname")
        if not (base_url and api_key and api_version and depname):
            return {}
        cfg.update(
            {
                "base_url": base_url,
                "api_key": api_key,
                "api_version": api_version,
                "depname": depname,
                "endpoint": base_url.rstrip("/")
                + f"/openai/deployments/{depname}/embeddings?api-version={api_version}",
                "headers": {"Content-Type": "application/json", "api-key": api_key},
                "payload_base": {},
            }
        )
        return cfg

    if provider in {"gemini", "vertexai"}:
        api_key = _embedding_env(provider, "api_key")
        depname = _embedding_env(provider, "depname")
        if not depname:
            return {}
        if not api_key:
            from .providers.util_providers import vertexai_iam_configured

            if provider != "vertexai" or not vertexai_iam_configured():
                return {}
        cfg.update({"api_key": api_key, "depname": depname})
        return cfg

    base_url = _embedding_env(
        provider, "base_url", default=_DEFAULT_BASE_URLS[provider]
    )
    api_key = _embedding_env(provider, "api_key")
    depname = _embedding_env(provider, "depname")
    if not depname:
        return {}
    if provider != "ollama" and not api_key:
        return {}

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    cfg.update(
        {
            "base_url": base_url,
            "api_key": api_key,
            "depname": depname,
            "endpoint": base_url.rstrip("/") + "/embeddings",
            "headers": headers,
            "payload_base": {"model": depname},
        }
    )
    return cfg


def _check_model(provider: str, model: str) -> None:
    """Refuse a model llmcapa knows is not an embedding model."""
    try:
        from .llmcapa_util import check_embedding_support

        error = check_embedding_support(model, provider or None)
    except Exception:
        return
    if error:
        raise EmbeddingNotConfiguredError(error)


def _request_groups(texts: Sequence[str]) -> Iterator[list[str]]:
    group: list[str] = []
    chars = 0
    for text in texts:
        if group and (
            len(group) >= REQUEST_MAX_TEXTS or chars + len(text) > REQUEST_MAX_CHARS
        ):
            yield group
            group, chars = [], 0
        group.append(text)
        chars += len(text)
    if group:
        yield group


def _vector(value: Any) -> list[float]:
    if not isinstance(value, (list, tuple)) or not value:
        raise EmbeddingError("Embedding response did not contain a vector")
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        raise EmbeddingError("Embedding response did not contain a vector") from None


def _embed_openai_compatible(
    cfg: dict[str, Any], texts: list[str]
) -> tuple[list[list[float]], int | None]:
    payload = dict(cfg["payload_base"])
    # A single text goes as a plain string, the form every
    # OpenAI-compatible server accepts.
    payload["input"] = texts[0] if len(texts) == 1 else texts
    try:
        response = requests.post(
            str(cfg["endpoint"]),
            json=payload,
            headers=dict(cfg["headers"]),
            timeout=(_CONNECT_TIMEOUT_SECONDS, _read_timeout(texts)),
        )
    except Exception as exc:
        # The exception text can carry the endpoint; its type is enough.
        raise EmbeddingError(f"Embedding request failed: {type(exc).__name__}") from exc
    if response.status_code >= 400:
        raise EmbeddingError(
            f"Embedding provider returned HTTP {response.status_code}",
            status_code=response.status_code,
        )
    try:
        data = response.json()
    except ValueError:
        raise EmbeddingError("Embedding response was not JSON") from None

    if not isinstance(data, dict):
        raise EmbeddingError("Embedding response did not contain a vector")
    rows = data.get("data")
    if not rows and len(texts) == 1 and "embedding" in data:
        rows = [data]
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise EmbeddingError("Embedding response did not contain a vector")
    if len(rows) != len(texts):
        raise EmbeddingError(
            f"Embedding response had {len(rows)} vectors for {len(texts)} texts"
        )
    # The rows are matched by ``index`` when they carry a complete set;
    # servers that leave it out answer in input order.
    indexes = [row.get("index") for row in rows]
    if all(isinstance(i, int) for i in indexes) and set(indexes) == set(
        range(len(rows))
    ):
        rows = sorted(rows, key=lambda row: row["index"])

    usage = data.get("usage")
    tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    return (
        [_vector(row.get("embedding")) for row in rows],
        tokens if isinstance(tokens, int) else None,
    )


def _gemini_embedder(cfg: dict[str, Any]) -> Callable[[list[str]], list[list[float]]]:
    try:
        from google import genai
    except ImportError:
        raise EmbeddingError(
            "google-genai package is required for gemini/vertexai embeddings"
        ) from None
    if cfg["provider"] == "vertexai":
        from .providers.util_providers import vertexai_tool_client_kwargs

        client = genai.Client(**vertexai_tool_client_kwargs(cfg["api_key"]))
    else:
        client = genai.Client(api_key=cfg["api_key"])

    def request(contents: Any) -> list[list[float]]:
        try:
            response = client.models.embed_content(
                model=cfg["depname"], contents=contents
            )
        except Exception as exc:
            code = getattr(exc, "code", None)
            code = code if isinstance(code, int) else None
            detail = f"HTTP {code}" if code else type(exc).__name__
            raise EmbeddingError(
                f"Embedding request failed: {detail}", status_code=code
            ) from exc
        rows = getattr(response, "embeddings", None) or []
        return [_vector(row.values) for row in rows]

    def embed(texts: list[str]) -> list[list[float]]:
        # Vertex AI models differ in how many texts one request takes.
        if len(texts) > 1 and cfg["provider"] == "gemini":
            vectors = request(texts)
            if len(vectors) == len(texts):
                return vectors
            # Some models fold a list into one combined vector; ask
            # for each text on its own instead.
        vectors = []
        for text in texts:
            rows = request(text)
            if not rows:
                raise EmbeddingError("Embedding response did not contain a vector")
            vectors.append(rows[0])
        return vectors

    return embed


def embed_texts(
    texts: Sequence[str], *, config: dict[str, Any] | None = None
) -> EmbeddingResult:
    """Embed ``texts``; the vectors are in input order.

    All or nothing: a failed request raises :class:`EmbeddingError`.
    """
    cfg = resolve_embedding_config() if config is None else config
    if not cfg:
        raise EmbeddingNotConfiguredError("Embedding config is not set")
    provider, model = str(cfg["provider"]), str(cfg["depname"])
    _check_model(provider, model)

    vectors: list[list[float]] = []
    if provider in {"gemini", "vertexai"}:
        embed = _gemini_embedder(cfg)
        for group in _request_groups(texts):
            vectors.extend(embed(group))
        return EmbeddingResult(provider, model, vectors)

    counts: list[int | None] = []
    for group in _request_groups(texts):
        group_vectors, tokens = _embed_openai_compatible(cfg, group)
        vectors.extend(group_vectors)
        counts.append(tokens)
    known = [count for count in counts if count is not None]
    total = sum(known) if known and len(known) == len(counts) else None
    return EmbeddingResult(provider, model, vectors, total)
