# Provider Runtime Registry

Every request to a chat model goes through the provider runtime registry
(`providers/runtime_registry.py`). It covers streaming and non-streaming Chat
Completions, Responses, tool calls, structured output, and multimodal inputs.
The older round implementation was removed on 2026-12-30, and with it the
switches `UAGENT_PROVIDER_REGISTRY`, `UAGENT_PROVIDER_REGISTRY_RESPONSES`,
`UAGENT_PROVIDER_REGISTRY_TOOLS`, `UAGENT_PROVIDER_REGISTRY_INCEPTION` and
`UAGENT_ROUND_ORCHESTRATOR`. They have no effect.

For a failed or empty OpenAI/Azure Responses reply, set
`UAGENT_DEBUG_OPENAI_RUNTIME=1` to emit metadata-only diagnostics to stderr.
The diagnostics include event types and text lengths, never prompt or response
content.

The registry also projects the existing OpenAI/Azure generation options:

- reasoning effort, including one budgeted quality retry for
  `UAGENT_REASONING=auto`;
- `UAGENT_VERBOSITY` for Responses;
- clamped `UAGENT_MAX_TOKENS` and Chat `UAGENT_TOP_P`;
- OpenAI-only `UAGENT_OPENAI_FAST_MODE` (`service_tier=fast`);
- Responses `context_management` compaction and explicit `tool_choice=auto`.

Hugging Face, llama.cpp, MiniMax and Sakura use `CollectedChatRuntime`. It asks for one complete reply instead of a stream, sends no
`reasoning_effort` (llama.cpp gets its own thinking switch), defaults the
temperature to 0.2, and passes malformed tool arguments on so the model can
correct them.

DeepSeek, MiMo, Novita, Together, Vercel and Z.AI use `ReasoningChatRuntime` for
Chat Completions. Their adapters (`llm_deepseek.py`, `llm_novita.py`,
`llm_together.py`, `llm_vercel.py`, `llm_zai.py`) still build the request
options. Replies are streamed, reasoning is shown while it arrives,
and `UAGENT_REASONING=auto` does not repeat a weak answer. With translation
enabled the answer is not streamed, so only the translated text is shown.

The tests compare whole turns with recorded ones (`tests/recorded_rounds.py`).
They were recorded with the older implementation before its removal.

Both runtimes read the stream or the reply in a thread, so
Stop does not wait for a silent provider, and both keep the reasoning in the
conversation, where Web and VS Code read it.

`project_messages_for_provider` sends the reasoning back where the provider's
documentation asks for it: all of it to DeepSeek, and that of replies with tool
calls to MiMo and Z.AI. DeepSeek and MiMo answer 400 without it. The others do
not get it.

DeepSeek uses the Responses API by default (llmcapa lists it for its models).
Its replies are stored with their raw output items, and the next request repeats
them with the reasoning; see `tests/test_deepseek_registry.py`.

With native tool search the request offers every tool, also those that are not
loaded yet because the session started with another model. OpenRouter, DeepSeek
and Bedrock get the complete history with the raw search items. With
`UAGENT_GPT54_TOOL_SEARCH=legacy` the local catalog chooses the tools.

Claude uses `ClaudeRuntime`. It calls `claude_chat_with_tools`, which still
converts the conversation, chooses the tools, thinking and cache options, and
leaves out an option that a model refuses. Claude answers in one piece, and
`UAGENT_REASONING=auto` does not repeat a weak answer.
The tool-loop guards stop a repeating Claude, except in its `computer` actions.

Gemini and Vertex AI use `GeminiRuntime`. It calls `gemini_chat_with_tools`,
which serves both Google APIs, tries other Vertex AI regions, and shows text and
thoughts while they arrive. `providers/gemini_round.py` holds what a round knows
beyond one request: the cached content, the repairs of a refused conversation or
thinking level, and the `tool_catalog` call for a model that only sent thoughts.
A stream that fails before the answer starts is an error and not an answer, and
the tool-loop guards apply, except to `computer` actions.

`ClaudeRuntime` also serves the Messages API of OpenRouter, DeepSeek and Bedrock
(`UAGENT_OPENROUTER_API`, `UAGENT_DEEPSEEK_API` or `UAGENT_BEDROCK_API` set to
`messages`). `ConverseRuntime` serves the Converse API, the default of Bedrock,
through `bedrock_converse_chat_with_tools`. `tool_discovery.native_message_api`
tells which of them a provider uses.

## Failures and retries

The rules for provider failures are in `runtime/round_error_recovery.py`:

- 429 and 5xx: wait (`Retry-After` or backoff) and repeat, up to
  `UAGENT_429_MAX_RETRIES`;
- a stale `previous_response_id`: repeat once with the full history;
- context overflow: repeat once with less history;
- a model without tools or reasoning, or without the requested Responses
  effort: repeat without it, or with the nearest effort;
- tool calls without a result that the provider refuses: repeat without them;
- earlier replies without the reasoning that the provider wants back: repeat, and
  continue the session, without reasoning;
- a certificate error: recreate the client and repeat once;
- a connection failure, a failure inside the stream, or an empty reply: repeat
  once.

Other errors, such as a 400 or a refused key, end the round at once.

A fault in UAG's own code is shown as an `[LLM Error]` and ends the round.

Without a usable credential store the round identifiers use a key that lasts as
long as the process, logged as `llm.workspace_key_unavailable`.

Stop does not wait for a silent provider: the request and the stream are read
in a thread (`UAGENT_LLM_IN_THREAD`), see `providers/stream_reader.py`.

With `UAGENT_LMSTUDIO_TRANSPORT=sdk` the LM Studio SDK runs the tools within one
request. Such a request is not repeated after an unexpected error or an empty
reply, and it starts no more tools after Stop.

The reviewer request of Auto-Pilot runs on the registry with a state of its own
(`runtime/judgment_core.py`). It does not continue the stored response of the
conversation, and its answer is neither stored nor shown; Auto-Pilot prints the
verdict.

## Reasoning effort

`UAGENT_REASONING=auto` is handled by the registry with one
budgeted quality retry when its initial effort produces an unusable answer.

For the current integration state and the remaining work, see
[UAG refactoring candidates](plans/uag-refactoring-proposals.md).
