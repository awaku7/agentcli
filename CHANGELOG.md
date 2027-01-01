## [0.8.54] - 2027-01-01

### Added

- Let a message sent during a response join it in the full-screen CLI, the GUI and the Web UI. The response goes on, and the model reads the message after the running tools finish. A message that the response did not take runs as the next turn.
- Show a message until it is used, and let the user stop the response and send it now, keep it for the next turn, or take it back for editing. In the CLI these are Enter or `y`, `n` and Esc.
- Keep the Web input area usable during a response. Only the person who started a turn can add to it; a message from someone else in the room runs as that person's next turn.

### Changed

- Keep the text of a reply that the user stopped, with a mark that it is incomplete, so the model can continue from there. Before, it was lost to the model.

### Fixed

- Fix Grok requests through the xAI SDK failing with "got an unexpected keyword argument 'instructions'".
- Make Grok work in sub-agents, and over REST (`UAGENT_GROK_USE_XAI_SDK=0`, or without `xai-sdk`).
- Make Z.AI requests with the reasoning setting work without `zai-sdk`.

## [0.8.53] - 2027-01-01

### Changed

- Read up to 1 MB of a response in `fetch_url` by default instead of 4,000 bytes, so ordinary pages and JSON documents are no longer cut off. The length of the returned text is unchanged.

### Fixed

- Say that the response was cut off, and how to read more, when `fetch_url` cannot parse incomplete JSON.
- Return the answer of the right turn to a local message in the Web UI when the next turn starts at once.

## [0.8.52] - 2026-12-31

### Added

- Align AG-UI usage and sub-agent events with upstream, and publish background sub-agent job lifecycle events through AG-UI.

### Changed

- Show when GUI commands are waiting for the agent or for an answer to a question; explain when the agent is not running.

### Fixed

- Prevent duplicate or late sub-agent job notices after an AG-UI run ends, and mask secrets in sub-agent lifecycle results.

## [0.8.51] - 2026-12-31

### Added

- Extend `UAGENT_` environment variable aliases and setup options across provider and tool settings. Use Vertex AI project credentials for tools that do not have their own API key.
- Explain empty or truncated model replies, including which output limit was reached, instead of silently ending the turn.

### Changed

- Keep the output token budget independent of verbosity and retain the verbosity instruction across compacted rounds.
- Update third-party license notices.

### Fixed

- Validate the region entered for a Bedrock profile, show the actual DeepSeek temperature default, and ignore Vertex AI location when API-key authentication is used without a project.
- Read the UCP cache lifetime only when the cache is used.

## [0.8.50] - 2026-12-31

### Changed

- Store each session message once, remove unused records and convert and shrink existing stores once at startup, reducing duplication and store growth.
- Use the browser's time zone for Web turn time context and local times for past sessions in prompts. Measure elapsed session age in UTC for consistent results across time-zone changes.

### Fixed

- Keep the existing profile and report the error when a profile rebuild fails; make rebuild errors visible in the profile UI.
- Send the token-limit parameter accepted by newer OpenAI models.

## [0.8.49] - 2026-12-31

### Fixed

- Pass a tool call whose arguments are not valid JSON to the executor, so the model is told what is wrong and can correct it. A call without a name is left out, two calls that share an ID both run, and a call of the Responses API whose ID arrives late is announced under its final ID.
- Keep the extension of a file with a Japanese name uploaded to the Web UI or attached to a room. The type of an image is now taken from its content, so an image with a wrong or missing extension is sent under the right type. A long attachment name is shortened without losing its extension.
- Show in the chat why a model request failed. An image that the provider refuses is taken out of the history, so later requests of the room do not fail.

## [0.8.48] - 2026-12-30

### Added

- Add `stat_test` to compare groups, describe columns and compute correlations. It takes the same data as `forecast` and returns the statistic, p-value, effect size, confidence interval and assumption checks. The method follows the shape of the data, and `scipy` joins the test extra.

### Changed

- Remove the older round path. Every provider runs through the provider registry, and `UAGENT_PROVIDER_REGISTRY`, its `_RESPONSES`, `_TOOLS` and `_INCEPTION` variants, and `UAGENT_ROUND_ORCHESTRATOR` no longer have an effect. A fault in UAG's own code now shows as `[LLM Error]` and ends the turn.
- Run OS timer jobs by the path of `scheduled_launch.py`, so timers also work in a copy run from a source folder.
- Show a tool search that UAG runs for DeepSeek as `tool_search` in the console, the tool that the model used.
- Remove the unused `PyMuPDF` dependency.

### Fixed

- Start OS timers from the UAG that set them, and report failures. A timer that the OS never started is reported too, and a failed run leaves the reason, shown once by the running or next CLI or GUI.
- Show why the model request of an OS timer failed.
- Keep the payloads of overdue jobs that the OS can still start. Only on Windows, whose task gives up on a missed start after seven days, is an overdue payload taken as a job that never started.
- Restore settings that only the older round path read: `UAGENT_STOP`, `UAGENT_SEED`, `UAGENT_FREQUENCY_PENALTY`, `UAGENT_PRESENCE_PENALTY` and `UAGENT_REASONING_EFFORT` for Grok, and `UAGENT_OPENROUTER_FALLBACK_MODELS`.
- Give Grok and Inception the nearest reasoning effort that they know, and pass structured output to the xAI SDK in its own form.
- Use a credential key that lasts as long as the process when the credential store cannot be used, instead of moving every round to the older path.
- Read a provider answer that arrives without the SDK's `output_text`.
- Send a tool that DeepSeek found in two searches only once. The duplicate definition made DeepSeek reject every request with 400 "Tool names must be unique", so the session failed on every later message.

## [0.8.47] - 2026-12-30

### Added

- Resume the conversation that set an OS timer when the timer fires, and continue it in the open conversation.
- Add message timestamps and elapsed-break context to prompts, with an explanation for Gemini's cached system prompt.

### Changed

- Show OS timer due times in the user's local time zone.

### Fixed

- Keep the timer's conversation and working folder when it resumes, and show only the timer request in the delivered message.
- Read a conversation only after it has been acquired when the user opens it.

## [0.8.46] - 2026-12-29

### Added

- List CLI and GUI sessions in the history of a local Web, and open them. The session continues as a copy, so the original stays when the Web room expires. Only a Web that is bound to `127.0.0.1` with the sandbox off does this, and not behind a proxy.
- Show the files attached to a user's own messages in Web.

### Changed

- No longer create the default policy file. Without it, uag runs without rules, as with the file `{}` that earlier versions created; those files keep working. If a file with rules disappears while uag is running, tool calls are still refused.
- Apply `provider/<name>: deny` also to API keys that are set for a single feature, such as image generation or embeddings.
- Wait before trying a failed `llmcapa` update again: an hour at first, up to a day. It was tried at every start, which made starts slow without a network.
- Keep the cached tool list when you change a setting that does not affect it.
- Install `python-dateutil`, `msoffcrypto-tool` and Pillow when a tool first needs them, instead of when the tool list is loaded.

### Fixed

- Cancel OPC UA subscriptions on the server when you unsubscribe, and list the active ones. The list was always empty.
- Load the logs, memory and profile when you open them from the Web sidebar. They looked empty until you clicked the tab again.
- Show why a change to memory or the profile failed in Web, and keep the typed text.
- Show the times of Web sessions in local time. The session log showed "Invalid Date".
- Fix `excel_ops` and `recalc_excel` failing right after `msoffcrypto-tool` was installed.
- Restrict Web attachments to files uploaded by their own room, and show only that room's files outside local use.
- Recognize files on messages loaded from the store and ignore attachment paths that cannot identify a real file.
- Keep uploaded images out of the chat socket payload.
- Name sent images and rebuild the profile in local Web.
- Make browsers check for an updated UI after an update.
- Preserve Mermaid edge paths in high-contrast mode.
- List worktrees only while no other worktree is being removed.

## [0.8.45] - 2026-12-29

### Added

- Add a read-only API that lets UAG Admin show the enterprise policy of a UAG Web process, with warnings about settings that have no effect. It is off until you run `uag admin export --policy` and import the file in UAG Admin, or set `UAGENT_MANAGEMENT_POLICY_READ_TOKEN`. Update UAG Admin first, because older versions reject the file. See `docs/UAG_ADMIN_HISTORY_INTEGRATION.md`.

### Changed

- No longer create the file named by `UAGENT_POLICY_FILE`. If it is missing, uag starts with a warning but refuses tool calls and provider API keys, and leaves plugins off. To run without rules, create the file with the content `{}`. The default file is still created.
- Apply `credentials` rules such as `provider/openai: deny` to provider API keys. They were documented but had no effect. If you already deny a provider that you use, its LLM calls are now refused. Restart uag after adding a rule, because a running session keeps its key.
- Show why `uag admin export` failed and what to do about it, instead of only the exception type.
- Translate the messages and option help of `uag admin export`, and the messages about a missing, unreadable, or denying enterprise policy, into the 37 supported languages besides English.

### Fixed

- Keep refusing tool calls when a policy file with rules disappears while uag is running. It was replaced by an empty file, which allowed everything.
- Refuse credentials, including provider API keys, while the policy file cannot be read. A broken file turned the rules for A2A credentials off.
- Refuse a waiting tool call when the order of `mcp_servers` rules changes before you approve it, as for other policy changes.
- Notice changes to a policy file whose path in `UAGENT_POLICY_FILE` starts with `~`. Rules for credentials, MCP servers, and plugins kept their old state until a restart.
- End `uag admin export` with a clear message when `.env.sec` cannot be decrypted. Some causes ended in a traceback.

## [0.8.43] - 2026-12-28

### Added

- Label sessions with characteristic keywords instead of waiting for an LLM-generated summary at exit. Collect terms in the background across languages and rank topic matches for session resume with BM25.
- Automatically return final answers to local peer work requests, and report when a peer fails, is interrupted, or exits.

### Changed

- Extract terms from long messages in the background, keep session keywords current, and finish queued indexing without requiring another message. Match tool names exactly when resuming sessions.

### Fixed

- Read Web request answers only from their own turn, report prompt-hook rejections and stopped or failed rounds accurately, and use the latest turn for duplicate requests.
- Enforce room file boundaries for attachments and start local messaging in rooms created through the API.

## [0.8.42] - 2026-12-27

### Added

- Make several changes at the same time. When a request holds two to four changes that each take real work and do not build on each other, the model notices it by itself: one agent works on each in a copy of your files, and the results are put into your files, uncommitted, when all have ended. Changes that overlap are left to the main agent, and stopping the turn changes nothing. This needs a Git repository with at least one commit and uses more tokens than one change after another. To switch it off, write into `AGENTS.md` that `parallel_edits` is not to be used.
- Draw the full-screen CLI again with Ctrl+L.

### Changed

- `ucp_identity` only reports whether a business offers account linking. It no longer calls endpoints that are not in the UCP specification, and its `mode`, `redirect_uri`, and `link_id` arguments are gone.

### Fixed

- Keep the progress of browser and package downloads out of the full-screen CLI, where it garbled the screen.
- Include sub-agents in the session's token totals. If you use sub-agents, the totals are higher than before.
- Give a sub-agent every tool its permission level allows, even if the main agent has not loaded it yet.
- A2A: let sub-agents use their tools. Every call was refused as no longer authorized.
- UCP: report a declined payment as an error with the business's reason, instead of asking to continue in the browser.
- UCP: keep the buyer when a checkout is made from a cart, and the line IDs when a cart is updated.
- Record sub-agents that you stop as cancelled in OpenTelemetry traces, not as errors.

## [0.8.41] - 2026-12-26

### Added

- Load the instruction files and rules of a subfolder when a tool uses a file there. Rules in `.uag/rules/` and `.claude/rules/` can name the files they are for with `paths`.
- Give the project's instruction files to sub-agents. This adds their length to the input of each sub-agent call; a role can opt out with `"project_instructions": false`.
- Add `:instructions` to show which instruction files the model has, and why others were not loaded.
- Send attached PDFs directly to Gemini models on Vertex AI, so that figures and layout are not lost.
- Add an Outlook calendar tool for Windows.
- A2A: add `POST /agui/embeddings`, `POST /agui/chunks`, and `GET /agui/tools` for SDK clients, and let `POST /agui/run` run one tool without a model. A holder of the bearer token can now call tools directly, under the same policies and confirmations as an agent's call.

### Changed

- Read instruction files in the order and scope Claude Code uses, with `AGENTS.md` first. A project that has `AGENTS.md` no longer loads `CLAUDE.md`; set `UAGENT_INSTRUCTION_FILES=agents-md-and-claude-md` to load both. `@` imports from outside the project need `:skills trust`.
- Index whole sentences for semantic search and embed them in batches. If you use semantic search, run `index_files` again; indexes made by earlier versions are not used.
- Wait up to 60 seconds, instead of 10, for the OS keyring at startup, and say so while waiting. `UAGENT_KEYRING_TIMEOUT` changes the limit.
- Require `uag-envsec` 0.1.3. Startup upgrades an older version unless `UAGENT_AUTO_INSTALL` is off.
- `:cont` resumes only sessions of the current working directory. Use `:logs --global` and `:load` for others.

### Fixed

- Never overwrite a `.env.sec` that could not be read, and keep comments and settings of other programs when saving one.
- Order sessions by their last message, so that `:sessions prune --keep` no longer deletes the session used last.
- Tell the model the new directory and its instruction files after `:cd` or `change_workdir`.
- `:reload` also applies changed and deleted instruction files, and in a Web room reads those of the room's directory.
- Try a file again when semantic search could not index it, instead of marking it as indexed, and report the reason.
- Show help text for completions of commands that start with a colon.

## [0.8.40] - 2026-12-25

### Added

- Let OpenAI models with `video_read` support read attached videos over the Responses API. Local tools are paused for the turn that brings the video and return with the next question.

### Changed

- Run every chat provider, Auto-Pilot's reviewer, and the LM Studio SDK transport on the shared provider registry, with the same retry rules for failed requests.
- Offer every tool to models with native tool search, even when the session started with another model.

### Fixed

- Keep Claude's thinking out of the answer, the conversation history, and output files on the Claude and Bedrock Converse APIs.
- Send reasoning back to DeepSeek and MiMo, which could refuse requests that combine reasoning and tools, and keep it for Sarashina.
- Apply `UAGENT_REASONING=off` to DeepSeek over the Responses API.
- Use Vertex AI's own model data and try another region after a 404.
- Restore Computer Use and the web search and compaction notices for the Responses API.
- Translate the text of replies that also call tools, so that a conversation no longer mixes languages.
- Let Stop interrupt a provider that sends nothing.
- A2A: report the provider's reason when a turn fails without an answer.
- List only folders that are plugins, not the folders Claude Code keeps for itself.

## [0.8.39] - 2026-12-24

### Fixed

- Prevent A2A from continuing a response that belongs to a different conversation.

## [0.8.38] - 2026-12-24

### Added

- Load project instruction files automatically without prompting, and clarify which loader options depend on the prompt.
- Allow switching GUI sessions while a question is open.

## [0.8.37] - 2026-12-24

### Fixed

- Preserve the original text and multimodal message content when restoring or resuming sessions, and display session titles as text rather than message parts.
- Correct high-contrast focus and selected-session readability in the GUI.
- Ignore default zero coordinates when a city is provided for weather lookup.

## [0.8.36] - 2026-12-24

### Added

- Add the `muse_inference` provider for Meta's local muse-inference engine (Muse Glimmer).
- GUI: add a session sidebar, a header bar, a "New session" button, and a dark theme; format answers, fold reasoning and tool traces, and use Noto fonts, which are downloaded when missing.
- Add `:sessions new` to the CLI and GUI to start a fresh session without restarting.
- Show token counts in the Web UI and GUI, and report them to AG-UI and editor clients.
- Report the end of background commands to the model and to AG-UI clients in A2A.
- Add a read-only Outlook MAPI tool for Windows.

### Changed

- `uag setup --cli` always saves settings to the encrypted `.env.sec` and removes an existing plain-text `.env` once they are saved.
- Session PDFs use a readable layout by default. Use `--full` for every message verbatim and `--max` for the number of messages.
- Raise the minimum `llmcapa` version to `0.6.29` and synchronize the source-checkout fallback floor.
- Rewrite the README and the Windows quick start, add a documentation index, translate the Tool Creator Guide in full, and complete the Japanese developer guide.

### Fixed

- GUI: keep output lines, multi-line input history, and pending attachments that were being lost, and stop pulling the view down while the reader has scrolled up.
- Restart the GUI when an upgraded PySide6 cannot load in the running process.
- Keep the "all" answer for `change_workdir` after the move, and say in the prompt when that answer stops applying.
- Stream image edits in `img2img` when `stream` is requested.
- Show the context size reported by the model during tool loops instead of an estimate.
- Web UI: correct mistranslated labels and the detection of Traditional Chinese and European Portuguese.

## [0.8.35] - 2026-12-23

### Added

- Update the MXC sandbox SDK to 1.3.0 and add a one-step Windows check with Linux and Windows integration coverage.

### Changed

- Expand sandbox acceptance checks for everyday commands, HTTPS behavior, desktop limits, worker startup, and task-list handling; document MXC SDK data handling and shorten Unix socket paths.

### Fixed

- Improve Windows sandbox worker startup and allow slower Windows probes more time to complete.

## [0.8.34] - 2026-12-23

### Changed

- Raise the minimum `llmcapa` version to `0.6.28` and synchronize the source-checkout fallback floor.
- Prefer Open-Meteo for weather data, fall back to wttr.in when unavailable, and use Nominatim when Open-Meteo cannot geocode a city.

## [0.8.33] - 2026-12-21

### Added

- Make the A2A MXC sandbox opt-in.

### Changed

- Include `seatbelt_smoke.mjs` in the MXC helper package data.

### Fixed

- Isolate external content in A2A host-execution mode, and advertise tools and stage attachments when running in host mode.
- Clarify how receivers can reply to delivered local-messaging requests.

## [0.8.32] - 2026-12-21

### Added

- Add A2A `/agui` endpoints for settings, logs, tool enablement, memory CRUD, profile management, and project/room memories, including principal-scoped `/agui/me/memories`.
- Stream image-generation progress through AG-UI `image_progress` events.
- Add local-messaging status requests and deliver work requests to host status handlers and Web private rooms.

### Changed

- Run A2A agent tasks under the configured memory principal, preserve project roles, and capture the startup workdir for workspace-project fallback.
- Raise the minimum `llmcapa` version to `0.6.26` and keep the source-checkout fallback floor synchronized.
- Expand Bedrock setup, credential, and tool-search documentation; require `mdformat` in the release workflow.

### Fixed

- Synchronize JSONL memory writers, resolve stable IDs for legacy memories, and avoid directory reconciliation for identities without verified groups.
- Isolate profile-rebuild session stores, serialize settings mutations, and reject enabling tools when no sandbox backend exists.
- Improve local-request handling across GUI, Web, and A2A, and dispatch commands entered at the instruction-file prompt correctly.

## [0.8.31] - 2026-12-20

### Changed

- Raise the minimum `llmcapa` version to `0.6.25`.
- Update the release skill to handle user-approved pre-existing changes safely before continuing the release workflow.

## [0.8.30] - 2026-12-20

### Added

- Route Bedrock through the Converse API by default, with `global.openai.gpt-6-luna` as the default model.
- Stream `exec` tool output, add background execs with auto-slicing, and deliver exec completion notices to the LLM.

### Changed

- Raise the minimum `llmcapa` version to `0.6.24` and align the startup version check.
- Bedrock Converse prompt caching now follows llmcapa's per-model prompt-cache records: a model recorded as not supporting explicit cache points on the Converse route is sent none, and the TTL and checkpoint fields are clamped to the recorded values. Models without a record keep the previous retry-based behavior.

### Fixed

- Show the resolved Bedrock route and configured auth method in the startup banner; scope the Bedrock API key to its client and honor it on the Messages route.
- Make `bash_exec` and `pwsh_exec` dynamically loadable.
- Adapt Modbus client calls to pymodbus 3.16 and OPC UA scan reads to asyncua 2.x.
- Check `at` daemon prerequisites for OS schedules, and warn about pending timers at shutdown.
- Align the UCP client with the 2026-04-08 specification (payments, fulfillment, checkout line IDs, Idempotency-Key).

## [0.8.28] - 2026-12-17

### Added

- Add client-side tool search for Meta Responses models and Bedrock Responses and Messages APIs, including an opt-in Bedrock Messages InvokeModel route.
- Support per-surface `llmcapa` tool-search records and Bedrock-compatible tool discovery.

### Changed

- Raise the minimum `llmcapa` version to `0.6.22` and align the startup version check.
- Preserve eager computer-use discovery and coordinate mixed tool-search/computer-use interactions; prepare auxiliary Bedrock Messages calls with the selected region and SDK dependencies.

### Fixed

- Fail closed when Bedrock tool-search discovery is unavailable or inapplicable, and handle client-side search calls in streaming Responses.
- Support image attachments on Messages routes, including opt-in Bedrock; omit unsupported temperature settings from auxiliary Messages calls.
- Accept default arguments in the Gemini telemetry `env_get` test stub.

## [0.8.27] - 2026-12-16

### Added

- Add safe GitLab CLI integration to `git_ops`, using `glab` for supported GitLab-hosted operations.
- Link `UAGENT_VERBOSITY` to shared output-token ceilings across providers: 2,048 (`low`), 4,096 (`medium`), and 8,192 (`high`).

### Changed

- Raise the minimum `llmcapa` version to `0.6.21` and align the startup version check.

### Fixed

- Harden BitChat startup state and nickname encoding.
- Keep vLLM reasoning budgets within output-token limits, reserve answer tokens, and omit unverified Responses API verbosity fields.

## [0.8.26] - 2026-12-16

### Added

- Consolidate long-term memory at run boundaries and after idle gaps; save explicit natural-language remember requests immediately.
- Show memory-save notices to users and lower the session-end consolidation threshold to one user turn.

### Changed

- Improve memory retrieval and projection with project-aware ranking, stronger duplicate handling, and query-specific n-gram evidence.
- Scope save notices to their originating identity and room/session, and process them through bounded, serialized queues. Localize the notices and align memory design and acceptance-test documentation with the implemented three-tier system.
- Prefer the `gh` CLI for GitHub-hosted operations when installed and authenticated; use `git_ops` for local Git operations.

### Fixed

- Preserve owner and project boundaries in memory retrieval and notices; prevent consolidation after provider errors or user stops, honor opt-outs, write state atomically, and exclude remote turns.

## [0.8.25] - 2026-12-15

### Added

- `:skills <name> [request]` runs a skill by name (`<plugin>:<skill>` for a plugin's skill), and `:<name> [request]` does the same when no command has that name. Commands always take precedence; `:skills` shows how to run a skill whose shortcut a command takes. CLI tab completion and the Web command picker offer skill names and `:skills trust` / `untrust` / `trusted`.
- Skill frontmatter `disable-model-invocation: true` (only the user runs the skill; it is not listed to the model and the model cannot load it) and `user-invocable: false` (only the model uses it), as in Claude Code.

### Changed

- Raise the minimum `llmcapa` version to the latest published release, `0.6.20`, and align the startup version check.
- Embedded mode (`--embedded`) treats the current project as trusted, so its skills load without `:skills trust`, as before 0.8.24.
- When skills are listed to the model, `skills_load` and `skills_read_file` are loaded automatically (after the `--enable-tool` tools), so skills also work in embedded mode, where `tool_load` is hidden.
- A skill the model loads with `skills_load` is now handled like one picked with `:skills`: its instructions are never truncated, stay in context through history shrinking and compaction while it is active, and are not sent again when the model loads the same skill twice.

## [0.8.24] - 2026-12-15

### Added

- Agent Skills: search `.agents/skills` in the project and the home directory, and list the available skills (name, description, location) to the model at session start (`UAGENT_SKILLS_CATALOG=0` turns this off).
- `:skills trust`, `:skills untrust` and `:skills trusted` to choose which projects' skills are loaded.

### Changed

- Project skills are loaded only from trusted projects; run `:skills trust` in a project to keep using its `./skills`, `./.uag/skills` and similar directories.
- Project skills take precedence over user skills with the same name.
- `skills_load` tolerates frontmatter values that contain a colon and lists the skill's bundled files; skill scans are bounded in depth and size.

### Fixed

- Agent Skills: keep the skill catalog aligned with the resolved tools setting and omit it when tools are disabled or the session runs in Sandbox mode.
- Web rooms: refresh skill catalogs through the room session, avoid exposing host skills in sandboxed rooms, and trust the room directory when `:skills trust` is used.
- Anthropic HTTPX 2 client test: detect httpx objects by type so the test is independent of import order.

## [0.8.22] - 2026-12-15

### Changed

- Maintenance release; no user-facing changes since 0.8.21.

## [0.8.21] - 2026-12-14

### Added

- Tool traces now show Python source files and test targets.

### Changed

- Raise the minimum `llmcapa` version to the latest published release, `0.6.19`, and align the startup version check.

### Fixed

- Serialize concurrent dependency installs and avoid import races.
- Re-echo queued input when it is dispatched.

## [0.8.20] - 2026-12-14

### Added

- SBOM generation now reports dependency scopes and groups, recognizes optional Python dependencies, preserves requirement constraints, and includes recognized dependency license declarations.

### Changed

- Vertex AI Express mode now uses GenerateContent instead of the project-scoped Interactions API. Provider errors are condensed to readable text and capped in length; failed LLM rounds are reflected in the spinner status.
- Regenerated the English message catalog and translation template, and strengthened CI checks for translation placeholders.

### Fixed

- SBOM dependency parsing now handles npm lockfile metadata and reports scope/license information in CycloneDX and SPDX output.

## [0.8.19] - 2026-12-13

### Changed

- Structured compaction: improve validation and repair diagnostics, including rejected-field details and reporting of booking-decision representations in the model matrix.

### Fixed

- Structured compaction: recognize JSON objects embedded in prose or fences; report decoder locations for invalid JSON; clarify fact, decision-status, quote, and source-reference requirements; and avoid unnecessary repair rounds.
- Structured compaction: raise the response budget to 32k tokens (still bounded by the model limit), accept string-valued caveat/revisit phrases, and infer missing delta source references from cited items.
- History compaction: keep summarizer reasoning hidden across providers and host interfaces.
- Interrupt handling: stop adding a synthetic “Stop” user message while retaining provider request/cache cleanup.
- MCP: consistently report cancellation already present at operation entry as cancelled rather than stale.

## [0.8.18] - 2026-12-13

### Fixed

- OpenAI Responses: forward every user message added since the previous response, rather than only the latest, so multi-message turns (including skill instructions and their run prompt) are preserved. Add regression coverage for full-history sanitization.

## [0.8.17] - 2026-12-13

### Added

- Attachments: a PDF goes to Claude as a native `document` block (AG-UI, Web UI, GUI) when the model reports file input in llmcapa, the file is at most 24 MiB and 100 pages, and `--attachment-native` is `auto`; otherwise it is given by path as before.
- Attachments: a PDF goes to Gemini API models as an inline part (generateContent and the Interactions API; AG-UI, Web UI, GUI) when the model reports file input in llmcapa, the file is at most 32 MiB and 1000 pages, and `--attachment-native` is `auto`; across a conversation the newest PDFs up to 1000 pages are sent. Vertex AI still gets PDFs by path.
- Attachments: a PDF goes to OpenAI models natively (a Chat Completions `file` part or a Responses `input_file`; AG-UI, Web UI, GUI) when the model reports file input in llmcapa, the file is at most 32 MiB with a countable page count, and `--attachment-native` is `auto`; across a conversation the newest PDFs up to 45 MiB are sent. Azure OpenAI still gets PDFs by path.
- Attachments: Word, Excel, PowerPoint, RTF and ODT documents go to OpenAI models natively (a Responses `input_file`; AG-UI, Web UI, GUI) when the round uses the Responses API, the model lists the type in llmcapa, the file is at most 32 MiB and `--attachment-native` is `auto`. Chat Completions takes PDFs only, so there they are given by path as before. They share the 45 MiB request budget with PDFs.
- Attachments: `--attachment-native-max-pages` / `UAGENT_ATTACHMENT_NATIVE_MAX_PAGES` sets how many PDF pages one request may send natively (one file and the request's PDFs together). The default 0 keeps each provider's limit (Claude 100, Gemini 1000, OpenAI none); a value never goes above the model's own limit from llmcapa, so Claude models with a 1M-token context can take up to 600 pages when you raise it. Each page costs text and image tokens, which is why Claude stays at 100 unless raised.
- Sandbox: `audio_transcribe` is available to sandboxed turns (AG-UI/A2A and sandboxed Web, GUI and CLI). The host transcribes a file from the turn's own workspace on its behalf, so API keys and the network stay out of the sandbox; only workspace-relative paths are accepted, links are refused, and `--attachment-transcribe-max-bytes` (default 25 MiB) caps the file. AG-UI points the model to it for audio attachments.

### Changed

- Dependencies: the shared auto-installer now keeps every dependency it handles (lazy imports, the selected provider's SDK, llmcapa) at the minimum version `pyproject.toml` declares, read from uag's installed metadata: an older install is upgraded under the `UAGENT_AUTO_INSTALL` policy, a newer one above an upper bound is never downgraded, and a missing one is installed with the declared specifier. A package already imported in the running process is upgraded on disk and used after a restart (the installer says so); the CLI startup preload skips an SDK below its minimum so it is upgraded before its first import. `packaging` becomes a runtime dependency. llmcapa's startup check uses the declared minimum too, so it no longer needs a separate constant kept in step.
- Dependencies: the provider SDK minimums are now the versions CI tests: `openai>=3.66.0`, `anthropic>=2.20.0`, `google-genai[httpx]>=3.9.0,<4`, `xai-sdk>=1.21.0`, and newly `openrouter>=1.3.277`, `zai-sdk>=0.2.3`, `together>=3.6.0` (also `openai` / `anthropic` in the `test` extra). Older SDKs were never tested.
- Gemini / Vertex AI Interactions API: every request now pins the response schema UAG reads with the `Api-Revision: 2026-05-20` header (the current default), so a later default revision cannot change the response shape unannounced.
- Attachments (AG-UI, Web UI, GUI): the limits are options now — `--attachment-max-count`, `--attachment-max-total-bytes`, `--attachment-inline-max-chars`, `--attachment-native auto|off`, `--attachment-native-max-bytes` on `uag` / `uaga` / `uagw` / `uagg`, or the matching `UAGENT_ATTACHMENT_*` variables — and `GET /agui/capabilities` reports the effective AG-UI limits. One shared decision says whether an attachment also goes in the model's own input form or by path only. AG-UI and the Web UI now send an image as an image only when the provider and model take images (the check the GUI and CLI already used); otherwise the image is given by path.

## [0.8.16] - 2026-12-11

### Fixed

- Web UI: with the Sandbox on, uploaded files are copied into the Room's sandbox workspace before the turn and the model is given that path, so tools can read them (the host path was not readable from the sandbox). A file sent together with an image is now named in the message too.

### Added

- AG-UI: `GET /agui/sessions/{threadId}/messages/{taskId}/attachments/{n}` downloads a past turn's saved attachment (always as a download, with the stored media type), so a client can show attachments from the history.
- AG-UI: attachments are saved under the server's working directory (`.uagent_agui_uploads/<store namespace>/<taskId>/`, one namespace per task store so listeners sharing a working directory stay apart) and copied into each turn's isolated tool workspace (`attachments/<taskId>/…`); the model is given that path, so PDFs, Office files, archives and other files can be processed with the sandbox tools; the message names `document_extract` for PDF/Office/EML/RTF and `archive_ops` for zip. The files go when their session is deleted or swept by retention.
- AG-UI: `POST /agui/run` accepts `attachments` (`[{name?, mediaType, data}]`, base64; at most 8 and 10 MiB in total). Images reach the model as image input and text files are also inlined. The task record stores only name, type, size and saved path; later turns and the session history keep that record.
- AG-UI: the session list gains `activeRunId` (the run still running on the thread, or `null`) and `title`, and `POST /agui/sessions/{threadId}/title` sets or clears a session's title (at most 200 characters), stored in both task stores.

### Changed

- `:skills apm use`: follows `UAGENT_SKILL_INJECTION` like `:skills`. By default the APM skill is added as this turn's user message (with the same execution instructions and supporting-file guidance as `:skills`); `system` keeps the previous `[SKILL]` system message.
- `:skills`: an explicitly invoked skill is now added as this turn's user message at the end of the history instead of a system message inserted before the whole conversation, so applying a skill mid-session no longer resends the history without cache discount. Active skill messages are kept through local shrinking and Claude/xAI server compaction; finishing a skill marks it finished instead of deleting it. `UAGENT_SKILL_INJECTION=system` restores the previous behavior.
- Skills: a skill is identified by its directory instead of its frontmatter name, so two skills with the same name from different roots (for example `~/.claude/skills` and `./skills`) no longer overwrite each other's pins and hooks. `finish_skill` with a name shared by several active skills returns an error listing their paths instead of finishing an arbitrary one.
- Skills: `allowed-tools` accepts a list of strings as well as a string, and Claude Code tool names (`Read`, `Bash(git log:*)`, `Grep`, …) map to the matching uag tools. Claude Code tools with no uag counterpart are reported by validation and in `skills_load`'s `allowed_tools_ignored` instead of being dropped silently.
- Skills: the skill message now says where the skill's supporting files are and to read them with `skills_read_file` only when needed. `skills_read_file` returns a line range (`start_line` / `max_lines`, 500 lines by default) with `total_lines` and `next_start_line` to continue, instead of the whole file. Listing skills reads each SKILL.md only up to the end of its frontmatter.
- `:skills`: the confirmation now lists the hooks the skill registers (with the command, HTTP target or MCP tool each runs), warns when any of them executes something, and shows the skill's validation errors and warnings. If SKILL.md's hooks change between the confirmation and the load, the activation is undone and cancelled.

## [0.8.15] - 2026-12-11

### Added

- AG-UI: `GET /agui/sessions` lists sessions (A2A contexts) newest activity first, with turn count, an `active` flag and a preview, and `GET /agui/sessions/{threadId}/messages` returns a session's complete user/assistant history. Both are behind `UAGENT_A2A_AGUI_ENABLED` and bearer auth, and page with `pageSize` / `pageToken`. The SQLite task store gains an index on the contextId for per-context queries.
- AG-UI: `POST /agui/sessions/{threadId}/fork` copies a session's completed turns (all, or the first `throughTurn`) into a new session that can be resumed independently; the source is left unchanged.
- A2A: delete stored conversations after 30 days without activity (`UAGENT_TASK_STORE_RETENTION_DAYS`, `0` disables). Whole conversations go, never one with a running task, on server start and every 6 hours. `uaga --prune-tasks [--older-than-days N] [--dry-run] [--vacuum]` runs a sweep once and exits.
- AG-UI: `DELETE /agui/sessions/{threadId}` deletes a session (409 while a task of it is running).
- Grok: use xAI's on-demand server compaction for models llmcapa reports with the `"on_demand"` form. On a new user turn with at least `UAGENT_XAI_COMPACTION_MIN_TOKENS` (50000) of earlier history, UAG compacts it after an idle gap of `UAGENT_XAI_COMPACTION_IDLE_MIN` (10) minutes or before the request reaches the model's long-context price threshold, and reuses the item while the history and model stay the same. Any failure sends the full history; `UAGENT_XAI_SERVER_COMPACTION=off` disables it.

### Changed

- Raise the minimum `llmcapa` version to `0.6.18`, and align the startup version check. The check requires both uag's declared floor and its built-in one, so an editable install (`pip install -e .`), whose declared floor stays at the one it was installed with, still upgrades llmcapa right after a `git pull` raises it. 0.6.18 corrects the file-input data, so PDFs now go natively to the OpenAI models that accept them (gpt-5.2, gpt-5.4) and to Gemini 2.5 Flash.
- Server-side compaction support is decided by llmcapa's `server_compaction_forms` per model when llmcapa knows the model: on-demand compaction for Claude, threshold compaction for OpenAI/Azure Responses. Models llmcapa has no compaction data for keep the previous rules (Claude's model-name rule; on for OpenAI/Azure). llmcapa can switch compaction off for a model, but never on for a provider whose transport does not support it.
- Session store: server compaction state is kept per provider in `server_compaction_states`; existing Claude rows are moved from `claude_compaction_states` on open.
- AG-UI: a fork's records take the fork time as `updated_at` (`created_at` stays the source turn's), so a new fork counts as recent activity for retention and sorts first in the session list.
- A2A: store tasks in SQLite by default, so conversation continuation and restart recovery survive a server restart. Each listener gets its own file under `<state dir>/a2a/` (`tasks.sqlite3` for the default `0.0.0.0:8765`, `tasks-<port>.sqlite3` for other ports on `0.0.0.0`, `tasks-<address>-<port>.sqlite3` for other bind addresses), so servers running side by side, including on the same port with different addresses, never mark each other's running tasks as interrupted; an OS-assigned port (`--port 0`) keeps tasks in memory. Set `UAGENT_TASK_STORE=memory` for the previous in-memory behavior, or `UAGENT_TASK_STORE_PATH` to choose the file.

### Fixed

- A2A: the SQLite task store creates the database's parent directory instead of failing when it does not exist.

## [0.8.14] - 2026-12-09

### Added

- Add Anthropic server-side compaction for idle resumes, including compaction request usage in turn totals and validation that rejects empty summaries.
- Add Claude tools prompt-cache breakpoints; default the stable system breakpoint to a one-hour TTL and the tools breakpoint to five minutes, while avoiding deferred tools.

### Changed

- Raise the minimum `llmcapa` version to `0.6.14` and align the startup version check.

## [0.8.13] - 2026-12-08

### Added

- Default Alibaba Cloud/Qwen as the decision provider when the main provider is Alibaba.

### Changed

- Raise the minimum `llmcapa` version to the latest published release, `0.6.13`, and align the startup version check.
- Raise the minimum `anthropic` version to `2.0.0` (API version `2026-10-21`).

### Fixed

- Claude: pass `xhigh`/`max` effort according to documented per-model support, request summarized thinking on the direct Anthropic route, and omit sampling parameters on Claude 5+ and on SDKs that no longer accept them.
- Claude: replay signed thinking blocks unchanged on tool-use turns, put `tool_result` blocks first in user messages, and surface `max_tokens`/`refusal`/`pause_turn` stop reasons.
- Anthropic SDK 2.x: build the client with `httpx2` objects so the UAG timeout and TLS verification settings are no longer dropped, and send `X-Api-Key` explicitly to compatible gateways.
- Claude: enable automatic prompt caching (top-level `cache_control`) on the direct Anthropic route so the growing conversation is read from cache; log per-request cache usage when `UAGENT_DEBUG` is enabled.
- Correct GeoIP attribution and third-party license notices; remove automatic installation of PyMuPDF in favor of pypdf.

## [0.8.12] - 2026-12-07

### Changed

- Raise the minimum `llmcapa` version to `0.6.12` and align the startup version check.

## [0.8.11] - 2026-12-06

### Added

- Accept a first task directly at the project instruction selection prompt in CLI, GUI, and Web flows.

### Changed

- Raise the minimum `llmcapa` version to the latest published release, `0.6.11`.
- Translate the project instruction selection prompts in all 38 supported locales.

### Fixed

- Include referenced schema documents in object-oriented skill method prompts.

### Documentation

- Add a user guide for object-oriented skills, including skill composition.

## [0.8.10] - 2026-12-05

### Fixed

- Defer sub-agent job tools until needed and correctly format LM Studio Responses requests.
- Preserve A2A context continuity and accurate outcomes by consistently using the originally resolved profile and limiting retrieved context to the latest turns.
- Report the underlying causes of A2A first-use verification failures.
- Print the A2A pairing code even when the server binds to an ephemeral port (port 0).

## [0.8.9] - 2026-12-04

### Added

- Add `qwen`, `qwen-cloud`, and `qwencloud` provider aliases for Alibaba Cloud Model Studio (Qwen).

### Changed

- Raise the minimum `llmcapa` version to the latest published release, `0.6.10`.

### Fixed

- Harden A2A session isolation and cross-process registry locking; release session locks on sandbox cleanup failure, recheck cancellation after lock waits, withdraw SSDP announcements if advertiser shutdown is interrupted, and reject denied tool confirmations immediately.
- Classify tool failures consistently and stabilize related regression tests.

### Documentation

- Add a scenario-based guide for A2A UPnP discovery.

## [0.8.8] - 2026-12-03

### Added

- Show the configured model on the input area's lower rule and support choosing the rule colour with `UAGENT_RULE_COLOR` (cyan by default).
- Keep the multiline editor's rule labels consistent with the single-line CLI, including the working directory or human-ask prompt, localized clock, and model name.

## [0.8.7] - 2026-12-03

### Added

- Add Decision Provider support for Cloudflare Workers AI Clef and vLLM-hosted OpenAI Decisions APIs, including automatic adapter selection when a vLLM decision model and base URL are configured.

### Changed

- Raise the minimum `llmcapa` version to `0.6.7`.
- Harden A2A discovery registration lifecycle with first-use verification, liveness probes, explicit address-change handling, and atomic registry updates; format IPv6 agent-card URLs correctly.

## [0.8.6] - 2026-12-01

### Added

- Add automatic `llmcapa` dependency-floor repair across CLI, GUI, and Web entry points.
- Report elapsed time for session summarization and record per-model subagent usage and OpenTelemetry spans.
- Record media usage in session histories.

### Fixed

- Route GUI repair confirmation through a dialog and run Web repair on the real console streams.

## [0.8.5] - 2026-11-30

### Added

- Persist redacted LLM request errors in the session store across provider-specific request paths, and record image and audio tool failures.

### Fixed

- Mask LLM error text before flattening newlines, associate media-tool errors with the correct private Web session, and treat Ollama vision HTTP errors as tool failures.

# Changelog

## [0.8.4] - 2026-11-30

### Added

- Echo `human_ask` replies in the full-screen CLI transcript and syntax-highlight `python_exec` source traces.

### Changed

- Keep `llmcapa` capability-catalog loading off the CLI startup path and pin the memory project before the session-end consolidation scan.
- Keep `.env.sec` synchronization non-interactive at startup; preserve runtime-only `UAGENT_*` values across synchronization rewrites and `:env save`, and parse stored single-quoted values with dotenv semantics.
- Improve full-screen CLI prompts and rendering: keep pip auto-install output from overwriting the spinner or console, resume the console after multiline `human_ask` replies, display the reply prompt on the upper rule, and allow Esc to cancel busy-time interrupt confirmation.

### Fixed

- Keep local-peer status inquiries out of agent turns and avoid shadowing the CLI translation function.

## [0.8.3] - 2026-11-29

### Added

- Add an exchange-rate tool that compares reference rates from Frankfurter and ExchangeRate-API Open Access, including provider timestamps and converted amounts.
- Show a localized clock and working-directory label in the full-screen CLI, and use concise timestamped tool traces.
- Add numbered localized choices to side-effect confirmations.
- Let `file_exists` check an ordered list of paths and return consistent JSON results.
- Defer CLI instruction-file selection until the UI is ready, while allowing Ctrl+C to exit the pending prompt.

### Fixed

- Clarify that forecast input must be a file path or DataFrame JSON, not raw CSV text, and return invalid-input errors without a traceback.
- Preserve immediate startup turns when deferring instruction-file selection.

## [0.8.2] - 2026-11-28

### Changed

- Raise the minimum `llmcapa` version to `0.6.4`.

### Fixed

- Keep Claude's `tool_catalog`, `tool_load`, and `unload_tool` bootstrap available when native tool search falls back.
- Honor caller-supplied capability resolvers for OpenRouter tool-search decisions while retaining the documented wire-variant check in the default path.

## [0.8.1] - 2026-11-28

### Added

- Expand provider-side tool discovery and tool narrowing across Claude, OpenAI Responses, OpenRouter, DeepSeek, and OpenAI-compatible providers.

### Changed

- Raise the minimum `llmcapa` version to `0.6.2`.

### Fixed

- Avoid importing stream support during interpreter finalization.
- Ensure the full-screen console view exits when suspension races with prompt_toolkit startup, preventing a lingering input worker from blocking process shutdown.

## [0.8.0] - 2026-11-26

### Added

- Add a full-screen CLI console view with integrated `human_ask` replies, mouse-based scrolling and selection, clipboard copy, and drag-edge auto-scrolling; document the keyboard controls.
- Add the `nikkei225jp_chart_data` tool and optional timestamps for `[TOOL]` trace output.
- Share local UAG work status without requiring confirmation.

### Changed

- Run CLI rounds on a worker thread and route output through a display channel for coordinated terminal rendering.
- Defer optional tool imports, register hidden tools from a cached manifest, and split the tool registry, LLM round loop, and session store into focused modules.
- Improve interruption handling across LLM/provider streams, command processes, and monitor tools, including cleanup of abandoned streams.
- Show cumulative input, cached-input, and output token usage for the active session in the CLI status line.
- Default Vertex AI to the global location for project/IAM/ADC authentication
  when no location is configured, and retry 404 failures in model-supported
  locations from llmcapa.

### Fixed

- Improve console-view handling of prompts, completions, resizing, suspend/resume, queued input, and stream rendering.
- Keep password replies out of clipboard/history and Emacs macro recordings, and make confirmation teardown and interrupt handling reliable.
- Send valid Interactions API safety settings, resume long-decode continuations, and reject incomplete responses instead of treating them as completed.

## [0.7.56] - 2026-11-24

### Changed

- Raise the minimum `llmcapa` dependency version to `0.5.96`.
- Do not cache missing `llmcapa` capability lookups.
- Write `.env.sec` in values-only format by default.
- Automatically upgrade outdated `uag-envsec` on startup and repair installations missing required functions.
- Harden Nostr key recovery and improve localized warnings, backend errors, and transport tool descriptions.

## [0.7.55] - 2026-11-23

### Added

- Add the `markitdown` tool for converting local documents and media to Markdown, with lazy installation and translations for all supported tool locales.

### Changed

- Keep the interactive CLI prompt available while idle with history, completion, and bracketed paste, while removing the turn-time type-ahead queue and live prompt path.
- Route asynchronous job, Nostr, and bitchat notices through prompt-safe rendering while preserving the user's draft input.

### Fixed

- Process input that arrives as a turn starts after the active turn completes, avoiding terminal corruption during streamed output.

## [0.7.54] - 2026-11-23

### Added

- Queue one ordinary CLI type-ahead message while a response is running.
- Translate local messaging notices across all supported locales.

### Changed

- Use `max_completion_tokens` for recent OpenAI GPT and o-series models, with a compatibility retry for history summaries when an endpoint rejects `max_tokens`.
- Reuse parsed tool arguments and cache tool-schema text and relevance tokens.
- Remove the `UAGENT_SIMPLE_PROMPT` switch and stabilize the CLI prompt path.

### Fixed

- Prevent spinner and prompt redraws from overlapping streamed output or session-load output; stop the command spinner before `:load` and `:cont`.

## [0.7.53] - 2026-11-20

### Changed

- Raise the minimum `llmcapa` dependency version to `0.5.93`.
- Accept `*** Begin Patch` / `*** Update File` patches in addition to unified diffs.
- Honor `@@` section hints for Update File additions and preserve patch-like source lines.

## [0.7.52] - 2026-11-18

### Added

- Complete `apply_patch` tool catalog translations across all supported locales.

### Changed

- Clarify tool action summaries and Python execution previews.

### Fixed

- Ensure Nostr remote replies are sent after queued progress notes.

## [0.7.51] - 2026-11-18

### Added

- Support Vertex AI authentication through IAM and Application Default Credentials.

### Changed

- Reuse automatic history-shrink projections across appended conversation rounds.
- Default Vertex AI location to `global` when a project is configured.

### Fixed

- Preserve complete tool turns when normalizing Gemini conversation history.
- Keep provider-local and session metadata out of provider-bound history requests.

## [0.7.50] - 2026-11-16

### Added

- Add Nostr operation manuals, Memory implementation overview, and context-reduction methods overview under `docs/`.

### Changed

- Raise the minimum `llmcapa` dependency version to `0.5.87`.
- Replace the default Nostr relay with `relay.primal.net`.
- Remove duplicate Nostr presentations from the repository root and keep the maintained copies under `docs/`.

### Fixed

- Accept NIP-17 seals carrying tags and canonicalize relay URIs so root-slash variants match configured relays.
- Yield the active `prompt_toolkit` prompt before printing status lines, preventing the prompt and spinner from overwriting each other.

## [0.7.49] - 2026-11-15

### Added

- Add Korean query tokenization for tool-catalog searches and correct Janome POS labels.
- Add extracted-term matching and indexing to past-session search.
- Support wildcard patterns in file deletion.

### Changed

- Separate reasoning output from final answers.
- Disable the legacy Bitchat beacon on Nostr connect and disable the pybitchat Nostr transport.

### Fixed

- Show Git commit messages in tool activity.
- Fix registry tool discovery selection.

## [0.7.48] - 2026-11-14

### Changed

- Improve localized tool action summaries across tools.
- Raise the minimum `llmcapa` dependency version to `0.5.84`.

## [0.7.47] - 2026-11-13

### Added

- Publish the node's NIP-17 relay list when its listener starts.
- Retry and verify NIP-17 reply delivery with read-back probes, keeping probes off the reply path.
- Surface the reason an incoming NIP-17 gift wrap could not be opened.

### Changed

- Raise the minimum `llmcapa` dependency version to `0.5.83`.
- Preload the selected provider SDK during CLI startup while keeping client creation and dependency installation on the foreground path.

### Fixed

- Initialize observability in isolated Web room workers, flush their spans on completion, and report worker export status to the Web process.
- Serve `.mjs` files with a JavaScript MIME type so the Web command picker can load in Windows environments.

## [0.7.46] - 2026-11-12

### Added

- Add an NIP-17 SDK text-send test script.
- Trace CLI startup through interactive readiness, with opt-in timing for llmcapa lookups and provider-client initialization.

### Changed

- Raise the minimum `llmcapa` dependency version to `0.5.81`.
- Increase the keyring startup timeout for envsec initialization.

## [0.7.45] - 2026-11-11

### Added

- Report scan progress during code-map generation.
- Add Nostr remote CLI status queries and persistent reply delivery with retry support.

### Changed

- Raise the minimum `llmcapa` dependency version to `0.5.80`.
- Clarify the local test execution policy.

### Fixed

- Finalize interrupted Nostr requests, handle status queries during foreground turns, persist replies before relay lookup, and stop status workers after startup failures.

## [0.7.44] - 2026-11-07

### Added

- Add localized RSS and Atom feed parser search terms and translations.

### Fixed

- Repair missing standalone `uag-envsec` during startup while respecting project auto-install policy, including scheduled projects.

## [0.7.43] - 2026-11-03

### Changed

- Clear stale assistant stream bubbles when a new user turn begins or its final assistant message arrives, preventing duplicate and lingering Web chat output.

## [0.7.42] - 2026-11-02

### Changed

- Summarize complete session histories while preserving the user's goal, success criteria, and outstanding work.
- Improve localized confirmation replies and Web host boundaries; include related fixes and dependency updates.

## [0.7.41] - 2026-11-01

### Added

- Add an authorized dynamic command picker to the Web UI, separate from ordinary chat input.
- Discover MXC nodes on Linux and Windows from trusted startup paths.

### Changed

- Preserve reasoning order around Web tool results and treat colon-prefixed text as ordinary user input; keep mode commands out of chat messages.
- Refresh Web session history when the tab regains focus and periodically; use the latest activity timestamp for session metadata.
- Raise the minimum `llmcapa` dependency version to `0.5.76`.
- Recognize localized affirmative, negative, and allow-all replies in tool confirmations, and show the accepted variants.
- Summarize complete session histories and preserve the user's goal, success criteria, and outstanding work in rolling history summaries.

## [0.7.40] - 2026-10-31

### Added

- Add local OpenTelemetry delivery diagnostics and a read-only `:otel` command that does not initialize an LLM provider.
- Render submitted Web messages immediately, then reconcile the optimistic display with the server message; retain drafts when WebSocket submission fails.

### Changed

- Export OpenTelemetry data using standard-first GenAI semantic-convention attributes and preserve cancellation and disabled outcomes.
- Use request-scoped provider-reported token usage; estimate missing output usage without labeling estimates as measured, and avoid subtracting unrelated snapshots or counting tool-call arguments twice.

## [0.7.39] - 2026-10-30

### Added

- Default tool traces to concise localized pre-execution action summaries, with a generic action/target fallback for tools without describers; keep `human_ask` traces suppressed.
- Include target file paths in `apply_patch` action lines.

### Changed

- Raise the minimum `llmcapa` version to `0.5.74`.

## [0.7.38] - 2026-10-29

### Added

- Add `uag admin export` to create a pairing file for registering UAG instances with UAG Admin.
- Support vLLM Responses endpoints that require string input by retrying structured requests as a JSON transcript.

### Changed

- Keep vLLM Responses requests stateless and send the full conversation history instead of reusing `previous_response_id`, preventing repeated tool calls on endpoints where continuation is unreliable.
- Harden Windows admin pairing export against exclusive-create races; safely translate Win32 errors and preserve transfer files created by concurrent exports.
- Avoid implicit localhost OTLP exporters when no endpoint is configured, and stop further exports after the first exporter failure.

## [0.7.37] - 2026-10-29

### Added

- Map common reasoning levels to verified numeric token budgets for vLLM deployments.

### Changed

- Prefer explicit thinking budgets over reasoning effort and use model-verified capabilities when mapping vLLM reasoning controls.
- Disable startup tool preloading by default and make opt-in preloading synchronous, preventing dependency installation from running in a background warmup thread.
- Defer loading the MCP SDK until a stateful MCP transport is used, avoiding unnecessary SDK installation for other MCP operations.
- Raise the minimum `llmcapa` version to `0.5.72`.

## [0.7.36] - 2026-10-27

### Added

- Surface reasoning summaries returned by the OpenAI and Azure Responses APIs in assistant output, including across response compaction.
- Add a signed, project-scoped membership-write integration API with bounded request streaming and JSON value-type validation.
- Add `UAGENT_SHOW_TOOL_RESULTS=2`, which replaces the `[TOOL]` trace body with a tool-owned localized pre-execution action line (`TOOL_DESCRIBER`) in the CLI, with automatic fallback to the masked-arguments body.
- Provide mode-2 action lines for `read_file`, `file_grep`, `delete_file`, `create_file`, `apply_patch`, and `cmd_exec_json` in all 37 supported tool locales.

### Changed

- Require `uag-envsec>=0.1.1` for encrypted environment file support.
- Use the standalone PyPI `uag-envsec` package for encrypted environment files, while retaining the legacy ciphertext format for compatibility with prior uag releases.

## [0.7.35] - 2026-10-26

### Added

- Add macOS Seatbelt sandbox support with integration smoke coverage and CI validation.

### Changed

- Improve memory retrieval correctness and performance by correcting session-search aggregation and `LIKE` matching, reusing n-gram document frequencies, and prefiltering authorized candidates before scoring while preserving result ordering and diagnostics.
- Strengthen memory-evaluation scope provenance checks and report long-memory backend read failures.
- Expand sandbox and memory-retrieval documentation with validation results and limitations.

## [0.7.34] - 2026-10-25

### Changed

- Expand MXC sandbox and Remote Web/A2A policy documentation, and link these guides from the English and localized READMEs.
- Align localized README chapter structure and headings with the English README.

### Fixed

- Harden Linux MXC Bubblewrap startup and cgroup-v2 resource checks: remove incompatible systemd scope options, improve probe diagnostics, validate the single-CPU quota, and monitor aggregate CPU usage through `cpu.stat`.
- Configure Ubuntu CI to grant Bubblewrap user-namespace access through AppArmor without disabling the host-wide restriction.
- Make MXC path tests portable to Linux.

## [0.7.33] - 2026-10-25

### Added

- Add vLLM as a local OpenAI-compatible Chat Completions provider.
- Support parallel execution of independent local Web Sandbox rooms.
- Add browser-scoped guest identities for Web sessions and isolate browser session history.

### Changed

- Default Remote Web and tool-enabled A2A sandboxing to MXC ProcessContainer.
- Update the CI checkout action to the Node.js 24-compatible release.
- Raise the minimum `llmcapa` version to `0.5.68`.

### Fixed

- Keep idle Web Sandbox workers parked and resume them when needed.
- Preserve vLLM reasoning behavior, including explicit reasoning opt-out in tool-less rounds.
- Decode Windows Biome output as UTF-8 to prevent locale-codec failures in lint runs.

## [0.7.32] - 2026-10-18

### Fixed

- Fix forecast worker capacity handling by reserving slots atomically, counting nested workers toward per-run limits, excluding nested evaluations from the run cap, and pruning finished workers promptly.
- Avoid importing Google's Gemini SDK during cache setup for non-Gemini providers, and load Gemini-specific types only when needed.

## [0.7.31] - 2026-10-17

### Added

- Add support for the Sarashina AI provider.

### Changed

- Raise the minimum `llmcapa` version to `0.5.65`.
- Derive a membership-checked default ProjectContext from the trusted workspace for authenticated non-OIDC Web requests when no project binding is present.
- Centralize packet probe/send confirmation behavior in the shared tool policy instead of duplicating it in tool definitions.
- Remove legacy LLM confirmation prompts for delete operations across all 38 shipped locales.

### Fixed

- Initialize Web room history before processing user input.
- Display the decision model in the model command.
- Preserve zero-candidate delete instructions in Thai and Vietnamese translations.

## [0.7.30] - 2026-10-13

### Added

- Add opt-in, content-free diagnostics for session-history compression and persisted session-summary generation.

### Changed

- Document the limits of bounded Tool Result persistence and context projection.

### Fixed

- Protect credentials and binary-shaped tool results when projecting them into persisted session history, while preserving safe token and Base64 metadata.
- Preserve unconsumed split tails when generating session summaries and fix context-result projection persistence.

## [0.7.29] - 2026-10-12

### Fixed

- Localize session persistence disabled warning message across all 38 shipped locales to pass strict i18n structure audit in CI.

## [0.7.28] - 2026-10-12

### Added

- Add automatic decision provider routing selecting between OpenAI Decisions, OpenRouter Decisions, and System One compatible APIs based on `llmcapa` model metadata.

### Changed

- Update default provider models across providers (including Grok 4.7, GLM 5.3, Qwen 3.7 Plus, and Kimi K3).
- Scope tool-call identity tracking strictly to its session context in session stores.
- Raise minimum `llmcapa` dependency to `0.5.60`.

### Fixed

- Prevent worker startup and reconnect races in Web room parallel workers.

## [0.7.27] - 2026-10-09

### Added

- Add first-class Perplexity Router support through OpenAI-compatible Chat Completions and stateless Responses APIs.

### Changed

- Raise the minimum `llmcapa` version to `0.5.59`; support manual thinking budgets for Claude Haiku 4.5 and adaptive effort control for 5.5.
- Use `llmcapa` decision capabilities to validate supported question kinds and answer fields across OpenAI, OpenRouter, and TypeSafe; honor calibrated-confidence metadata and accept score answers without an optional legend.
- Make test assertions more resilient to localized output and optional environment dependencies.

## [0.7.26] - 2026-10-07

### Added

- Add an OpenAI Responses API decision provider for typed goal-completion decisions, including configuration and setup support.

### Changed

- Complete and restore localized UI translations across several locales, including Japanese, while preserving runtime markers and format placeholders.
- Localize coverage-report search terms while retaining English aliases and expand i18n regression coverage.

### Fixed

- Replace conflicting `python-magic` with `python-magic-bin` on Windows when installation is permitted, and make initialization thread-safe.
- Preserve MCP welcome-message newlines and prevent translation regressions.

## [0.7.25] - 2026-10-06

### Fixed

- Expose localized search terms for Browser Playwright, PDF export, SBOM, and security scanning tools while preserving existing English aliases.
- Expand search-term regression coverage and keep tests Black-compatible.

## [0.7.24] - 2026-10-04

### Added

- Add CLI tools for background Sub-Agent jobs, integrate job lifecycle support into Web and GUI hosts, and bind background jobs to A2A tasks.
- Add bounded Sub-Agent chain parallel groups via `parallel_group`: consecutive independent steps run concurrently, preserve input-order results, defer shared-store publication to the group barrier, reject sibling store dependencies/duplicate keys, and keep failure publication atomic when `stop_on_error=true`.
- Add optional Sub-Agent chain review gates: a reviewer returns `approve` or `retry`, retry feedback is fed back into the worker, and exhausted review retries block the chain step so `stop_on_error` is honored.

### Changed

- Keep reviewed worker candidates private until approval before publishing `store_key`; pass worker source context into the reviewer, distinguish review rounds for duplicate-call fingerprints, and explicitly block oversized review candidates instead of truncating or partially reviewing them.
- Make Sub-Agents goal-driven autonomous loops: separate `max_tool_turns` from `max_agent_rounds`, judge each work round with regex/sentinel/Decision Provider/LLM fallback, carry reviewer feedback forward, and include bounded real Tool evidence in completion decisions.
- Propagate non-completion Sub-Agent loop outcomes such as `max_rounds` and `sentinel_invalid` as `status: blocked`, preserving the partial result so chained execution can honor `stop_on_error`.
- Extract the goal-driven Auto-pilot control flow into a reusable AgentLoop runtime so Sub-Agents can adopt the same judge/continue/complete semantics without duplicating provider or UI policy.
- Extract typed goal-completion evaluation into a reusable Decision Provider API, including atomic Jev booleans and Laya reversed-choice consistency checks, while keeping Auto-pilot fallback and observability policy unchanged.
- Enforce Sub-Agent permission levels and raise the minimum `llmcapa` version to `0.5.54` for provider-specific Computer Use capability support.

### Fixed

- Preserve shared-context size-error semantics and isolate Auto-pilot sentinel completion evidence to the current run.
- Clear the CLI spinner before displaying Sub-Agent judge output.

## [0.7.23] - 2026-10-03

### Added

- Add scoped approval choices for Computer Use actions.
- Show the configured Decision Provider and model in the startup banner, including `none` when disabled, without initializing an adapter; translate the label in all 38 shipped languages.

### Changed

- Avoid duplicate confirmation prompts when renaming paths.

- Preserve bounded prior assistant results as cumulative Auto-pilot completion evidence across rounds, excluding older runs when the initial goal message is present.

- Use atomic boolean/null completion review for Auto-pilot TypeSafe/Jev and OpenRouter/Jev; remove round budgets, call IDs and unrelated conversation from decision state while preserving Laya choice/order consistency and LLM fallback.

- Harden remote Decision Providers by reusing UAG HTTP/credential handling, preserving safe HTTP error detail, redacting exact API-key values, and disabling a failed provider for the remainder of the current Auto-pilot run.

- Normalize Jev choice confidence so the common `DecisionAnswer.confidence` is the calibrated probability of the selected choice while retaining Jev's distribution-concentration confidence as provider metadata.

### Tests

- Cover completed weather answers at round zero, boolean result combinations, invalid-answer fallback and provider-specific capability checks.
- Add opt-in live smoke coverage for TypeSafe/Jev and OpenRouter Decisions/Jev with `UAGENT_DECISION_LIVE_TEST=1`.

## [0.7.22] - 2026-10-02

### Added

- Add a configurable decision-provider framework with shared decision models, registry and settings, including Laya, OpenRouter, and type-safe providers.
- Add Auto-pilot decision observability and consistency checks for decision outcomes.

### Changed

- Extend Auto-pilot setup and command flows to configure and use decision providers; document the decision-provider architecture and Windows Laya setup.

### Fixed

- Preload PyTorch for Laya on Windows before CLI native-tool startup, including Laya sessions.

## [0.7.21] - 2026-10-01

### Added

- Add native Anthropic computer toolset integration and Meta Muse Spark computer-use support through the shared computer-use runtime.

### Changed

- Document computer-use provider support, implementation status, and planned remaining features.

### Fixed

- Normalize Foundry Local reasoning output across the reasoning-aware runtime and legacy OpenAI fallback, while filtering unsupported `reasoning_effort` and preserving unrelated request options.
- Keep the CLI busy while a skill hands off work to the LLM, and display spinner completion output in the correct position.

## [0.7.19] - 2026-09-29

### Added

- Add Foundry Local progress-phase reporting, including status-only detection of inline `<think>` boundaries.
- Add opt-in `UAGENT_DEBUG_OPENAI_RUNTIME=1` diagnostics for Foundry Local requests and responses without logging prompt, response, or tool-argument contents.

### Changed

- Raise the minimum `llmcapa` version to `0.5.47` and allow later releases.

## [0.7.18] - 2026-09-28

### Added

- Add an authorization-aware OpenTelemetry trace-query projection backed by
  bounded backend paging.

### Changed

- Size history-summary chunks from the model context window and avoid local
  auto-shrink when the server handles compaction.

### Fixed

- Keep trace retrieval and authorization off the event loop, bound worker waits
  by the shared deadline, and prioritize ownership invalidation over timeout
  responses.

## [0.7.17] - 2026-09-27

### Changed

- Raise the default LLM/tool round limit per user operation from 128 to 512; explicit
  `UAGENT_MAX_TOOL_ROUNDS` overrides remain supported.
- Pin the `llmcapa` dependency to `0.5.44`.
- Update README translations and usage documentation for OIDC/enterprise identity and
  session portability, and simplify the README translations index.

### Fixed

- Strip Web actor metadata before sending messages to providers.
- Prevent trailing punctuation from being included in rendered Markdown link URLs.

## [0.7.16] - 2026-09-24

### Added

- Add encrypted UAG session export/import portability v1 through the CLI and Web API.
- Detect repeated tool-call cycles to stop runaway agent loops.

### Changed

- Bound consecutive tool rounds, finalize spinners safely, and clear stale Responses API continuation IDs when guards stop execution.
- Pin `llmcapa` to version `0.5.43`.
- Clarify Auto-pilot stop behavior and reconcile Memory V3 status documentation.

## [0.7.15] - 2026-09-24

### Added

- Add durable scheduler outbox delivery with event acknowledgements, lease claims, and recovery of expired claims.
- Renew leases for live queued work and bind scheduler events to their owning scheduler instance.
- Add regression coverage for scheduler crash recovery and dequeue acknowledgement behavior.

### Changed

- Apply Black formatting to scheduler service and storage modules.
- Clarify runtime initialization and durable internal timer delivery documentation.

## [0.7.14] - 2026-09-24

### Added

- Add SQLite-backed scheduler claims and leases, reclaim expired leases, and enable WAL mode for scheduler storage.
- Scope internal timers to their scheduler instances.

### Changed

- Gate native tool search and token parameters based on `llmcapa` capabilities.
- Raise the default LLM round cap to 128.
- Honor explicitly selected skills.
- Apply Black formatting to affected source modules and tests.

### Fixed

- Recount cached token totals when message insertion or replacement breaks the cached prefix.
- Secure OS scheduler payload handling.
- Skip documentation-only CI checks and remove duplicate pytest execution.

## [0.7.13] - 2026-09-23

### Added

- Add OIDC Authorization Code + PKCE Web authentication with browser-bound transactions, ID-token verification, server-side sessions, cookie-backed WebSocket identity, and authentication endpoints.
- Add regression coverage for OIDC sessions and turn-local identity resolution.

### Changed

- Raise the default consecutive fresh tool-call loop guard from `8` to `50` while retaining the environment-variable override.
- Bump the pinned `llmcapa` dependency to `0.5.38`.

### Documentation

- Document the implemented OIDC Web session boundary, cookie controls, and remaining persistence limitations.

## [0.7.12] - 2026-09-21

### Added

- Add structured long-term memory lifecycle support with stable IDs, revisions,
  SQLite/JSONL migration, scope metadata, forget propagation, and durable-history
  boundaries.
- Add opt-in turn-local memory projection with frozen snapshots, contextual
  multilingual queries, applicable guidance separation, and deterministic
  memory evaluation gates.
- Add deterministic evaluation fixtures and contract coverage for memory recall,
  scope isolation, duplicate/unrelated filtering, projection budgets, snapshot
  reuse, and history boundaries.

### Changed

- Keep memory projection and strict scope disabled by default while documenting
  their rollout and evaluation settings.
- Improve Japanese and path-aware retrieval without allowing incidental English
  n-gram matches to produce unrelated candidates.

### Documentation

- Update memory architecture, environment settings, memory usage, and rollout
  guidance to reflect the current implementation and opt-in behavior.

## [0.7.11] - 2026-09-20

### Added

- Add safe legacy round outcome summaries and compatibility boundaries.
- Add MCP session recovery after cancellation.

### Changed

- Apply Black formatting to refactored modules.

### Fixed

- Recover MCP sessions safely after cancellation.

## [0.7.10] - 2026-09-20

### Added

- Add real-network MCP Streamable HTTP integration coverage for discovery,
  tool calls, and pooled session reuse.
- Add shared public round-outcome projection helpers and regression tests.
- Project bounded tool-result summaries to GUI/Web host UIs without raw results.
- Suppress raw `[TOOL]` invocation traces and raw tool messages in GUI/Web UIs.
- Require `UAGENT_SHOW_TOOL_RESULTS=1` to display bounded tool results in every host.

### Changed

- Use the same detached round-outcome schema for CLI exit handling and GUI/Web
  host updates.

## [0.7.9] - 2026-09-20

### Added

- Persist MCP request generations and invalidate them when the provider changes.
- Add bounded CLI tool-result display and restore MCP session state across process boundaries.

### Changed

- Align the pinned `llmcapa` version with the installed release.
- Scope the stdin startup report to the response document and document the remaining startup-delay behavior.

### Fixed

- Reject stale MCP responses after cancellation and restore MCP state safely during session loading.
- Execute collected tool calls exactly once in DeepSeek, MiMo, Z.AI, Novita,
  Vercel, and Together legacy rounds before continuing the tool loop.

### Documentation

- Record the TypeSafe judgment backend adoption proposal and document CLI tool-result display behavior in English and Japanese.

## [0.7.8] - 2026-09-18

### Added

- Add provider runtime registry and normalized round contracts for incremental orchestration.
- Add ContextPlan, ResponsesRuntime, StreamEvent rendering, recovery planning, and session command services.

### Changed

- Centralize capability resolution, message transforms, retry coordination, and round telemetry.
- Keep LM Studio API keys optional and fall back to local defaults when optional environment variables are unset.
- Update the `llmcapa` dependency to `0.5.35`.

### Fixed

- Execute Claude legacy tool calls before advancing to the next round.
- Improve registry/legacy compatibility and Responses continuation handling.

## [0.7.7] - 2026-09-11

### Added

- Add `uag_envsec delete` to remove variables from encrypted `.env.sec` files.

### Changed

- Document encrypted environment variable management in English and Japanese guides.

## [0.7.6] - 2026-09-10

### Added

- Add the Inception Mercury provider.
- Add Visual Studio C++ project support to code-map analysis.

### Changed

- Improve Responses continuation handling, retry behavior, and previous-response status documentation.
- Raise the minimum supported `llmcapa` version to `>=0.5.30`.
- Suppress CLI status rendering in GUI and web modes.

### Fixed

- Preserve Responses tool continuations after screenshots.
- Apply Black formatting to the status implementation.

## [0.7.5] - 2026-09-09

### Added

- Add capability-aware Meta Responses support through `llmcapa`.
- Report the selected API mode for image generation and image-to-image routes.

### Changed

- Share image output format handling across image tools.
- Raise the minimum supported `llmcapa` version to `>=0.5.29`.

### Fixed

- Correctly gate image routes and mainline model selection on Responses API capability.
- Improve Responses image option handling, continuation resets, and result-shape compatibility.
- Prevent prompt watcher shutdown races from producing noisy tracebacks.

## [0.7.4] - 2026-09-08

### Fixed

- Preserve CLI command syntax when translating localized descriptions.
- Preserve `skills` command syntax in translated hints.

## [0.7.3] - 2026-09-07

### Changed

- Update the `llmcapa` minimum version to `>=0.5.26`.
- Refresh the Computer Use design documentation and Japanese developer guides.
- Regenerate the project code-map ontology and Mermaid structure diagram.

## [0.7.2] - 2026-09-06

### Added

- Add unified context management with Tool Result projections, Context Budget, Retrieval, Artifact retention, and Agent State persistence.
- Add provider-aware Sub-Agent overrides for provider, model, and reasoning level.
- Add CLI, GUI, Web, and A2A Artifact cleanup reporting with guarded execution.
- Add configurable status colors, Sub-Agent tool tracing, and provider context projection.

### Changed

- Improve session recovery, ranked Tool Result search, Artifact previews, and context reinjection.

### Fixed

- Fix GUI module startup, Session/Task state isolation, and localized Sub-Agent parameters.

## [0.7.1] - 2026-09-06

### Added

- Add Meta Responses reasoning support and improve Responses API handling.
- Add safeguards against management-tool loading loops.
- Add spinner/runtime support for improved interactive output.

### Changed

- Unify session list/load/search views and localize the new messages.
- Expand Gemini/Vertex catalog handling and refresh translations.

### Fixed

- Improve response expiry compatibility, session display, and related formatting.

## [0.7.0] - 2026-09-04

### Added

- Add session-owned artifact storage, bounded artifact reading, metadata inspection, and binary-safe export.
- Add context-boundary documentation and harden tool-result persistence and SQLite session handling.

### Changed

- Keep CLI command syntax stable across translations while translating descriptions.
- Make non-management tools lazy-loaded by default; keep `tool_catalog`, `tool_load`, and `unload_tool` as the initial management surface.
- Update the minimum `llmcapa` dependency to `>=0.5.17`.

### Fixed

- Normalize CRLF/CR paste handling in the multiline editor and `human_ask` fallback path.
- Prevent duplicate Ollama reasoning output.
- Display SQLite session timestamps in the local timezone.

## [0.6.20] - 2026-09-03

### Added

- Add Meta image workflows using the Responses API, including Unicode-safe image handling.
- Add tool-context storage for sharing non-payload state across related tool calls.

### Changed

- Centralize runtime and development dependency definitions in `pyproject.toml` extras and simplify `requirements.txt`.
- Update the `llmcapa` minimum version requirement to `>=0.5.15`.
- Use the file-backed secret and credential stores by default on Linux.
- Normalize CRLF/CR line endings in pasted CLI text.

### Fixed

- Prevent OS keyring and Secret Service calls from blocking startup indefinitely.
- Keep Responses API compaction notices synchronized with streaming console output.

## [0.6.18] - 2026-09-01

### Added

- Add Brain memory design documentation and suppress redundant idle status updates.
- Improve Excel-to-Markdown conversion and project badges.
- Document PyPI token handling and improve XLSM internationalization compliance.

### Fixed

- Update the `llmcapa` dependency requirement to `>=0.5.13`.

## [0.6.17] - 2026-08-31

### Added

- Add Office and XLSM analysis tools for worksheets, formulas, dependencies, and VBA.

### Changed

- Improve LM Studio URL and context-limit handling.
- Improve provider authentication labels and prompt status rendering.
- Format Office analysis tools with Black.
- Derive the GitHub repository from the local `origin` remote instead of `GITHUB_REPO`.

### Fixed

- Allow LM Studio startup without an API key.
- Enable automatic `oletools` installation for XLSM VBA analysis.

## [0.6.16] - 2026-08-30

### Added

- Add direct scheduler execution with tool guards and persistent task history support.
- Add DeepL translation provider support and related documentation/tests.

### Changed

- Improve timer scheduling, translation handling, and localized tool documentation across supported locales.

## [0.6.15] - 2026-08-30

### Added

- Add LM Studio provider support for Chat Completions, Responses, and SDK transports.
- Add LM Studio SDK tool execution and streaming support.
- Add SQLite session search coverage for tool names and arguments.

### Changed

- Restore visible tool traces, including read-only tool names and masked arguments.
- Preserve LM Studio SDK tool-call history and extract visible SDK result text.
- Improve session search result context with timestamp, project, and entry point.

### Fixed

- Restore interrupted SQLite tool-call history safely when loading a session.
- Enable automatic installation of the LM Studio SDK provider dependency.

## [0.6.14] - 2026-08-28

### Added

- Add SVG-to-raster image conversion for PNG, JPEG, and WebP.
- Add Mermaid Markdown to SVG conversion.
- Add CairoSVG as an optional tools dependency.

### Changed

- Centralize side-effecting tool argument display before confirmation and execution.
- Unify recursive secret masking across tool traces and confirmation prompts.
- Mask quoted `passwd` fields and inline authentication values in tool arguments.

## [0.6.13] - 2026-08-28

### Added

- Add SQLite-backed batch task history with resumable task metadata and event logging.
- Extend code-map ontology output with semantic call/inheritance relations, vocabulary declarations, and stable identifiers.
- Add Tree-sitter symbol extraction support for R, Objective-C, and COBOL.

### Changed

- Improve code-map path handling and import relation stability, including external files and inverse-friendly definitions.
- Expand batch-state localization and developer documentation for the SQLite task-history workflow.
- Improve generated locale coverage for active history-compression messages.

### Fixed

- Preserve distinct same-named symbols and avoid relation identifier collisions in ontology output.

## [0.6.12] - 2026-08-27

### Added

- Add OS keyring migration for the envsec master key and document per-tool context storage.

### Changed

- Prefer the envsec keyring and remove the legacy key file after successful migration, including conflict resolution using the valid file key.
- Preserve existing tool warmup behavior by making `UAGENT_TOOLS_WARMUP=0` an opt-out.
- Make post-tool garbage collection opt-in with `UAGENT_GC_AFTER_TOOL=1`.
- Suppress transient IDLE status updates from tools while a centralized tool call is active.
- Require `llmcapa>=0.5.12`.

### Fixed

- Prevent transient IDLE prompts from accepting input while a tool call is still followed by an LLM response.

## [0.6.11] - 2026-08-26

### Added

- Add per-tool and per-MCP-function `absconfirm` gates for auto-pilot and injected-message execution.
- Document safe confirmation patterns for autonomous physical-device workflows.

### Changed

- Bound session summarization to the first ten sessions and make shutdown summarization opt-in.
- Add command/test execution timeouts, detached Windows process handling, and non-interactive test execution safeguards.
- Improve auto-pilot loop detection, injected-mode signaling, localized messages, and generated locale catalogs.

### Fixed

- Surface MCP HTTP 406 probe errors instead of incorrectly falling back to legacy initialization.

## [0.6.10] - 2026-08-25

### Added

- Add `mdreorder_tool` for reordering Markdown headings to match a reference outline.

### Changed

- Mark a loaded session as most recently used when reloading it, so subsequent messages and tool results stay attached to the loaded session.

### Fixed

- Re-summarize a session on `:exit`/`:sessions summarize` when its conversation continued after the previous summary; only fresh summaries are skipped (previously an existing summary was always skipped, leaving it stale).
- Ctrl+C during the shutdown-time `:sessions summarize` LLM call now aborts the remaining sessions and exits cleanly instead of dumping a raw `KeyboardInterrupt` traceback (`KeyboardInterrupt` is a `BaseException`, so `except Exception` handlers did not catch it).

## [0.6.9] - 2026-08-25

### Added

- Add persistent SQLite session summaries and `:sessions summarize`.
- Add safe session retention with `:sessions prune --keep` and dry-run mode.
- Use F12 to interrupt the current LLM round and cancel Auto-Pilot together.

### Changed

- Enable SQLite session and memory stores by default.
- Move default session/cache state from the workspace to the user state directory.
- Add all-locale translations for new session and plugin-management messages.
- Make the session store safe for worker threads.

### Fixed

- Preserve conversation history unchanged when LLM history compression fails or cannot reduce below the minimum chunk size.
- Retry OpenAI module-deadlock errors during history compression.
- Remove `reasoning_content` from Responses API input while retaining it in local history.

## [0.6.7] - 2026-08-23

### Added

- feat: add opt-in SQLite Session Store for structured history, search, tool-call auditing, summaries, and reviewed memory candidates
- feat: add UnifiedPolicy combining runtime permission levels with enterprise YAML policy rules
- feat: integrate Session Store across CLI, GUI, Web, and A2A entry points
- docs: document Session Store, unified policy, and multilingual README usage

### Changed

- refactor: centralize Session Store attachment and cleanup across entry points

## [0.6.6] - 2026-08-22

### Added

- feat: add rolling-origin validation, drift diagnostics, and conformal prediction intervals to forecasting
- feat: add Responses API native tool execution for OpenAI and Azure sub-agents
- feat: add session-scoped `all` approvals for side-effecting tools
- feat: add Rust tool catalogs to the localization batch workflow

### Changed

- fix: support GPT-5 and o-series token parameters in chat-completion paths
- fix: improve CLI completion navigation and auto-pilot interruption
- fix: preserve sub-agent confirmation context across localized interfaces
- docs: expand the README with architecture, plugin, marketplace, and IoT guidance and refresh translations

### Tests

- test: cover completion-menu arrow navigation and delete-file confirmation behavior

## [0.6.5] - 2026-08-21

### Added

- feat: gate native Structured Output by provider and model capabilities
- feat: expose Structured Output provenance metadata
- test: cover Structured Output fallbacks, Azure scoping, and OpenRouter isolation

### Changed

- fix: apply model-specific Structured Output handling to Gemini, Claude, Grok, Ollama, and llama.cpp
- fix: keep Azure and OpenRouter capability lookups provider-scoped
- fix: position the cursor at the start of recalled multiline CLI history
- chore: require `llmcapa>=0.5.10`
- docs: record Structured Output implementation status and Bedrock Converse API deferral

## [0.6.4] - 2026-08-20

### Added

- feat: add unified structured output support across compatible providers
- docs: add enterprise policy editing guidance

### Changed

- fix: map Gemini function responses to the supported `user` content role
- fix: allow deletion of numeric `.org` backup files without an additional confirmation prompt
- fix: normalize MCP tool results as JSON
- style: apply Ruff and Black formatting across the project
- test: add coverage for Ollama request compatibility

## [0.6.3] - 2026-08-19

### Added

- feat: add structured observability event envelopes and normalize event-specific payloads
- feat: add a Mermaid-to-editable-Excel flowchart conversion tool

### Changed

- fix: enforce strict enterprise endpoint allowlists
- docs: refresh task-store scope, generated code-map summary, and provider configuration guidance
- test: make Computer Use errors locale independent
- refactor: keep OpenAI fast mode out of the setup wizard

### Removed

- remove the obsolete standalone Mermaid Excel converter package sources and tests

## [0.6.2] - 2026-08-18

### Added

- feat(i18n): complete localized Computer Use messages and tool catalog translations across supported locales
- feat(i18n): wire host and Computer Use internationalization, including shared policy confirmations
- feat(cli): expand `:` command and argument tab completion for logs, auto-pilot, plugins, memories, and profiles

### Changed

- docs: update Computer Use internationalization implementation guidance
- docs: document test-only dependency installation and CI-equivalent local checks
- docs: document auto-pilot termination semantics and translate the tool flow documentation to English
- docs: correct Auto-Pilot key descriptions in localized READMEs and standardize translation links
- docs: use absolute GitHub links for repository documentation while preserving the PyPI link

## [0.6.0] - 2026-08-15

### Added

- feat: add distributed leader lease coordination and durable task checkpoints
- feat: add resilient remote agent task control, checkpoint recovery, and streamed A2A task events
- feat: add dependency-aware DAG scheduling and persistent task storage
- feat: add enterprise policy enforcement across credentials, MCP, skills, and plugins
- feat: add shared credential storage and lifecycle/observability integration across runtimes

### Changed

- fix(deps): align the pinned `llmcapa` dependency with the installed 0.5.4 release
- ci: separate and complete test dependencies across supported platforms
- docs: update improvement roadmap, local CI checks, architecture, and policy guidance

## [0.5.72] - 2026-08-13

### Changed

- fix(openrouter): extract reasoning from the official OpenRouter SDK response (`reasoning` field, not `reasoning_content`)
- fix(bitchat): correct mistranslation of `nostr` status across all locales
- feat(bitchat): add BLE receive/connect debug logging (gated by `UAGENT_BITCHAT_DEBUG=1`)

## [0.5.71] - 2026-08-11

### Added

- feat(packaging): lazily install optional language tokenizer dependencies only when the related tools are used
- feat(packaging): lazily install BLE dependencies and defer optional tool imports

### Changed

- fix(packaging): finish lazy optional dependency loading across document, spreadsheet, PDF, presentation, screenshot, semantic-search, and cryptographic tools
- fix(packaging): initialize the `pythainlp` cache safely
- fix(mcp): correct MCP client import handling
- fix(cli): correct i18n command and option syntax
- fix(status): keep Python IDLE shell status output free of ANSI color control sequences
- docs: update localized tool headings, descriptions, and README tool listings
- docs: document repository analysis and coverage tools

## [0.5.70] - 2026-08-11

### Changed

- fix(deps): pin `llmcapa` to the verified 0.5.1 release

## [0.5.69] - 2026-08-11

### Added

- feat(tools): add the Pint-based `quantities` unit conversion and physical quantity tool
- feat(tools): add Yahoo! Japan Transit route search with candidate routes, fare breakdowns, and query-preserving source links
- feat(tools): add `geodesic_distance` for Haversine straight-line distance and optional reverse geocoding
- feat(transit): add a bundled MLIT N02 station master for resolving ambiguous station names by destination proximity

### Changed

- feat(i18n): add complete localized catalogs for the new tools
- docs: update tool counts, parallel-safe counts, transit, quantities, and geodesic-distance documentation
- fix(packaging): include tool data resources in source and wheel distributions
- fix(status): normalize generic LLM status labels while preserving reasoning state
- fix(types): resolve mypy issues in token, cloud API, and pybitchat helpers

## [0.5.68] - 2026-08-07

### Added

- feat(code_map): add modular project analysis with multilingual symbols, relations, manifests, lockfiles, caches, CMake, and renderers
- feat(code_map): add COBOL COPY/CALL and Objective-C/Objective-C++ include analysis
- feat(http): add the generic HTTP request tool
- feat(forecast): add regression forecasting models and localized options

### Changed

- feat(code_map): expose dependency edges, transitive dependency metadata, local classpath candidates, TFM metadata, and deterministic version conflict reporting
- refactor(tools): keep `code_map_tool.py` as the stable facade for split internals
- fix(i18n): keep the complete `code_map_tool.json` catalog at the public facade path
- fix(screenshot): tolerate mocked capture backends that do not materialize an image file
- docs: update localized documentation and tool catalogs

## [0.5.67] - 2026-08-06

### Added

- feat(tools): add the localized CMake project indexer with tests
- feat(tools): add Visual Studio solution and MSBuild indexers with localization

### Changed

- docs: standardize multilingual MCP guide links
- i18n: improve localized search-term handling and Visual Studio catalog coverage

## [0.5.66] - 2026-08-05

### Added

- feat(tools): expand the catalog with AWS, Azure, GCP, VBA, LotusScript, and Makefile tooling
- feat(i18n): add runtime localization catalog and translation maintenance scripts
- feat(tools): add forecasting and pybitchat tool specifications

### Changed

- docs: refresh tool counts, cloud API documentation, and localized README content
- fix(config): expose the GUI entry point under `project.gui-scripts`
- fix(search): align Janome POS handling with the active tokenizer output

## [0.5.65] - 2026-08-04

### Added

- feat(network): add offline `capture_analyze` orchestration for pcap analysis and local process correlation
- feat(network): add conservative `normal` / `review` / `suspicious` / `unknown` traffic classification
- feat(network): add loopback-only experimental live capture with bounded duration and packet count
- feat(network): classify TCP retransmission evidence as `confirmed`, `possible`, or `capture_duplicate`
- test(network): add loopback capture integration coverage and retransmission classification tests

### Documentation

- docs(network): document the network toolkit roadmap, safety policy, release status, and experimental live-capture scope

### Internationalization

- i18n: translate Responses API lifecycle messages and capture-analysis tool metadata across supported locales

## [0.5.64] - 2026-08-03

### Changed

- remove tool-result caching and obsolete cache reuse tests
- add PFN provider adapter and tests
- translate localized README documentation blocks

## [0.5.63] - 2026-08-02

### Fixed

- fix(stream): prevent an extra blank line when reasoning output ends with a newline
- fix(bitchat): improve Android Noise XX interoperability, BLE padding, handshake recovery, fragment pacing, and duplicate-message suppression
- fix(skills): handle native structured tool responses and invalidate response/provider caches when applying a skill

### Documentation

- docs: document Android/Python bitchat Noise interoperability findings and remaining runtime checks

## [0.5.62] - 2026-07-31

### Added

- feat(bitchat): add `:bitchat start` / `:bitchat stop` dynamic commands to start/stop the BLE Mesh node
- feat(bitchat): register the existing `:bitchat peers` command in CMD_SPECS (was implemented but not registered)
- test: add TDD tests for `:bitchat start` / `:bitchat stop` handlers and CMD_SPECS registration
- i18n: add en/ja messages for the node start/stop commands

### Fixed

- fix(cli): preserve fast consecutive human_ask replies in CLI — skip the stdin typeahead flush right after a previous human_ask reply (e.g. :skills number selection then y confirmation) so quick replies are not discarded; passwords always flush
- fix(bitchat): implement missing Phase 2-6 pybitchat components — `NoiseXXStateMachine` / `TransportCipher` (Noise XX handshake), `sign_announce` / `verify_announce` / `PeerRegistry`, `MessageDeduplicator` / `RelayController`, `CourierEnvelope` / `CourierStore`; keep existing Fragment implementation
- fix(bitchat): accept pre-reload `CourierEnvelope` instances in `CourierStore.store()` (tolerates `tools.reload_plugins()` re-imports)
- fix(bitchat): keep `pybitchat_shared` runtime state alive across tool reloads — `_load_plugins()` no longer `importlib.reload()`s already-imported helper modules (no `TOOL_SPEC`/`run_tool`), so `_LLM_EVENT_QUEUE` / `_CHAT_MODE` / `_RUNNING` survive `start_tools_warmup()` and `reload_plugins()`; fixes chat_mode="llm" peer messages being displayed but never injected into the LLM
- test: add `tests/test_pybitchat_llm_inject_reload.py` (LLM event queue + chat mode survive `reload_plugins()`; injection reaches the queue)
- fix(gpt54): re-export `_select_tool_specs_for_gpt54` from `uagent_llm` (alias of `llm_tool_narrowing._select_tool_specs_legacy`)
- fix(gpt54): narrow legacy tool selection to helpers + catalog hits + dynamically loaded tools instead of sending every loaded tool (matches TOOL_FLOW.md)
- fix(gpt54): update `test_gpt54_tool_search.py` to the current `UAGENT_GPT54_TOOL_SEARCH=native/legacy/off` design (default native, openai/azure only)
- fix(i18n): add missing en/ja keys for pybitchat nostr/on/via params; fix `err.payload_required` ja translation
- fix(i18n): replace non-ASCII arrows/dashes in pybitchat_shared.py comments and messages (utilities i18n check)
- fix(i18n): fill missing same-as-en keys for 18 tool JSONs (bacnet/modbus/opcua/browser_playwright/csv2idx/echonet/json2idx/lint_format/log2idx/tools_control etc.) via `translate_text` engine; wrap literal descriptions in `_()` for browser_playwright_tool/tools_control_tool; i18n sub_agent_tool status returns; replace non-ASCII in \_matter_common/index_tool_helpers/nostr_transport
- fix(i18n): wrap user-facing string literals in utilities with `_()` (21 modules: \_tool_load_util/\_matter_log/_secp256k1/bacnet_shared/bitchat_geo/dali_shared/email_utils/generate_grok/generate_zai/modbus_shared/mqtt_shared/nostr_transport/opcua_shared/os_scheduler_helper/rust_helper/ucp_shared/vision_\*) and add `make_tool_translator` where missing — `test_tools_utilities_no_user_facing_string_literals` now passes
- fix(i18n): localize pybitchat display/inject messages (handshake/peer/file/scan/service/Nostr notifications, "sending as plain text (unencrypted)" etc.) via `_()` with %(name)s placeholders; add `pybitchat_shared.json` with en/ja translations
- fix(logs): `:logs` now shows the same message count that `:load` reports ("Conversation message count") — the count includes the re-inserted system prompt, preserved `[SKILL]`/`[HOOK]` system messages, user/assistant/tool messages, plus the auto-restored `[CWD]` marker when its directory still exists (previously `:logs` counted only user+assistant, so it differed by tool messages + 1)
- fix(load): `:load` workdir auto-restore now actually works — `[CWD]` is extracted from the raw log lines instead of the normalized messages (which strip non-[SKILL]/[HOOK] system messages); the restored `[CWD]` marker is included in the reported count
- feat(web): `/api/logs/{index}/preview` uses the same total_messages semantics as CLI `:logs`/`:load` and adds `total_tool` / `preserved_system` fields
- test: add `tests/test_logs_load_count_consistency.py` (CLI `:logs` count == `:load` count, incl. `[CWD]` bonus and raw-line cwd extraction)
- fix(i18n): fill 727 missing tool-JSON keys across 32 langs via unique-string dedup + translate_text (timeout descriptions for bacnet/modbus/opcua, new browser_playwright params, csv2idx/echonet_scan/json2idx/lint_format/log2idx/tools_control keys); restore `{total}` placeholder in fa `msg.index_output` for cl2idx/dds2idx/excel2idx/ppt2idx/rpg2idx; drop 1183 orphaned extra keys (en-removed) from bluesky/switchbot_batch/upnp_igd_control/usb_camera/vision_deepseek/vision_ollama/echonet_cache/forecast — `scripts/i18n_tools_check.py` now passes with 0 errors

### Performance

- perf(cli): speed up dynamic-command tab completion — snapshot the command map once per completion request and never block on first-time plugin import (background warmup keeps loading; partial results are fine)
- perf(tools): cache `get_dynamic_commands_map()` results (invalidated on register/unregister); add `get_dynamic_subcommands()` helper and `block=False` non-blocking mode (~80x faster map lookups)

## [0.5.61] - 2026-07-30

### Added

- feat: Azure OpenAI GPT Realtime support with GA and preview endpoint formats
- feat: Amazon Bedrock Nova Sonic bidirectional realtime voice adapter
- feat: automatic installation of optional Bedrock realtime SDK when selected
- feat: setup wizard configuration for Azure, Bedrock, and other realtime providers
- docs: update README and localized README files with realtime provider support

### Fixed

- fix: handle c-key interrupts consistently across Gemini and other providers

## [0.5.60] - 2026-07-29

### Added

- feat(realtime): update Gemini realtime API protocol and default model (gemini-3.1-flash-live-preview)
- docs: update DEVELOP.md and multi-language READMEs with latest \*2idx tool count (26)

### Removed

- chore: remove benchmark directory and obsolete development review notes

## [0.5.59] - 2026-07-28

### Added

- feat: full-duplex Realtime voice with pywebrtc-audio WebRTC AEC3
- feat: OpenAI Realtime Function Calling for the read-only get_current_time tool
- docs: update all localized README files with Realtime/AEC3 and Function Calling guidance

### Changed

- chore: apply Black formatting and resolve all Ruff findings

### Fixed

- fix: synchronize AEC3 far-end reference with actual speaker playback
- fix: add optional Realtime audio diagnostics and remove duplicate README sections

## [0.5.58] - 2026-07-27

### Added

- feat: add pybitchat BLE Mesh tools with chat mode auto-forward
- feat: Nostr transport, Noise XX handshake, geo channels, secp256k1 helpers for bitchat
- feat: add OS-level NTP sync info to get_current_time output
- docs: add docs/BITCHAT.md and expand COMMUNICATION docs

### Changed

- chore: ruff/black cleanup across src (unused imports, E731 lambda→def, formatting)

### Fixed

- fix: avoid stale [REPLY] prompt after human_ask reply due to race condition
- fix: remove spurious blank line before instruction files prompt
- fix(pybitchat): TypeError in geo join - is_running is property not method
- fix: PacketFlag.HAS_RECIPIENT undefined name; CommandResult TYPE_CHECKING import

## [0.5.57] - 2026-07-26

### Added

- feat: :skills list KEYWORD / :skills find KEYWORD for filtering skills by name or description
- feat: add Together AI and Vercel AI Gateway providers, llm_novita reasoning_effort

### Changed

- docs: update all 34 language READMEs - 170→183 tools, add Forecast category in each language
- docs: update provider lists in docs/README.ja.md and DEVELOP.md file count
- i18n: add Together AI / Vercel AI Gateway to 32 translation provider lists
- chore: remove test/ directory (test_apply_patch.py)

### Fixed

- fix: remove duplicate Forecast rows in 29 language READMEs

## [0.5.56] - 2026-07-26

### Added

- Forecast tool: LLM-based time series forecasting with auto-install of dependencies, i18n, CI integration, plot support, and TDD tests. Models: StatsForecast, AutoARIMA, AutoETS, Theta, MSTL, Prophet, LightGBM, CatBoost, TimesFM, Chronos.
- `:skills list KEYWORD` / `:skills find KEYWORD` for filtering installed skills by name or description.

### Changed

- README and 33 language translations: tool count updated from 170 to 183, add Forecast category.
- i18n: forecast_tool.json translated to all 34 languages (via tool_json_i18n_batch).
- Remove test/ directory (test_apply_patch.py) - unused test file cleanup.

### Fixed

- Prophet wrapper: `predict(int)` returns only forecast horizon, `predict(DataFrame)` column rename fix, disable yearly_seasonality for better quarterly fit.
- LightGBM/CatBoost: feature count mismatch between train and predict; Prophet predict bugs; reorder auto-select tiers per forecast_modules priority list.
- StatsForecast v2.x API compatibility (forecast needs df argument); update TimesFM to TimesFM_2p5_200M_torch; LightGBM/CatBoost last_feats bug. All 9 models verified end-to-end.
- Remove duplicate Forecast category rows in 29 language READMEs.

## [0.5.55] - 2026-07-24

### Fixed

- WEB startup link i18n: correct msgstr for msgid "Starting server on" in he/hu/el/ro/bn/ko so localhost URLs read naturally; regenerate matching .mo (CRLF-safe).
- welcome: non-English GitHub README URL now points to `docs/README.{lang}.md` (en stays root `README.md`).

## [0.5.54] - 2026-07-24

### Added

- IBM i source index tools (genre=`index`, mode=`index`|`section`):
  - `cl2idx` — CL/CLP/CLLE (`.cl`/`.clp`/`.clle`): continuation join, multi-line comments, SEU sequence strip, IF/DO/SELECT↔END stack `end_line`, DCL labels, common commands (RTVJOBA/CHKOBJ/SNDRCVF, etc.).
  - `dds2idx` — DDS PF/LF/DSPF/PRTF (`.pf`/`.lf`/`.dspf`/`.prtf`/`.dds`): fixed-column SEU multi-layout scoring, DSPF const/SFLCTL/INDARA, TEXT/COLHDG field labels, file-type score, **REF/REFFLD workdir-local follow** (type annotation on `R` fields), **DSPF indicator/attr decode** (conditioning indicators, DSPATR/COLOR/CF args, packed constants).
  - `rpg2idx` — RPG/RPGLE/SQLRPGLE (`.rpg`/`.rpgle`/`.sqlrpgle`): free-form (`**free`/`**end-free`, ctl-opt, dcl-\*, begsr/endsr, /copy|/include, `...` continuation) and fixed-form F/D/P/C/H/I/O-spec (BEGSR case preserved, SEU strip).
- Regression tests: `tests/test_cl2idx_tool.py`, `tests/test_dds2idx_tool.py`, `tests/test_rpg2idx_tool.py`.
- Review-plan gap regression tests for `go2idx`, `kt2idx`, `cs2idx`, `swift2idx`, `jv2idx`.
- Review-plan regression tests for `md2idx`, `dart2idx`, `php2idx`, `rs2idx`, `ts2idx`.
- Regression tests: `tests/test_py2idx_tool.py`, `tests/test_cpp2idx_tool.py` (full \*2idx suite now 16 tools).

### Changed

- `dds2idx`: REF/REFFLD simple follow within workdir — resolve `REF(file)`/`REF(lib/file)`, annotate `R`/`REFFLD` fields with source types (`CUSTID R 10A <= CUSTPF.CUSTID`), mark unresolved targets.
- `go2idx`: method receiver labels, generic func/type, struct|interface labels, type aliases.
- `kt2idx`: extension fun, data/sealed labels, companion name, multi-line preprocess.
- `cs2idx`: file-scoped namespace; brace-stack member attach / pop order fix.
- `swift2idx`: actor/protocol/extension labels; async/throws in modifiers.
- `jv2idx`: annotation/record labels; multi-line text-block state across lines.
- `ts2idx`: class_stack/brace pop order (cs pattern); remove unused `matched` (F841).
- `dart2idx`: `extension Name on Type` pattern order.
- `php2idx`: `_parse` uses `_preprocess()` (attributes + multi-line join).
- `cpp2idx`: brace-stack aligned with `cs2idx` (pop finished same-level scopes before push; `inside_function` suppresses nested heuristics) so same-line `struct`/`class` no longer swallows following free functions as members.
- Tool JSON i18n: full non-en locales for `cl2idx`/`dds2idx`/`rpg2idx` (33 langs; `x_search_terms_en` kept English).
- Plugin enabled status one-liner shared across CLI/Web/GUI (`format_enabled_plugins_status` / `load_plugins_status_at_startup`); i18n msgids for instruction-load INFO lines.

### Fixed

- `dds2idx`: DSPF indicator/attribute decode — conditioning indicators, `DSPATR`/`COLOR`/`CFnn` args on fields, packed constant lines (`5  2'Name'` → layout; no longer misread form-type `A` as field name).
- `*2idx` `mode=section` off-by-one: 1-based `entry["line"]` was used as 0-based slice start, so single-line defs returned empty string. Corrected `_source_lines` / `get_section` in dart/rs/ts/cpp/cs/jv/go/kt/swift (others already converted or correct).
- Responses API `previous_response_id` / OpenRouter: do not send `previous_response_id` on OpenRouter (compat strip + provider gate, same as Grok). On stale/invalid rid or `invalid_prompt` / `APIResponseValidationError` (string `error.code`), clear rid, set `_stale_rid_occurred`, and retry once with full local history. Tests: `test_previous_response_id_compat.py`, `test_openrouter_round_helpers.py`.
- Web/GUI: project instruction selection (AGENTS.md etc.) via human_ask modal — no server-stdin block on TTY; connect-time room bootstrap.
- human_ask: pending/reconnect re-send, ignore empty replies, Skip, interrupt unblocks waiter, WAIT status while asking.
- LLM Stop: `LLMWaitInterrupted` during threaded LLM wait; web worker reaches IDLE in `finally`.
- Web chat surfaces startup INFO for loaded instructions / skip / plugin status / long-term memory (i18n; `get_loaded_instruction_paths()` instead of English marker parse).
- WEB STATUS console leak on Windows: set `core._is_web=True` in `init_web()` before any `set_status`.

### Notes

- IBM i \*2idx (`cl2idx` / `dds2idx` / `rpg2idx`) implementation track complete; no open implementation work.
- Residual **out of scope** (documented in `SPEC_CL2IDX_DDS2IDX.md` §5.9/§10 and DEVELOP): EBCDIC; `ibmi2idx` dispatcher (do not add); `dds2idx` multi-lib/full object resolve, full DSPATR bit-combo semantics, PRTF rendering, ICF/binary; `rpg2idx` full fixed-column dialect variants, deep embedded-SQL semantics, `/IF` expression evaluation.
- `rpg2idx`: embedded SQL, `/IF` conditional compile, and common fixed-column paths are implemented (index-level only for SQL//IF).
- `dds2idx`: REF/REFFLD follow (same workdir, depth 1) and DSPF indicator/attr/const decode are implemented.

## [0.5.53] - 2026-07-20

### Added

- `echonet_scan` network `scope` filter (`all`/`local`/`external`/`self`/`local_other`) with per-node scope fields and summary counts; cache key includes scope.
- Dependency: `xai-sdk>=1.17.0` for Grok/xAI gRPC path.

### Changed

- BACnet tools (`bacnet_scan`/`read`/`write`) share `bacnet_shared` background event-loop lifecycle for BAC0 2025+ async who_is/read/write/disconnect; refcount + optional keep-alive for COV.

### Fixed

- Single-tool enable reloads the matched tool module (and `*_shared` helper when present) so source edits apply without process restart.

## [0.5.52] - 2026-07-19

### Added

- Plugin `commands/*` registered as namespaced `:` commands (`:plugin`, `:plugin sub`, `:plugin:sub`); core-reserved top-level names refused; activate/deactivate lifecycle.
- Plugin enable/startup activates MCP, agents, and hooks; bare `:plugin install <name>` resolves from registered marketplaces (Claude Code style).
- hooks: SessionStart/Setup/UserPromptSubmit stdout as `[HOOK]` system context; UserPromptSubmit block decisions on CLI/GUI/Web; `${CLAUDE_PLUGIN_ROOT}` / `${UAGENT_PLUGIN_ROOT}` expansion.
- i18n: gettext for `:model` / capa UI; residual UI strings; `po_i18n_batch`; Grok audio models in `:model`; pot/po/mo refresh.
- Runtime process-exit policy: helpers raise instead of bare `sys.exit`; tool host contains tool `SystemExit`/`Exception` (docs in DEVELOP.md §6.1).
- mypy: `typings/numpy` stub shadow + numpy `follow_imports = skip` for 3.11 baseline.

### Changed

- Plugin `remove`: deactivate components, clear `enabledPlugins` key and `pluginConfigs`, then rmtree (not leave enabled=true residue).
- auto-unload user copy: "productive rounds" → "LLM rounds" (all locales).

### Fixed

- Empty assistant / no-tool recovery hardened for Grok (history/UI-only WARN, next-turn recovery).
- exec: isolate child stdin so CLI does not exit on EOF.
- Agent tool loops, Responses previous_response_id, catalog steering, short session logs.
- OpenRouter SDK import no longer shadows test injection; safer provider/client init errors.

## [0.5.51] - 2026-07-19

### Added

- hooks: SessionStart/Setup/UserPromptSubmit stdout → `[HOOK]` system context injection (plain text + `additionalContext` JSON); Web/GUI deferred apply; log reload keeps `[HOOK]` like `[SKILL]`.
- `:help`: overview and per-command detail including CMD_SPEC.
- `translate_text`: brand/product term protection during translation.
- tmp-based batch translator for tool JSON i18n.

### Fixed

- Empty assistant / no-tool loop: drop blank assistant turns from history, keep WARN out of model messages, add next-turn recovery prompt; raise default `UAGENT_EMPTY_NO_TOOL_MAX` for grok/xai to 5.
- Empty-no-tool follow-up: defer recovery into the next real user turn (no stacked synthetic users), log WARN as UI-only assistant for Web, skip empty assistant append before history, strip `_uagent_ui_only`/`_uagent_internal` in sanitize.
- Grok: show reasoning effort in CLI status (`LLM:` / `LLM:auto->...`).
- Grok/Responses: stream reasoning continuously without breaking lines on `.` / `!` / `?`.
- i18n: repair empty and remaining same-as-en tool JSON values; protect param names; apply translate_text/audio_speech locales.
- lint: remove unused variable; apply ruff/black cleanup across touched modules.

## [0.5.50] - 2026-07-18

### Added

- llmcapa: shared `llmcapa_util` lookup (provider aliases), vision gating, max-token clamp, shrink ctx, richer `:model v`.
- llmcapa: resolve tokenizer model ids; gate Responses/FIM with capability data; clamp Ollama/FIM/Grok max tokens.
- llmcapa: clamp profile/translate/sub-agent max tokens; sub-agent usage cost estimate; deprecated model WARN on banner/`:model`; refresh integration docs.
- llmcapa: vision tools (analyze_image backends) check vision support and clamp max tokens.
- llmcapa: DeepSeek/ZAI/Novita shared max_tokens; image/embedding capability checks for generate_image/img2img/semantic_search.
- llmcapa: `supports_audio_input` / `check_audio_input_support` for STT gating (catalog miss allows; not completion max_tokens).
- llmcapa: `supports_audio_output` / `check_audio_output_support` for TTS gating (catalog miss allows; not completion max_tokens).
- `audio_transcribe`: Grok/xAI batch STT via POST `/v1/stt` (multipart file or url); provider aliases `grok`/`xai`; default model `grok-stt-batch`; diarize/keyterm/filler_words/format options.
- `audio_speech`: Grok/xAI TTS via POST `/v1/tts` (requests); provider aliases `grok`/`xai`; defaults model `grok-tts`, voice `eve`; language/speed/codec mapping.
- Management tool loop detection: fingerprint by target (`tool_load:name`); `unload_tool(target)` and auto-unload via `disable_single_tool` clear that target's load streak so unload→reload is not blocked.

### Changed

- llmcapa dependency bumped to >=0.4.1.

## [0.5.49] - 2026-07-15

### Added

- Background tools warmup after CLI/GUI/Web startup to reduce first `:` command latency.
- `switchbot-ble`: multi-device advertisement status decoding per official BLE API.
- Design notes for browser_playwright session extension and scale tool.

### Changed

- Tools plugin load remains lazy, but is prewarmed in a background thread after startup.

### Fixed

- `shrink_llm`: stop stacking multiple history-summary system messages; merge prior summaries into one rolling summary.
- `shrink_llm`: add hysteresis so auto-compression does not re-trigger immediately after a successful shrink.
- Grok: use simple_xai_chat for history compress/profile LLM paths.
- Grok: prevent double-printing streamed assistant replies.

## [0.5.48] - 2026-07-13

### Added

- TOOL_CREATOR_GUIDE.md translated into 33 languages via Google Translate.
- `translate_text` tool: newline placeholder changed to ⏎ (U+23CE) for better translation fidelity.
- `<<<BLOCKNNNN/>>>` marker format for code block preservation during translation.

### Changed

- `translate_text`: placeholder `[=BR=]` replaced with `⏎` (U+23CE) to avoid Google Translate corruption.
- Tool documentation: 33 language versions of TOOL_CREATOR_GUIDE.md available in `docs/`.

### Fixed

- Code block markers in translated documents now properly survive Google Translate restructuring.

## [0.5.47] - 2026-07-13

### Added

- WEB UI: Reasoning display ON/OFF toggle button in Settings panel.
- Desktop GUI: Reasoning display 🧠 toggle button in status bar.
- WEB UI: Command results (`:tools list`, `:help`, etc.) now displayed in chat.
- `git_ops`: `rm` command support.

### Changed

- Unified `scheck.py` launcher: merged all mode entry points (cli, gui, web, a2a, ws, setup) into single script.
- UnifiedPanel.svelte: cleaner styling with consistent border-radius, spacing, and button styles.
- Renamed `create-tool` skill directory to match frontmatter name.

### Fixed

- High-contrast mode: toggle knob now has outline for visibility.
- `catalog_tool.py`: restored missing `run_tool()` function (caused all management tools to fail loading in dev mode).
- Desktop GUI: font size menu check marks now correctly reflect current size.
- `read_file_tool.py`: fixed truncation without trailing newline.

## [0.5.46] - 2026-07-13

### Added

- sub-agent Phase 1-3 complete: multi-turn conversations, all-tools support, chain tool, cost tracking, dynamic role assignment, structured logging.
- reasoning: `:r` command toggle behavior (no argument toggles ON/OFF), `max` level (`:r max` / `:r m`), numeric aliases (4=xhigh, 5=max), display off control.
- llmcapa integration: `reasoning_effort_values` validation for Claude/DeepSeek/ZAI/OpenRouter providers.
- i18n: translations for 8 new parameters across 34 languages, `sub_agent_chain_tool.json` created for 34 languages.

### Changed

- llmcapa dependency bumped to >=0.3.3.
- reasoning: removed `ultra` level (kept `xhigh` and `max` only). OpenRouter effort values now properly passed.
- Cleaned up unused files from repository.

### Fixed

- Cross-platform fixes for `apply_patch`, `cmd_exec_json`, `replace_in_file`, `list_windows_titles` (bug fixes and platform compatibility).

## [0.5.45] - 2026-07-12

### Added

- New tools: `diff_files` (compare two files line by line) and `apply_patch` (apply unified diff patches) with full 34-language i18n.

### Changed

- 2026-07-12
- llmcapa dependency bumped to >=0.3.1.
- README and 33 translations: tool count updated to 170, parallel-safe to 111.

### Fixed

- `tests/test_llmcapa.py`: corrected `expect_vision` flags for `Llama-3.2-90B-Vision-Instruct` and `Llama-4-Scout-17B-16E` (both support vision).

## [0.5.44] - 2026-07-11

### Added

- llmcapa v0.3.0 support: pass `provider` argument to `llmcapa.get()` for accurate model lookup.
- Test suite `test_llmcapa.py` (37 tests): verify provider model specs across all 70 llmcapa providers.
- Documentation: `docs/llmcapa_improvements.md` with improvement requests for llmcapa.
- Documentation: `translate_text` tool usage documented in i18n workflow sections.

### Changed

- i18n documentation consolidated: `DEVELOP_I18N.md` now covers both host-side (gettext) and tool-side (JSON) i18n in one file.
- README and 33 translations: tool count updated to 171, parallel-safe to 89, provider count to 21.
- Removed all `.org` backup files (73 files total).
- Removed stub docs `DEVELOP_TOOL_I18N.md` and `ADD_LOCALE.md` (merged into unified guide).
- llmcapa dependency bumped to >=0.3.0.

### Fixed

- `cmd_exec_json_tool`: exception handling for subprocess.run, unified `error` key in return value, empty string cwd guard.
- `pwsh_exec_tool`: all error messages now i18n'd, fragile `confirm_if_needed` replace removed, timeout placeholder fixed.
- `bash_exec_tool`: exception handling for subprocess.run, all error messages now i18n'd.

## [0.5.43] - 2026-07-10

### Added

- 2idx tools: preprocess, decorator/annotation skip, function depth detection, multi-line join for jv2idx, kt2idx, php2idx, rs2idx, ts2idx.

### Changed

- Removed `cmd_exec_tool` (superseded by `cmd_exec_json_tool`).
- Applied Black formatting to 49 files.
- Updated 2idx tool JSON schemas to match new capabilities.

### Fixed

- Fixed 44 ruff invalid-syntax errors (`except X,Y` → `except (X,Y)`).
- Fixed 8 ruff warnings across the codebase.
- Removed unnecessary `core=` parameter from `compress_history_with_llm`.

## [0.5.42] - 2026-07-10

### Added

- i18n: applied x_search_terms translations for 33 languages across all tool JSON files (59+ files).
- VSCode: human_ask integration with chat panel, reasoning level dropdown, FIM code completion.
- VSCode: configurable tool result display (UAGENT_VSCODE_SHOW_TOOL_RESULT).
- Web UI: multimodal image input and display support.
- Web UI: attachment handling with data_url optimization and WebSocket max_size config.
- Grok/xAI: full xai_sdk integration with comprehensive parameter and tool use support.
- Tool management: dynamic per-tool auto-unload with Fibonacci bump threshold.
- tool_catalog: auto-load top result on query.
- Documentation: TOOL_TRANSLATION_METHODOLOGY.md with delimiter strategy sections.

### Changed

- Provider capabilities centralized in provider_caps.
- Removed debug temp files; updated .gitignore.

### Fixed

- OpenAI Responses API: content normalization for 2nd+ rounds and previous_response_id.
- OpenAI Responses API: stale previous_response_id error handling.
- Web UI: image attachment rendering and tool message display.
- Debug output: redirect to sys.__stdout__/sys.__stderr__ for proper diagnosis.
- Various: cleanup of debug logs, temp files, and CONFIG debug log.

## [0.5.41] - 2026-07-08

### Added

- New tool `lint_js_ts`: lint JavaScript/TypeScript files using Biome with 34-language i18n.
- New tool `mdformat_check`: check/auto-fix Markdown formatting with YAML front matter support.
- New provider `novita`: OpenAI-compatible API provider with reasoning support.
- i18n: full 34-language UI translations for all tools (mdformat, lint_js_ts, lint_format).
- Web UI: reasoning_content display (streaming + non-streaming), tool overlay, favicon.
- CLI: reasoning_content shown in gray for Responses API (non-streaming).

### Changed

- Frontend rebuilt with fixed asset filenames, SVG favicon.
- Provider list centralized in `provider_caps.ALL_PROVIDERS`.
- Removed backup files (*.org*), node_modules; updated .gitignore.
- mdformat/mdformat-frontmatter moved from core dependencies to auto-install on demand.

### Fixed

- Image generation: `fmt` → `output_format` keyword for GPT image models.
- Image generation: filter DALL-E-only quality values (standard/hd) for GPT models.
- Image generation: map background values to valid options (transparent/opaque/auto).
- Tool registration: renamed `run()` → `run_tool()` for proper module registration.
- mypy: fixed type errors in echonet_control, responses parser, uagent_llm, web.py.
- ruff: replaced `dir()` with `locals().get()` for reasoning_content.
- OpenAI Responses API: note that gpt-5.x models don't send reasoning_text.delta during streaming.

## [0.5.40] - 2026-07-07

### Added

- `generate_zai`: new tool for generating ZhipuAI (ZAI) compatible code from prompts.
- `reverse_geocode`: new tool using Nominatim for reverse geocoding with 39-language i18n.
- `code_map`: add ontology (JSON-LD) export, import/relation extraction, and i18n support.
- GUI/Web/A2A/VSCode: `.env.sec` files are now automatically created/overwritten when missing.
- `translate_text`: extended supported languages for broader coverage.

### Changed

- GPT-5.4+ tool list display adjusted.
- Docs: tool counts updated to 171 tools (87 parallel-safe), reverse_geocode added to IoT table.
- Docs: JSON-LD ontology and Mermaid dependency graph added to DEVELOP.md.
- Remove unused skills/servicenow-open/ directory.

### Fixed

- Responses retry state and tool utility edge cases.
- `browser_playwright_run` and `run_tool` alias restored.
- i18n: `:tools reload` message now translated for all 34 locales.
