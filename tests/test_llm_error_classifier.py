from uagent.runtime.llm_error_classifier import LLMErrorClassifier


class _Error(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: object | None = None,
    ) -> None:
        self.status_code = status_code
        self.body = body
        super().__init__(message)


def test_classifies_context_overflow_with_retry_request() -> None:
    result = LLMErrorClassifier().classify(_Error("context window exceeds maximum"))

    assert result.kind == "context_overflow"
    assert result.retry_request().reason == "context_overflow"


def test_classifies_openai_context_length_exceeded_code() -> None:
    error = _Error(
        "Bad Request",
        status_code=400,
        body={"error": {"code": "context_length_exceeded"}},
    )

    result = LLMErrorClassifier().classify(error)

    assert result.kind == "context_overflow"
    assert result.status_code == 400
    assert result.retry_request().reason == "context_overflow"


def test_classifies_stale_continuation_and_feature_fallback() -> None:
    classifier = LLMErrorClassifier()

    stale = classifier.classify(_Error("previous_response_id response not found"))
    vllm_missing_response = classifier.classify(
        _Error("Response with id 'resp_123' not found.", status_code=404)
    )
    feature = classifier.classify(
        _Error("model does not support tools", status_code=400)
    )

    assert stale.kind == "stale_continuation"
    assert vllm_missing_response.kind == "stale_continuation"
    assert feature.kind == "unsupported_feature"
    assert feature.retry_request().reason == "feature_fallback"


def test_classifies_structured_transport_metadata() -> None:
    result = LLMErrorClassifier().classify(_Error("busy", status_code=429))

    assert result.kind == "transport"
    assert result.status_code == 429


class _JsonResponse:
    """Response double whose payload is only reachable via ``json()``."""

    def __init__(self, payload: object) -> None:
        self._payload = payload
        self.text = ""
        self.status_code = 400

    def json(self) -> object:
        return self._payload


class _ResponseError(RuntimeError):
    def __init__(self, message: str, response: _JsonResponse) -> None:
        self.response = response
        super().__init__(message)


def test_classifies_structured_code_from_response_json_only() -> None:
    # The code is not present in the message or the response text, so only
    # the structured-field check can classify this error.
    error = _ResponseError(
        "Bad Request",
        _JsonResponse({"error": {"code": "context_length_exceeded"}}),
    )

    result = LLMErrorClassifier().classify(error)

    assert result.kind == "context_overflow"
    assert result.status_code == 400


def test_classifies_anthropic_prompt_too_long() -> None:
    error = _Error(
        "prompt is too long: 213462 tokens > 200000 maximum",
        status_code=400,
        body={
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "message": "prompt is too long: 213462 tokens > 200000 maximum",
            },
        },
    )

    result = LLMErrorClassifier().classify(error)

    assert result.kind == "context_overflow"
    assert result.retry_request().reason == "context_overflow"


def test_classifies_bedrock_maximum_input_length() -> None:
    error = _Error(
        "ValidationException: This model's maximum input length is 200000 "
        "tokens. However, you requested 200001 tokens.",
        status_code=400,
    )

    assert LLMErrorClassifier().classify(error).kind == "context_overflow"


def test_classifies_llama_cpp_available_context_size() -> None:
    error = _Error(
        "the request exceeds the available context size, try increasing "
        "the context length (num_ctx)",
        status_code=400,
    )

    assert LLMErrorClassifier().classify(error).kind == "context_overflow"


def test_generic_invalid_request_is_not_context_overflow() -> None:
    error = _Error(
        "invalid_request_error: messages: text content blocks must be non-empty",
        status_code=400,
        body={
            "type": "error",
            "error": {"type": "invalid_request_error", "message": "bad request"},
        },
    )

    assert LLMErrorClassifier().classify(error).kind == "unknown"
