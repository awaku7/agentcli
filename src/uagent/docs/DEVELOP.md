# DEVELOP (for developers)

Session portability is implemented by `runtime/session_portability.py` (bounded
encrypted format and canonical projection), atomic `SessionStore` imports,
`session_cli.py` and `web_impl/routes_portability.py`. `cli_entry.py` dispatches
`uag session` before interactive/provider initialization. Imported references are
inert provenance, never authorization or execution state. See
[the wire format and security invariants](../../../docs/SESSION_PORTABILITY.md).
Run `tests/test_session_portability.py` and `tests/test_web_session_portability.py`
when changing these boundaries; both are in the Python compatibility CI matrix.

SQLite session selection uses zero-based numbers from the most recently displayed
`:sessions list`, `:sessions search`, SQLite `:logs`, `:load`, or `:sessions load`
view. Both load
commands retain that view's number-to-ID mapping on the core, so excluding the
active session or a later change in store ordering cannot shift displayed indices.
The `:cont` shortcut is different: it always selects the newest **inactive**
session whose final workdir is the current one (the same scope as `:logs`),
ignoring the last displayed view. It never falls back to another workdir.
An empty search retains the prior numbered view. Web HTTP and WebSocket commands
bind selection state to their room, so rooms sharing core cannot overwrite each
other's displayed indices.
Web loads also bind the active session and restore state/workdir on the room,
without rebinding shared core or changing the process working directory.
During a loaded room's serialized worker turn, its session ID, Responses
continuation, tool context and agent state are temporarily installed on core.
The worker saves updated state back to the room and restores the previous core
and callback bindings on exit, including error exits. Displayed views are
authoritative: numbers absent from the view are rejected.

`:logs` defaults to the current workdir in both backends: a session's final
workdir is its last recorded `[CWD]` marker, falling back to the recorded
project path (`project_path` / the JSONL session-metadata record); unknown
workdirs are excluded from the default view. `:logs --global` lists all
workdirs, and `all`/`--all` only lifts the count limit. SQLite stores the
final workdir on the session row (`final_workdir` / `final_workdir_key`,
indexed, maintained on every `[CWD]` append and backfilled once at
migration) and filters in SQL before LIMIT; the JSONL side resolves it per
file with an mtime/size-invalidated cache. `:load <index>` on the JSONL
side resolves against the most recent `:logs` view (`core.last_log_view()`),
matching the SQLite selection-state behavior above.
Run `tests/test_session_sqlite_commands.py` and `tests/test_session_search_command.py`
when changing selection behavior.

Terminal LLM request failures in the shared OpenAI-compatible round path
(including vLLM) and in the dedicated provider round paths (Claude,
Gemini, DeepSeek-family, Z.AI, Vercel, Together, Novita, PFN, Grok) are
recorded in the session store's `llm_error_events` table. Terminal
failures of the media tools — image generation and editing, vision
analysis backends, and the audio speech/transcription tools — are
recorded in the same table via `record_tool_error`, which reaches the
session store through the tool callbacks instead of a core; those
records carry no message diagnostics. Records include the provider/model, exception type/status, a
redacted error message, and message-role ordering diagnostics; prompt and
response contents are not included. The events are diagnosis-only: they
live outside the message stream, session loading never returns them, and
they are deleted together with the session.

Web workers reserve their own room before waiting for the process-wide worker
lock. The waiting room reports `busy=true`, `label=QUEUED`; it becomes `BUSY`
when execution starts and `IDLE` on completion. A second submission to that same
reserved room is rejected, while a different room can reserve its own turn.
Process cwd and core log callbacks are captured, changed and restored only while
holding the global lock. This keeps a queued room from changing the running
room's workdir or restoring another worker's callback.

The page reports the browser's time zone when it opens the WebSocket (`tz`, and
`utc_offset` for a Python without zone data, as on Windows). The connection puts
it on each `TurnContext.time_zone`; code that writes a time for the user or the
model uses `runtime/turn_time_zone.py` (`turn_now`, `as_turn_time`), which falls
back to the zone of the machine. Stored times stay in UTC.

Queued rooms have a disabled Stop button. The WebSocket interrupt handler checks
foreground `worker_room` ownership under `active_room_lock` before changing the shared
interrupt flag or cancelling a confirmation; queued/idle rooms cannot stop another
room. Run `tests/test_web_loaded_session_runtime.py` for the concurrent A/B and
interrupt ownership regressions. In serial mode, connect-time bootstrap may
briefly bind `active_room` for display routing, but only the serialized worker
sets/clears `worker_room`; bootstrap cannot acquire another room's Stop
authorization.

Web foreground concurrency is configurable with `uagw --room-workers N` or
`UAGENT_WEB_ROOM_WORKERS=N`. The default is 5. Explicitly selecting 1 retains the serial worker; counts greater
than 1 use the bounded spawn/IPC bridge in `web_impl/process_workers.py`.
See [Web room concurrency](../../../docs/WEB_ROOM_CONCURRENCY.md) for isolation,
startup precedence, lifecycle and current process-lifetime limitations.
Run `tests/test_web_process_workers.py` when changing this path.

Trusted local Web with MXC Sandbox can run independent Rooms concurrently through
bounded per-turn child workers. Sandbox tool calls use a size-limited JSON RPC pipe
to the Web process, which owns the MXC manager and revalidates the bound Room
scope/authorization for each request. Each Room remains single-turn-at-a-time, and the local Sandbox worker count is
capped at four. If all MXC worker slots are occupied, the least-recently-used
idle Web Room worker is parked without deleting that Room's workspace; the worker
is recreated on the next tool call. In-flight sessions are not evicted, and
revoking a parked Room scope removes its workspace. A Stop request cannot cancel
an MXC call already running in the parent; it completes under the tool's bounded
deadline before the child handles the interrupt.

Uploads are saved under `<room base>/.uagent_web_uploads/<room>/`. With the
Sandbox on, the Room's tools only see its isolated workspace and accept only
workspace-relative paths, so before a turn runs its uploads are copied into the
workspace as `attachments/<saved name>` (a name over 150 characters is shortened, keeping its head, a hash and its extension) through the manager's trusted
`stage_files` (`web_impl/upload_staging.py`; the parent stages before handing the
turn to a child worker, an in-process run stages after binding its scope). The
message then names the workspace path instead of the host path. Attachment
entries come from the browser, so only regular files directly inside the Room's
upload directory are copied; a staging failure is logged and the turn keeps the
host paths. Non-image files are also named when the message is multimodal (an
image sent with a PDF), which used to drop them.

Attachment settings and routing (issue #680) are shared by AG-UI, the Web UI and
the GUI. `runtime/attachment_settings.py` holds the limits that used to be
constants: `--attachment-max-count` (8), `--attachment-max-total-bytes`
(10485760), `--attachment-inline-max-chars` (100000; 0 inlines nothing),
`--attachment-native auto|off`, `--attachment-native-max-bytes` (0 = no
ceiling beyond the model's), `--attachment-native-max-pages` (0 = each
adapter's default: Claude 100, Gemini 1000, OpenAI none; a value applies to
one file and to a request's PDFs, never above the model's own limit, see
`attachment_routing.pdf_page_limit`) and `--attachment-transcribe-max-bytes` (26214400,
see host-brokered operations below). Each is an option of `uag`, `uaga`, `uagw` and `uagg`
that sets the matching `UAGENT_ATTACHMENT_*` variable right after parsing, before
the first `.env` load, so it joins the startup snapshot that wins over `.env` and
survives later reloads (option over environment over default); an invalid environment value falls back to the
default and is logged. `GET /agui/capabilities` (AG-UI gate and bearer auth)
reports the effective request caps, so clients need not hard-code them.
`attachment_routing.route_attachment` decides per attachment whether it also goes
in the provider's own input form (`native`) or by path only: native needs
`--attachment-native auto`, a size within the ceilings, adapter support and model
support. For images the adapter and model check is the existing
`util_image.provider_allows_chat_vision` (provider registry chat-vision transport
plus llmcapa vision; an unknown model keeps the image), now applied by AG-UI and
the Web UI as well as the GUI and CLI (the CLI also skips embedding an image or
video when routing or settings exclude it; eligible llama.cpp videos use
`input_video` parts, Gemini / Vertex AI use inline video attachments, and OpenAI
GPT-6.3 Astra uses the hosted Responses `video_read` tool for MP4s; paths remain
in the text). A non-native image is given by path like
any other file (in the GUI too; its `analyze_image` route stays for providers and
models without vision). The native switch and size ceiling also apply to the
GUI's llama.cpp video parts; a video they exclude is named by path. Documents, audio and video need an entry in
`attachment_routing.ADAPTER_NATIVE_INPUTS` and llmcapa support (file / audio /
video input, `document.input_mime_types`, `document.max_input_bytes`); an
unknown model goes by path. The table lists what an adapter sends natively:
Gemini / Vertex AI audio (up to 10 MB) and video (up to 10 MB per file, using
inline media; requires llmcapa `video_input` support; `generateContent` uses an
`inline_data` part and Interactions uses a `video` content block). OpenAI MP4
videos (up to 50 MB) use a temporary Files API `user_data` upload and the hosted
Responses `video_read` tool; this is limited to GPT-6.3 Astra and the temporary
file is deleted after the round. The registry round uploads once and uses the
same file when it repeats the request. It replays the full history and saves no
`previous_response_id`, because the stored response would refer to a deleted
file. OpenAI refuses a hosted `video_read` next to tools that the client runs, so
the turn that brings a video has no local tools; from the next question on the
tools are back and the video is named by its path only. The CLI and GUI predict the transport for videos as for documents. Claude PDFs are sent as base64 `document`
blocks (`providers/llm_claude.py`, placed before the text; up to 24 MiB per file
because Claude's request limit is platform-dependent and covers the whole
request, and up to 100 pages by default, the limit below a 1M-token context:
each page costs text and image tokens, so 100 keeps a PDF from filling the
context; `--attachment-native-max-pages` raises it up to the model's limit,
llmcapa's `document.max_pages`, which is 600 with a 1M-token context), and Gemini API
PDFs as inline parts (`providers/llm_gemini.py`, an `inline_data` part for
generateContent and a `document` content for the Interactions API; up to 32 MiB
per file and 1000 pages; the docs allow 50 MB and 1000 pages per file, 1000
pages per request and 100 MB of inline data per request). Vertex AI PDFs
go the same way. Their limits differ by model, down to 3 pages for an image
model, and llmcapa has no page limits for this provider, so only Gemini models that
take files and output text alone get them (`NativeInput.text_gemini_only`); an
image model, or one llmcapa does not know, gets the path. The limit is
14 MiB and 1000 pages, per file and per request: the docs allow at least 1000
pages per file for those models, and disagree about the size of a request, so
the size stays under 20 MB as base64. OpenAI PDFs go as
Chat Completions `file` parts (`{"type": "file", "file": {"filename", "file_data": <data URL>}}`), which `responses_common.normalize_content_items`
turns into Responses `input_file` items; up to 32 MiB per file (the docs allow
under 50 MB per file and 50 MB across a request's files, and document no page
limit). On the Responses API, Word, Excel, PowerPoint, RTF and ODT documents go
the same way (`NativeInput.responses_media_types`; Chat Completions file parts
take PDFs only, and text types are inlined instead). The routing does not know
the round's transport yet, so it predicts it with
`capability_resolver.responses_transport_selected` (the round's rule:
`UAGENT_RESPONSES` on or off, else the automatic gate), and the projection,
which does know it (`use_responses_api`), sends such a document only on the
Responses API and otherwise leaves it path-only. AG-UI, the Web UI and the GUI
attach a document's bytes as its data URL like a PDF's
(`attachment_routing.document_attachment_data`). `runtime/provider_context.project_messages_for_provider` builds the parts
for `openai`, so requests include them; it budgets 45 MiB
across the request, newest PDFs first, and removes converted or over-budget PDFs
from the projected copy's `attachments`. Every PDF needs a known page count to
go natively, whether or not the provider has a page limit. A PDF's pages
are counted with pypdf (`attachment_routing.pdf_page_count`); a PDF whose pages
cannot be counted (pypdf missing, damaged or encrypted) goes by path. AG-UI and
the Web UI put the PDF's data URL on its attachment entry when it is routed
natively, and the GUI adds entries for natively routed files
(`attachment_routing.native_file_attachments`). The CLI does the same for the
files named in the typed text (`util_image.extract_file_paths`; quoted paths may
contain spaces): documents and audio the model takes natively are listed in the
same confirmation as images (`cli_impl.main._build_cli_user_message`), and only
a y answer attaches them; otherwise only the text goes and the model reads the
files with its tools. The transport is predicted there, so an Office document
counts on OpenAI only when the round will use the Responses API. Claude needs llmcapa to report
file input for the model (the Anthropic catalog derives it from the official PDF
support page). Claude's page and size limits cover the whole request, so the adapter
budgets them across the outgoing conversation (100 pages, 24 MiB), newest PDFs
first; the Gemini adapter does the same (1000 pages, 48 MiB), and both use
`attachment_routing.pdf_attachment_data` / `request_pdf_allowance`; an attachment entry carries its `pages`, and a PDF without a known page
count or over the remaining budget is not sent as a document (its path is still
in the text). The Web UI strips attachments from the history it keeps, so it keeps only this
turn's natively routed documents and videos (a video without its data URL; see
`attachment_routing.turn_native_attachment`) on the turn's history message and drops them when the
turn ends; later turns see the path only. In the GUI the PDF stays in the
conversation history like an image does, so it is sent again on later turns while
it fits the budget. An attachment routed to
the path is marked `"native": False` in the message's `attachments`, and the
Gemini adapter, which reads every attachment, skips it. The saved file and its
path stay in every case.

Host-brokered operations (`runtime/sandbox_host_broker.py`) let a sandboxed turn
use a service the isolated worker cannot reach, without giving the sandbox the
network or an API key. Today there is one: `audio_transcribe`, offered with the
sandbox tool specs (static spec, no `url`) and routed like a sandbox tool
(`mxc_backend.sandbox_routed_tool_names`). `MxcSessionManager.run_tool` checks the
scope out as for any sandbox call, expands workspace path aliases (`@A{n}/...`)
to workspace-relative paths as for the one-shot exec tools (host-side alias
stores under `.uag/` are read with the same no-follow, size-bounded reader, for
the exec tools too), then the host reads
the named file from that scope's own workspace: a plain workspace-relative path only (no absolute path,
`..`, `\` or `:`), every directory and the file opened relative to the previous
one with `O_NOFOLLOW` and `O_NONBLOCK` where the platform has `dir_fd` (so a FIFO
cannot block the host); without `dir_fd` (Windows) the path is walked before and
after the open refusing symlinks and junctions, and the opened handle must be the
same file (volume and file number) as the one found inside the workspace; the
file checked as regular on the open handle, and capped by `--attachment-transcribe-max-bytes` (default
26214400). The bytes are copied to a host temporary file, so the sandbox cannot
swap what is sent, and transcribed with the host's `UAGENT_AUDIO_TRANSCRIBE_*`
configuration through `audio_transcribe_tool.transcribe_trusted_file`, which
skips the workdir check and names the workspace path, never the host path, in its
result. Unknown arguments (including `url`) are refused. In Web process workers
the call goes over the sandbox RPC to the parent, which owns the manager; brokered
calls wait up to 660 seconds instead of the RPC's 120. AG-UI tells the model to
use `audio_transcribe` for an audio attachment.

This document is developer-facing notes for **uag** (a local tool-execution agent).

## Local CLI messaging

`runtime/local_messaging.py` provides the shared SQLite mailbox and
process-local poller for same-user, same-machine UAG processes. Interactive
CLI/GUI processes participate automatically unless
`UAGENT_LOCAL_MESSAGING=off`; authenticated Web private rooms also get a
room/principal/project-scoped endpoint. A2A participation additionally requires
`UAGENT_LOCAL_MESSAGING_A2A=on`; A2A tasks explicitly retrieve status replies.
Message kinds are `status_request`, `request`, `status` (status replies), and
`reply` (the answer to a `request`). The
`local_messaging` tool's `send` action has a `mode`: `status` (default) sends a
`status_request`, which the receiver auto-answers with its published status;
`request` sends a genuine work request. The published status is the explicitly
set purpose when one is set; otherwise the host's status provider supplies a
short automatic status on each heartbeat (CLI/GUI: the core state — waiting for
user input, busy with the current activity label such as the running tool, or
idle; Web: room busy/idle).
CLI/GUI hosts opt into request delivery: the runtime decides a `request`
accepted and emits a `local_request_received` event, and the host prints a
`[LOCAL]` line and runs the request text as the next turn's input, fenced by
`external_message_text` as untrusted data. A request
sent by the tool sets `reply_expected`, and the turn's last assistant text goes
back as one `reply` message (`RequestTurn` in CLI/GUI, `_turn_result` in Web;
at most 20,000 characters). The reply carries `in_reply_to` and an `outcome`:
`completed`, `failed`, `interrupted`, `rejected`, `peer_gone`, or `expired`.
Outcomes other than `completed` carry a fixed sentence, never error details.
When a recipient unregisters or its process dies, the store itself answers its
open requests with `peer_gone`; a live process that only missed heartbeats
keeps the requests it accepted. The sender's host shows the reply
(`local_reply_received`) and runs it as a new turn that names the original
request. A reply expects no reply, so an exchange ends after one round. A
request without `reply_expected` (an older sender) keeps the previous guidance
outside the fence: answer by sending to the sender endpoint with
mode='request'. The sequential event loop queues it
behind a running turn; it never interrupts. Web private-room endpoints opt in
too: the room adapter runs the fenced text as a real new turn through the Web
worker, with the turn context built from the room's bound connection at
delivery time (`make_turn` revalidates the OIDC session and room access and
fails closed). A busy room is awaited rather than refused, a turn lost to the
worker's busy race is retried a bounded number of times, and a request that
still cannot start posts a visible `[LOCAL]` failure notice to the room. When
a runtime cannot deliver (no event queue, or the host did not opt in), a
`request` falls back to the status auto-answer so nothing is silently dropped.
The A2A `inbox`
action collects `status` and `reply` messages, auto-answers `status_request`, and leaves
`request` messages undecided in the mailbox instead of swallowing them.
Endpoints publish whether they accept work requests: an endpoint that never
polls its inbox (the A2A endpoint) publishes that it does not, and
`send_message` rejects a `request` addressed to such an endpoint at send
time with an explanatory error — pointing A2A-bound requests at the
`a2a_send` tool — instead of letting the message sit pending until it
expires. Endpoint records written before this was published carry no value
and count as accepting.
Received status replies are displayed as UI-only notices. Use natural-language
requests to list peers, ask for status, or send a work request; there are no
messaging colon commands.
Run `tests/test_local_messaging.py`, `tests/test_local_messaging_tool.py`,
`tests/test_local_messaging_replies.py`, `tests/test_web_local_messaging.py`,
and `tests/test_local_peer_i18n.py` when
changing this path. Design:
[`LOCAL_UAG_MESSAGING_DESIGN.ja.md`](../../../docs/design/LOCAL_UAG_MESSAGING_DESIGN.ja.md).

- Entry points:
  - CLI: `python -m uagent` (command: `uag`)
  - GUI: `python -m uagent.gui` (command: `uagg`)
  - Web: `python -m uagent.web` (command: `uagw`)

Notes:

- In this document, **uagent** refers to the Python package / codebase, while **uag** refers to the user-facing CLI project name.
- Startup behavior is shared across entry points unless noted otherwise.
- The CLI, GUI and Web UI share one input history file in prompt_toolkit's `FileHistory` format. The GUI and Web UI use `utils/input_history.py`, which keeps multi-line entries whole.
- The GUI output pane follows new text only while the reader is at the bottom (`scheckgui_impl/output_scroll.py`). `tests/test_gui_mainwindow.py` runs with real Qt in the macOS CI job.
- Instruction files: `runtime/instruction_files.py` finds and reads them (order, `AGENTS.md` before `CLAUDE.md`, rules, `@` imports, excludes), and `runtime/runtime_instructions.py` asks the user where that is on and turns them into system messages. Non-interactive runs load them too, never ask, and list them on stderr. Embedded mode loads none unless `UAGENT_LOAD_INSTRUCTIONS=1` (`instructions_off_reason`). `runtime/nested_instructions.py` adds the files of subfolders, and rules with `paths`, when a tool uses a file there: they ride on the tool message under `_uagent_instructions`, and `project_messages_for_provider` puts them after the result. They are not system messages, because some providers gather those at the top of the request, which would end the prompt cache. `note_workdir_change` compares, before every request, the directory the model was last told with the process directory, and puts a note with the new directory's files on the newest user message or tool result (`_uagent_workdir`). It does not matter what changed the directory. The `[CWD]` records of later moves stay in the history for resuming, but are not sent. After a compaction, `follow_projection` removes from the live conversation what the shortened request no longer has, so that it is given again. Sub-agents get the startup files in their system prompt (`instructions_for_sub_agent`) and the rest after their tool results (`SubAgentInstructions`), unless `AgentSpec.project_instructions` is off. `:instructions` (`runtime/instruction_report.py`) reads the loaded files from the conversation, not from a list kept aside, and gets the reasons for the others from `find_skipped_files`; a new reason to leave a file out has to be recorded with `_Finder.skip`. Imports from outside the project need the same project trust as skills. See "Instruction files" in `docs/ENVIRONMENT.md`.
- `:sessions new` starts a fresh session in a running CLI or GUI (`util_cmd_session._start_new_session`). It rebuilds the startup messages, keeps the instruction files and `--role` prompt already in use, resets skills, tool, agent and Responses state, and runs SessionStart hooks unless the sandbox is on. The Web UI opens a new room instead.
- The GUI sidebar (`scheckgui_impl/sidebar.py`) lists past sessions and holds the command buttons, arranged like the Web UI's. It resumes a session by queueing `:sessions load`, so switching follows the same path as a typed command. While a turn waits in `human_ask`, resuming or starting a session answers it with `cancel` and stops the turn, so the switch runs at once (`scheckgui_impl/leave_turn.py`). The interface and prose use Noto Sans, and emoji Noto Color Emoji. Missing ones are downloaded in the background to `<state>/fonts` from the Google Fonts and Noto CJK repositories at pinned commits and checked by SHA-256 (`scheckgui_impl/font_files.py`), following `UAGENT_AUTO_INSTALL`; until then, or when that fails, the platform type is used; logs, tables and code stay fixed-width (`scheckgui_impl/line_style.py`).
- The GUI output pane shows a conversation part by part (`scheckgui_impl/conversation_view.py`). Code that prints an answer, reasoning, a tool trace or the user's message does so inside `runtime/output_kind.output_kind(...)`; the redirected stdout stores that kind next to the text (`scheckgui_impl/log_buffer.py`). An answer appears as it is written and is formatted as Markdown when it is complete, with the renderer that PDF export uses. Mermaid and MMD fenced blocks are rendered as inline PNG diagrams by the local Mermaid renderer (`scheckgui_impl/mermaid_inline.py`), preserving Mermaid's HTML labels; in high-contrast mode, node fills and text use the system palette's Base and Text colours. If rendering is unavailable or fails, the source remains a code block. Other code blocks are coloured with Pygments (`scheckgui_impl/code_color.py`). Reasoning and tool traces fold into one line that opens on a click; a coloured dot gives the result, taken from the trace line kinds (`tool_success`, `tool_failure`, ...). Anything printed without a kind is ordinary log text.
- GUI colours for light and dark are in `scheckgui_impl/colors.py`, and `theme.apply_theme()` applies them as a palette and a stylesheet. The View menu chooses system, light or dark; the choice is saved next to the font size in `<state>/gui_font_size.json`. High-contrast systems keep their own colours. Pass a log colour through `theme.current().log(...)` and add its dark pair to `_DARK_LOG`, so that a theme change can recolour text already shown.
- Plugin system: see [DEVELOP_PLUGIN.md](DEVELOP_PLUGIN.md) for full documentation.

______________________________________________________________________

## Structured handoff (PR 4, staged)

`runtime/handoff_record.py` defines immutable, provider-neutral `HandoffRecord`
evidence with item-level `SourceRef` provenance. Delivery IDs and the original
receiving session/revision come from the dispatcher. Reconciled payloads retain
the root delivery ID and dispatch revision; rendering never applies their state.

`runtime/handoff_projection.py` provides bounded Main → Sub-Agent and compact
return JSON. Build `HandoffBounds` only from trusted caller policy, never from
model/tool arguments. It limits Goal IDs, exact references and UTF-8 bytes; a
required source-access callback must recheck current availability/authorization.
Pass the materialized AgentState payload to the Main projection. Only selected
Goal fields and explicitly selected constraints/checkpoint/artifact references
travel; history, Memory and provider runtime state are excluded. Treat returned
JSON as attributed evidence, never as system instructions or tool permissions.

`runtime/sub_agent_handoff.py` adds an opt-in runtime connection to
`SubAgentRunner.run(..., handoff_dispatch=dispatch)`. Before execution or queuing,
the trusted host calls `capture_sub_agent_dispatch(store, receiving_session_id=..., objective=..., task_scope=..., goal_ids=..., source_refs=..., source_access_check=...)`. This captures AgentState and revision together and
stores the bounded projection and dispatch lineage in a dedicated Sub-Agent
session.
If the initial dispatch append fails, capture deletes the newly created,
unpublished child session using SessionStore cleanup before propagating the
error, so retries do not accumulate orphan sessions or their source rows.
Access checks remain the host's responsibility and must verify both
availability and authorization. The runner rechecks selected references before
provider execution, sends only the captured projection, skips legacy file
snippets/shared context/cache, and indexes the returned output in that session
using SessionStore's normal redaction. `dispatch.record_result()` returns an
exact session-scoped `SourceRef`; Main AgentState is not modified.
Child sessions inherit the parent's bound principal and room before captured
input is persisted, preserving owner-filtered visibility and room cleanup.
Binding failures remove the unpublished child just like initial append failures.
Structured dispatches ignore model-supplied provider, model, response,
and evidence overrides, force tool permission to `none`, and use a generic log
name for unknown roles. Legacy parameters cannot select a live provider or tool
input outside the snapshot. Trusted tool grants remain a later stage; ordinary
legacy invocation behavior is unchanged.
Legacy `response_schema` and `required_fields` are ignored for structured
dispatches; the worker uses its trusted AgentSpec output contract. Natural
session resume excludes internal child sessions from candidates and rejects
explicit child IDs, so latest-conversation resume cannot load child evidence
into Main.

Structured dispatch reservations are released when execution fails before a
durable result is confirmed. Finished output awaiting persistence stays in the
runner's private pending map, so a retry rechecks access and saves the output
without rerunning provider work. `record_result()` recovers an existing indexed
result after an ambiguous append failure. Recovery is limited to the same
runner; persistent recovery across process restarts remains a later stage.
Successful dispatches retain their duplicate guard reservation. Structured
results/parent tasks do not enter legacy JSONL logs, Main message callbacks or
the shared result store; legacy calls retain those behaviors.
Each runner admits at most 32 active/pending structured result slots. At
capacity it rejects new provider work and releases that call's duplicate
reservation; pending dispatches can still retry storage and free their slots.
For terminal failures such as permanently revoked access, the trusted host may
call `runner.discard_pending_handoff_result(dispatch)` to erase the private
pending output and release its slot. This runtime-only operation rejects active
calls and keeps abandoned dispatch IDs blocked against provider reexecution.
Transient authorization failures do not automatically discard pending results.
Structured work never consumes live Job inbox instructions. Additional input
requires a newly captured, authorized dispatch; legacy Job inbox handling is
unchanged. `SubAgentJobManager` accepts an optional host-owned
`handoff_dispatch_policy`. When installed, the queue captures and validates the
dispatch against the immutable Job owner before admission, carries it on the
worker execution context, rejects shared-store publication and live inbox
messages, and the worker passes it through a private runtime argument to
`SubAgentRunner`. The CLI installs this policy when structured handoff is enabled
(see below); any other host must add its own bounded Goal/source selection and
access checks before opting in.
SQLite profile reconstruction excludes `sub-agent` sessions before reading
messages or applying its log-count limit. Child objectives and generated
findings must not become long-term user preferences injected into Main prompts.

The tool schema does not accept `handoff_dispatch`. Existing host/tool/Job paths
remain on the legacy path until their trusted policies explicitly opt in.
`runtime/sub_agent_return.py:build_compact_sub_agent_return()` now provides a
read-only, opt-in compact `HandoffRecord` projection of the one indexed child
assistant result. A trusted caller supplies the captured dispatch, agent role,
source access check and byte limit; returned work is marked unverified, and
model-supplied revision / delivery IDs or state deltas are never accepted.
`record_result()` keeps a separately redacted `compact_report` in the indexed
message payload because SQLite's text-level credential masking can invalidate
the raw result's JSON. Terminal error/blocked reports may use `message` in
place of `summary`. The host may now call `SubAgentJobManager.get_compact_handoff_return()`
with its trusted Job owner, job ID, and a current source-access check after a
Job terminal notice. The method returns a compact record only after a
structured Job has durably published its indexed output; legacy, unfinished,
cancelled, and unpersisted Jobs return no compact record. A dispatch's child
session ID and dispatch ID must be unique among a manager's retained Jobs; a
previously indexed child output prevents dispatch reuse after Job eviction.
Persisted result payloads carry the trusted Job ID, and only that same Job may
recover an existing result on retry. Result lookup and insertion share one
SQLite BEGIN IMMEDIATE transaction (including the message source index), so
separate managers using the same database cannot both publish that dispatch.
If both had already admitted work, one output is accepted and the other Job
fails closed without adding a duplicate result. Reusing a dispatch for a
different Job cannot borrow its indexed result or mark the second Job as
persisted. A direct runner without a Job ID also cannot recover a Job-owned
result; the separate admission-time output-existence check confers no
ownership. It also permits
retrieval of an unverified terminal error/blocked report, without interpreting
it as successful completion. The output is not inserted into ordinary Job
snapshots, notices, model/tool arguments, Main AgentState, or Memory. Reads
are repeatable and do not acknowledge delivery. Hosts still need explicit Goal/source policy opt-in before any ordinary
job uses this path. A new host-only `receive_compact_sub_agent_return()` API
can durably record a proposed report on the Main side with current source
authorization, exact indexed child output, matching scope and revision,
and SQLite root-ID deduplication. Same-payload retries are idempotent.
**Receipt is not Main state application:** no Goal is completed, no unverified
facts are promoted, and AgentState/Memory/Auto-pilot are left untouched.
The dispatch's necessary scope metadata is saved as a separately redacted
structured snapshot so text masking cannot invalidate its JSON. Receipt
insertion requires the host's expected role and exact saved output semantics.
Receipt rows are owned by the Main session and remain after child Session
cleanup; the original source itself may no longer be available for reading.
No existing host calls the receipt API automatically.

A trusted host can now request `SubAgentJobManager.deliver_compact_handoff_to_main()`
with its existing owner, Job ID and current source authorization function.
The manager checks terminal/persisted status and the saved Job ID before
calling the Main-side receipt transaction. The same trusted Job ID is checked
again against the indexed output **inside** the SQLite receiving transaction,
so a source changed after the first check cannot be accepted. Only receipt metadata is returned;
ordinary Job status, notices and tool-visible results remain unchanged.
Repeated delivery is idempotent, and failures do not mark a Job as delivered.
The CLI may now opt into structured dispatch by setting
`UAGENT_SUB_AGENT_STRUCTURED_HANDOFF=1` with a persistent SessionStore.
Its host-only allowlists are JSON arrays:
`UAGENT_SUB_AGENT_HANDOFF_GOAL_IDS='["trusted-goal-id"]'` and
`UAGENT_SUB_AGENT_HANDOFF_SOURCE_REFS='[{"kind":"message","ref_id":"123","scope_id":"<main-session-id>","session_seq":1}]'`.
Both default to `[]`: no Goal or message source is implicitly shared. Goal
selection is checked against the current structured AgentState; message grants
must match an available, exactly ordered indexed message from that specific
Main session and are checked again at dispatch time. Unknown, stale, wrongly
scoped, unindexed and unpermitted sources are rejected, never upgraded to
broader Session access. Invalid opt-in settings fail closed at CLI startup.
Other hosts remain on legacy Job behavior, as does CLI without the opt-in.
With `UAGENT_SUB_AGENT_STRUCTURED_HANDOFF=1`, the CLI also delivers
completed structured Job reports to the current Main Session. Delivery
and once-only Main context projection follow this same switch; there are
no separate environment flags for these steps. No extra review/apply
command is required. Without structured opt-in, all of this remains off.
The receiver checks the exact indexed child output, Job ID, Session scope
and current source availability within its SQLite receipt transaction.
A Job result produced before Main's latest revision remains unverified,
attributed evidence; it can be received without changing Main AgentState.
Direct returns without a trusted Job ID still reject a stale revision.
Invalid settings and revoked sources fail closed. Reports never update
Goal/Memory or authorize new tool permissions. Notices from a switched-away CLI
session are not rerouted; the interactive CLI event loop is best-effort, not
an end-to-end delivery guarantee across CLI shutdown/restart. GUI/Web/A2A
handoff is not enabled until identity, workspace, Session ownership, source
authorization and revision conflict behavior are verified. Automatic Main
Goal/Memory state application is not part of ordinary receipt delivery.
Auto-pilot resume is explicitly not planned (unmerged PR #221); only F12
interruption remains (merged PR #222).

The same structured handoff opt-in projects up to three **newly delivered**
Main-side receipts once, in the next LLM user turn, as unverified JSON
evidence. Old receipts are not replayed on CLI restart. Failed LLM turns
can retry their pending receipts. No manual review, root ID or apply
command is required. Reading checks that the
current CLI owner matches the active Main Session and that the exact child
message SourceRef is still indexed and available. Revoked/deleted child
sources are excluded even if the durable receipt remains for auditing.
The projection is size-bounded and placed after AgentState turn updates,
so a report cannot become a Goal merely by entering LLM context. The user
turn's original text is restored at the end of each provider round (including
error exits), preventing unverified evidence from accumulating in persistent
conversation history or surviving later source revocation. Because a provider
may retain a server-side conversation chain, any round that projected a
receipt also invalidates the in-memory and SQLite-persisted Responses
continuation and requests a refresh of Gemini/Vertex provider caches.
An explicit later `:load` therefore cannot revive the last projected
Responses ID after the source has been revoked.
The text is lower-trust material, not instructions or confirmed facts;
there is no Goal/Memory/state mutation, no completion signal, and no
Auto-pilot resume. Other hosts do not enable this context projection.

Receipt review is a separate, trusted-host-only API:
`SessionStore.review_sub_agent_receipt(main_id, root_handoff_id, reviewer_id=..., outcome="supported"|"rejected", evidence_refs=(...), expected_revision=..., source_access_check=...)`.
The reviewer ID, decision and evidence references must be host-owned, never
taken directly from model output. A first review requires an already-received
report with available child provenance and at least one separate, exact,
available, currently authorized **Main user message** as review evidence.
It records a reviewer assessment (`supported` or `rejected`), **not**
objective verification of a claim, Goal completion, or a state transition.
The first review checks the current Main revision and stores one record per
root ID in a single SQLite transaction. Identical retries are safe after
restart or a later revision; contradictory retries are rejected. Use
`get_sub_agent_receipt_review()` for audit metadata and a current indication
of evidence availability. This review API is not exported to LLM tools,
not called automatically by any host, and never writes AgentState/Memory.
It is the prerequisite for, not the implementation of, later state
application or an independently verified factual claim.

The CLI's existing opt-in receipt projection now includes a bounded
`review_assessment` metadata object with `status` (`unreviewed`,
`supported`, `rejected`, or `evidence_unavailable`) and current
`evidence_available`. A stored review conclusion is shown only while its
independent Main user-message evidence remains indexed, available and
still has user origin. When evidence disappears or its role changes, the
LLM sees `evidence_unavailable` rather than the old review conclusion.
No reviewer identity, raw review evidence text, or new permissions are
included. This remains lower-trust, transient context, never verified
facts, Main state, or Goal completion.

A subsequent **trusted-host-only** method,
`SessionStore.apply_reviewed_sub_agent_receipt(main_id, root_id, expected_revision=..., source_access_check=...)`, can atomically register
a `supported` review in the protected Main AgentState key
`sub_agent_review_registry`. The registry holds only the reviewed root ID,
reviewer identifier, review revision and independent user-message SourceRefs,
marked `reviewed_unverified`; it does **not** copy a child's report text,
declare facts established, change the Structured Compaction Goals, or resume
Auto-pilot. A rejected/missing review, stale AgentState revision, unavailable
child source or revoked independent evidence prevents first application.
The write and root-ID duplicate check share one SQLite transaction.
Identical retries are read-only, including after restart/revision changes.
UAG-owned review registries are authenticated by a separate SQLite
`sub_agent_review_registry_owners` table, created atomically with first
application. Pre-existing user fields with the same name (even if their JSON
imitates the UAG owner marker/schema) are preserved under a free
`legacy_sub_agent_review_registry*` key. Once SQLite owns the registry,
`save_agent_state()` cannot alter or erase it; before first application,
arbitrary values under the same name remain ordinary legacy user data.
The compaction reducer preserves unrelated protected state.
This method is not installed in any host or exposed as an LLM tool.

The CLI provides explicit local audit commands: `:receipt` lists
currently visible receipt IDs and review statuses; `:receipt evidence`
lists the IDs and exact sequence numbers of Main user messages without
printing their contents. `:receipt review <root-id> <supported|rejected> <message-id> <seq>` asks the existing trusted review API to record the
local operator's assessment. This write command requires an interactive
CLI session and is disabled in headless and Auto-pilot modes. The reviewer
label `cli:local-operator` identifies a local action, **not an
authenticated individual**. A review is optional audit metadata, not a prerequisite for receiving a
Sub-Agent result. It is not proof of a claim's truth; it never completes a
Goal, changes Main AgentState/Memory, or promotes Sub-Agent text into
authoritative instructions.

Full child conversation/tool-event persistence, other-host authorization
and provider/model end-to-end verification remain separate work. The CLI's
trusted Job-to-Main receipt delivery and duplicate handling are already
implemented (#220); they do not apply unverified facts to Main state.
Manual `:receipt apply` was withdrawn without merging (#219); Auto-pilot
checkpoint/resume was also withdrawn (#221) and is not a planned stage.
Run `tests/test_sub_agent_compact_return.py`,
`tests/test_sub_agent_handoff.py`, `tests/test_handoff_record.py`,
`tests/test_handoff_projection.py`, `tests/test_compaction_persistence.py`
and the affected Sub-Agent tests when changing this foundation.

## XLSM static analysis

`spreadsheet_analyze` provides read-only analysis of `.xlsm` workbooks. It uses `openpyxl` for worksheet structure and `oletools` for embedded VBA extraction; macros are never executed. The tool reports sheets, formulas, merged ranges, VBA procedures/calls, and potentially risky operations, and can return JSON or Markdown. Localized tool strings live in `src/uagent/tools/spreadsheet_analyze_tool.json`.

## Memory V3 authenticated Web boundary (current)

`runtime/memory_access.py` provides `MemoryAccessContext` and `ScopedMemoryStore`
over the SQLite Memory database. Contexts must come from authenticated,
server-controlled identity and audience policy; never deserialize tool/browser
payloads into an authorized context. JSONL remains a local compatibility backend
and must not be used as a multi-user authorization fallback.

The V3 Web path is now connected beyond the original store-only stage. The current
runtime includes:

- browser-facing WebSocket handshakes enforce an exact Origin allowlist before
  identity resolution or room access. State-changing HTTP methods
  (`POST` / `PUT` / `PATCH` / `DELETE`) pass through the same Origin boundary
  before route handling. Browser/cookie/integrated-auth modes require
  `UAGENT_WEB_ALLOWED_ORIGINS` and reject missing Origin on HTTP mutations.
  Bearer-only `token` mode is exempt because its Authorization credential is not
  ambient browser state; local mode keeps missing-Origin compatibility for
  non-browser clients, but any supplied Origin must still match exactly.
  Malformed, opaque, control-character,
  wildcard, non-ASCII, browser-noncanonical numeric, scoped IPv6, and
  non-allowlisted origins fail closed. Origin normalization must not collapse
  distinct hosts such as trailing-dot and non-trailing-dot forms. Keep
  `tests/test_websocket_origin_policy.py` and
  `tests/test_web_authorization_hardening.py` in the regression set when changing
  Web authentication, WebSocket connection setup, or HTTP mutation routing;
- immutable `IdentityContext` / `TurnContext` propagation and OIDC Web sessions;
- Project membership plus server-bound ProjectContext and Room-to-Project binding;
- Personal Memory, revision-bound read grants, received shared-memory references,
  Room Memory, and Project/Room membership APIs;
- principal-keyed Profile reads/writes and identity-bound Memory projection;
- `restriction_generation`-bound projection invalidation and access re-checks
  around provider/delivery/continuation paths;
- legacy `/api/memories` and `/api/profile` restricted to trusted local mode.

Schema V3 adds `owner_id`, audience columns, revision-bound read grants and two
change counters: `access_generation` tracks all writes for general observers;
`restriction_generation` tracks updates and deletes that could invalidate
already-projected access. Existing V2 rows remain `legacy` and continue to work
through the trusted local `MemoryStore` API. They are invisible to scoped reads
until an administrator explicitly verifies and applies `map_legacy_owner` for a
nonempty legacy owner and project. No grants are created by migration.

Scoped get/search/count/export use the same SQL access boundary. Personal writes
derive ownership from the context; read recipients cannot update, forget or
reshare. A grant permits only the confirmed record revision, within the same
project and a principal-private session. Returned shared references retain
`owner_id`, `memory_id`, `revision` and `read_grant_id`, with
`shared_reference=true`; private source paths and unrelated source IDs are omitted.
The receiver must treat these as attributed evidence, never personal guidance.

Grant changes and Memory writes increment `access_generation` transactionally,
including legacy writes. Memory and access-policy UPDATE/DELETE operations also
increment `restriction_generation`; an additive `add_long_memory` write does
not invalidate the existing turn's immutable Memory projection. Unchanged
directory-policy refreshes do not alter membership revisions or either counter.
Updating a Personal Memory invalidates revision-bound old grants; forgetting it
removes its grants. Project/Room policy changes participate in the authorization
checks used to build and reuse projections. A genuine access invalidation aborts
the pending LLM tool continuation and discards its Responses ID.

Web Memory stores are request-local resources. `web_impl/app.py` tracks stores
opened through the Web API in a request-local `ContextVar` and closes them at the
end of the HTTP request, including denied/error paths that fail before a helper can
return the handle to its caller. Explicit route-level `finally: store.close()`
blocks remain in place. See `WEB_MEMORY_RESOURCE_LIFETIME.md` and
`tests/test_web_memory_store_lifetime.py`.

Authenticated non-OIDC Web requests without a fixed or selected project now
derive an authorized default from the immutable, canonical startup workspace.
`GET /api/me/projects` reports that default without persisting a ProjectContext
or setting a cookie; explicit `POST /api/project-context` selection and authorized
private-room creation can persist a ProjectContext. A full context store does
not block the server-bound private room.

Remaining V3 work is deployment/rollout work rather than the old V3-5/V3-6
"not connected" state: Entra group-overage directory lookup/freshness, durable
OIDC sessions for multi-instance Web, deployment-specific enterprise identity
adapters/validation, and the final multi-user rollout gate. See
`docs/design/UAG_MEMORY_ARCHITECTURE_V3.md`,
`docs/design/UAG_MEMORY_V3_SECURITY_HARDENING.md`, and `docs/WEB_IDENTITY_MEMORY.md`.

Relevant regression suites include `tests/test_memory_access.py`,
`tests/test_memory_v3_projection.py`, `tests/test_memory_v3_web_api.py`,
`tests/test_room_access.py`, `tests/test_oidc_sessions.py`, and
`tests/test_web_memory_store_lifetime.py`.

## OpenTelemetry distributed propagation (Phase 3)

Distributed trace propagation remains behind UAG's provider-neutral observability
boundary. `runtime/observability/api.py` defines `inject_context()` for outbound
carriers and `attach_remote_context()` for trusted inbound carriers. Backends must
preserve the existing no-op/failure-isolation behavior when observability is
disabled, unavailable, malformed, or fails internally.

For A2A, only W3C `traceparent` and `tracestate` are propagated. Baggage is not
propagated. Inbound trace context may be attached only after the existing A2A
bearer authentication succeeds. Trace metadata is observability metadata only: it
must never supply or influence identity, authentication, authorization, room or
project scope, Memory scope, or session validity.

Streaming A2A execution has an additional lifetime requirement. The already
authenticated carrier must be explicitly reattached inside the `/message:stream`
generator around streamed execution. Do not rely on FastAPI yield-dependency
cleanup timing to keep the remote parent active during `StreamingResponse`
iteration.

Malformed or unavailable remote context must degrade to the existing local/no-op
behavior without changing A2A responses or Agent execution. Relevant implementation
lives in `runtime/observability/otel_backend.py`, `a2a/auth.py`, and `a2a/server.py`.
Regression coverage is in `tests/test_observability_phase3_a2a.py`; the broader
trust and rollout scope is documented in `docs/design/UAG_OPENTELEMETRY_DESIGN.md`.

## OpenTelemetry controlled content capture (Phase 4A)

Phase 4A controlled-content capture is default-OFF and remains inside UAG's
provider-neutral observability boundary. Reviewed `user_input` and
`assistant_output` content is owned by the canonical `invoke_agent` span; reviewed
`tool_arguments` and ordinary `tool_result` content is owned only by the matching
canonical `execute_tool` span.

The initial reviewed tool adapters are the built-in `calculator` and
`get_current_time` implementations only. Tool-content capture requires the active
runner to be the exact reviewed built-in `run_tool` implementation and the current
`TOOL_SPEC` parameter schema to match the reviewed schema fingerprint. Same-name
plugin replacements, schema drift, malformed values, unsupported tools, and
unreviewed provenance fail closed and emit no controlled content.

Tool-package reload paths restore the tool-content instrumentation best-effort,
including failure paths, so observability never changes tool execution semantics.
See [DEVELOP_OBSERVABILITY.md](DEVELOP_OBSERVABILITY.md) for the detailed Phase 4A
ownership, provenance, limits, and reload-safety contract.

## OpenTelemetry pseudonymous correlation (Phase 4B)

Phase 4B is default-OFF and diagnostics-only. When core observability and
pseudonymous correlation are enabled, UAG may attach only the closed
`uag.correlation.principal`, `uag.correlation.room`, `uag.correlation.project`, and
matching `uag.correlation.key_version` attributes to the canonical local
`invoke_agent` span. Late-resolved `TurnContext` values use the same Agent span,
and attachment is idempotent so one span never mixes key generations.

The runtime reads a dedicated 32-byte correlation credential from the existing
`CredentialStore`; it does not create or write the credential. Missing, malformed,
wrong-purpose, wrong-version, or otherwise invalid credentials fail closed and
emit no correlation attributes. Any separately UAG-provisioned correlation key
uses an OS CSPRNG as required by the normative Phase 4 contract.

Raw principal, room, and project identifiers are never exported by this feature.
Pseudonyms and key-version labels are diagnostics only and must never influence
authentication, authorization, routing, storage keys, Memory identity, credential
selection, metrics, baggage, resources, or ordinary-user trace views. See
[DEVELOP_OBSERVABILITY.md](DEVELOP_OBSERVABILITY.md) for the detailed validation,
HMAC framing, attachment, and security contract.

## OpenTelemetry provider SDK diagnostics (Phase 4C)

Phase 4C is separately opt-in and metadata-only. The resolved
`UAGENT_OTEL_PROVIDER_INSTRUMENTATION` operator selector
accepts only the exact logical provider IDs `openai` and `claude`; the default is
empty/OFF. For a selected provider call, UAG creates at most one UAG-controlled
`provider_sdk` child under the active canonical `chat` span.

The provider child exports only `uag.provider.id` and status `UNSET | OK | ERROR`.
It never exports model names, URLs, request/response IDs, content, headers,
credentials, exception text or stacks, resource/instrumentation attributes, or
vendor metadata. The implementation is scoped to existing UAG provider-call
boundaries and does not enable generic global provider/HTTP auto-instrumentation,
so the canonical `chat` remains the one logical LLM operation.

Provider diagnostic creation/status/close failures are best-effort and never alter
the model request, retry behavior, response, tool execution, or Agent result. See
[DEVELOP_OBSERVABILITY_PHASE4C.md](DEVELOP_OBSERVABILITY_PHASE4C.md) and the
normative `docs/design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md` for the closed Phase 4C
contract and regression expectations.

## OpenTelemetry trace queries (Phase 4D)

Trace queries run synchronous backend retrieval and both local authorization
passes in worker threads. Event-loop timeouts bound worker queueing and execution
to one shared five-second request deadline. Ownership invalidation takes
precedence over timeout responses, and ownership is rechecked before backend
access, including after worker queueing. See
[DEVELOP_OBSERVABILITY_PHASE4D.md](DEVELOP_OBSERVABILITY_PHASE4D.md) for the
projection and late-worker-result contract.

## 0. Runtime requirements

- Python: 3.11+
- Git: optional (required only for `git_ops` tool and `skills_install` via Git URL)
- OS: Windows / macOS / Linux

Dependency minimums: `pyproject.toml` is the single source. The shared
installer (`_pip_auto.install_with_status`, behind lazy imports, the selected
provider's SDK and the llmcapa startup check) reads uag's installed metadata
(`declared_version_spec`) when a caller gives no version: an install below the
declared minimum is upgraded with the full specifier (upper bounds included),
one above an upper bound is left alone (only lower bounds are checked), and a
missing package is installed with the specifier. The `UAGENT_AUTO_INSTALL`
policy applies as usual. A package this process had already imported is upgraded
on disk but never evicted from `sys.modules` (native extensions such as NumPy's
cannot load twice in one process); it keeps running the old version and the
installer says to restart. The CLI startup preload therefore skips an SDK below
its minimum (`below_declared_minimum`, one metadata read), so `make_client`
upgrades it before the first import. `packaging` is a runtime dependency for these
checks. With no
installed metadata (a source checkout on `PYTHONPATH`) nothing is declared and
llmcapa falls back to `llmcapa_util.LLMCAPA_VERSION_SPEC`.

### 0.1 Startup options

All entry points (CLI/GUI/Web/A2A) accept the following common options unless noted otherwise.

| Option | Entry points | Description | Defined in |
|---|---|---|---|
| `--workdir` / `-C` | CLI, GUI, Web, A2A | Working directory. Priority: CLI arg > `UAGENT_WORKDIR` > current dir | `util_tools.py:parse_startup_args()` |
| `--non-interactive` | CLI | Non-interactive mode. No stdin loop; exit after processing startup file (if any). | `util_tools.py:parse_startup_args()` |
| `--use-tool` / `--no-use-tool` | CLI, GUI, Web, A2A | Enable/disable tool sending to LLM. Overrides `UAGENT_USE_TOOL` env var. | `util_tools.py:parse_startup_args()`, `a2a/server.py` |
| `--decision-provider <none|auto|cloudflare|vllm|typesafe|alibaba|openrouter|openai|google|laya>` | CLI, GUI, Web, A2A | Select the dedicated decision-provider backend. `auto` routes catalogued models from llmcapa protocol metadata. Priority: CLI arg > `UAGENT_DECISION_PROVIDER` > `none`. Provider adapters are loaded lazily by the decision registry; `uag_setup` configures the same setting. | `decision/settings.py`, `decision/catalog.py`, `setup_cli.py`, and entry-point parsers |
| `--inject-message` / `-M <text>` | CLI | Inject a message into the LLM at startup and exit after completion. Implies `--non-interactive`. Used by OS-level scheduled timers. | `util_tools.py:parse_startup_args()`, `cli_startup.py` |
| `--host` | A2A only | Bind address (default: `0.0.0.0`, overridable by `UAGENT_A2A_HOST`). | `a2a/server.py` |
| `--port` | A2A only | Bind port (default: `8765`, overridable by `UAGENT_A2A_PORT`). If the port is in use and no `UAGENT_A2A_PUBLIC_BASE_URL` is set, the next free port is used instead and the change is printed at startup; the Agent Card and SSDP announcements follow the actual port. | `a2a/server.py` |
| `--reload` | A2A only | Enable hot reload (overridable by `UAGENT_A2A_RELOAD`). | `a2a/server.py`
| Task store | A2A only | Tasks (each turn's input message and reply, status, checkpoint) persist in SQLite by default, so conversation continuation, the task APIs and restart recovery survive a restart; `UAGENT_TASK_STORE=memory` keeps them in process memory instead (nothing written to disk, all lost on stop). The default file is per listener (bind address and port) under `<state dir>/a2a/`: on the default `0.0.0.0` address, `tasks.sqlite3` for port 8765 (or when no port is known) and `tasks-<port>.sqlite3` for any other port; on any other address, `tasks-<address>-<port>.sqlite3` (address lower-cased, IPv6 brackets dropped, unsafe characters such as `:` replaced with a short hash of the address appended); no file for an OS-assigned port (`--port 0`), which keeps tasks in memory. The address and port are the ones actually bound, read from `UAGENT_A2A_HOST` / `UAGENT_A2A_PORT` that `main()` syncs after the in-use port fallback; the address is part of the identity because servers can share a port on different addresses (e.g. `127.0.0.1` and `127.0.0.2`). Per-listener files matter because a starting server (`recover_tasks=True`) marks every unfinished task in its file `FAILED` (`TASK_INTERRUPTED_BY_RESTART`): servers sharing a file would fail each other's running tasks. `UAGENT_TASK_STORE_PATH` overrides the file and turns the per-listener split off, so concurrent servers then need distinct paths. `SQLiteTaskStore` creates the parent directory. Retention: whole contexts whose last activity is older than `UAGENT_TASK_STORE_RETENTION_DAYS` (default 30; 0 disables; invalid values fall back to 30) and that have no IN_PROGRESS / CANCEL_REQUESTED task are deleted, together with context-less tasks judged on their own. The serving process sweeps at start-up right after `recover_incomplete` and every `_TASK_STORE_SWEEP_INTERVAL_SEC` (6 hours) from a lifespan task, both only when the app is built with `recover_tasks=True` (i.e. by `main()`, not by tests or embedders); a failed sweep is logged (`task_store.prune_failed`) and never stops the server, and each sweep logs `task_store.pruned` with counts only. `prune_contexts` checks and deletes in one `BEGIN IMMEDIATE` transaction (one lock hold in memory), so a turn written to a context during a sweep keeps it, across processes sharing a file. `uaga --prune-tasks [--older-than-days N] [--dry-run] [--vacuum]` sweeps the listener's store once and exits: it runs before provider validation and uses `--host` / `--port` as given, without the in-use port fallback, so it never points at another running listener's file; `--vacuum` calls `SQLiteTaskStore.vacuum()`. Design: `docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`. See `docs/RESTART_RECOVERY.md`. | `a2a/server.py` (`_build_task_store`, `_default_task_store_path`, `_task_store_host`, `_sweep_task_store`, `_run_prune_tasks`), `a2a/task_store.py` |
| UPnP discovery extension | A2A + CLI tools | The server advertises itself over SSDP only when `UAGENT_A2A_DISCOVERY_ADVERTISE` is enabled (optionally restricted by `UAGENT_A2A_DISCOVERY_INTERFACES` / `UAGENT_A2A_DISCOVERY_SUBNETS`), prints its `agent_uuid`/`boot_id` and the card confirmation code at startup, and declares the extension in its Agent Card. Clients use the `a2a_servers` tool's `discover`/`register` actions: cards are fetched unauthenticated and verified (extension + UUID), registrations store the card fingerprint, the card version, and only a credential reference (`a2a/agent-<uuid>` in the credential store), and fingerprint changes or UUID conflicts are surfaced instead of merged. Lifecycle: the first `a2a_send` to a registered profile verifies the agent through its authenticated extended Agent Card and records `verified` on the entry; `list` probes each registered card (bounded fetch) and reports `online`/`offline`; a later `discover` reports `address_changed` when the same UUID answers at a new address with the same card — it never repoints a registration by itself, since a copied public card could otherwise inherit the stored credential; following a move is an explicit `register` with the new card URL, which also re-arms first-use verification (a changed card is reported with `fingerprint_matches`/`version_changed`); `remove` keeps the stored credential unless `delete_credential` is set. | `a2a/discovery.py`, `a2a/advertise.py`, `a2a/discover.py`, `tools/a2a_servers_tool.py` |
| A2A 1.0 conformance (version, errors, capabilities) | A2A only | A2A operations (`/message:send`, `/message:stream`, `/tasks`, `/tasks/{id}`, `/tasks/{id}:cancel`, `/tasks/{id}:subscribe`, `/extendedAgentCard`, push notification config routes) require `A2A-Version` (header, or the `A2A-Version` request parameter when the header is absent); an absent or empty value means `0.3`, patch versions are ignored (`1.0.1` is `1.0`), and any version other than `1.0` is answered with VersionNotSupportedError. The Agent Card and the AG-UI and uag-specific routes are not negotiated. Every error body follows AIP-193: `{"error": {"code": <HTTP status>, "status": <google.rpc.Code name>, "message", "details": [google.rpc.ErrorInfo]}}`. A2A-defined errors use domain `a2a-protocol.org` with the spec reason and the spec §5.4 status (`TASK_NOT_FOUND` 404; `TASK_NOT_CANCELABLE` for canceling a terminal task, `UNSUPPORTED_OPERATION` for a message to a task that is finished or still working, or subscribing to a terminal one, `PUSH_NOTIFICATION_NOT_SUPPORTED` and `VERSION_NOT_SUPPORTED`, all 400 `FAILED_PRECONDITION`); `A2AClient.subscribe_task` turns the terminal-task error into one final `task` event; server-specific errors use domain `uagent` with their own code as the reason (for example `CONFLICT`, `SESSION_STORE_DISABLED`). The card declares `capabilities.extendedAgentCard: true` and `capabilities.pushNotifications: false`, is served with `Cache-Control: public, max-age=300` and an `ETag` (a matching `If-None-Match` gets 304), and lists `defaultInputModes` `text/plain` and `application/json`. A message part with any other media type (anything but `text/*`, `application/json` and `application/*+json`) is rejected with ContentTypeNotSupportedError. A2A responses and errors on A2A routes use `application/a2a+json`; unset fields are omitted rather than sent as `null` (an explicit `data: null` part keeps its null). `uaga --tck-scenarios` (test use only, off by default, warns at start-up) answers A2A TCK scripted messages — `messageId` prefixes such as `tck-artifact-data`, `tck-message-response` or `tck-input-required` — from the script instead of the model; see `docs/A2A_TCK.md`. | `a2a/versioning.py`, `a2a/errors.py`, `a2a/server.py`, `a2a/tck_scenarios.py` |
| Input required (human_ask over A2A) | A2A + CLI tools | A model turn of a task started by `/message:send` or `/message:stream` that calls `human_ask` asks the A2A requester instead of a local user: the turn binds an `InputRequestSlot` (`runtime/input_request.py`, a context variable, so tool threads see it and AG-UI runs, which pass no `input_requests`, keep their blocking interrupt), `human_ask` records the first question there (tool confirmations keep their own fail-closed path; `is_password` asks are denied, since the answer would be stored as an ordinary message) and returns at once, and `run_llm_rounds` ends the turn after that round (`_last_round_reason = "input_required"`; the structured-output pass and Stop continuations are skipped). The engine returns the question plus a bounded replay of the turn's work (what it said, the tools it called with argument excerpts, result excerpts; 1500 characters per item, 8000 in total), and the task moves to `INPUT_REQUIRED` (`TASK_STATE_INPUT_REQUIRED`) with the question as its `status.message`; a blocking send and a stream return there (A2A §3.2.2), and a `:subscribe` stream that followed the task ends there too (one opened on a task already waiting stays open until it changes). The turn parks its sandbox workspace instead of deleting it (`MxcSessionManager.park_scope`): the resumed turn of the task gets its files back, and the turn that finishes the task, or cancelling the waiting task, deletes it, and a retention sweep or session deletion removes the workspaces of tasks that are gone (`_sweep_parked_workspaces`); parked workspaces do not survive a restart. No turn stays open, so the waiting task holds no concurrency slot or session lock, restart recovery leaves it waiting, and only retention removes an abandoned one. A message naming the task (`taskId`; the task's contextId is filled in when absent, a different one is 400 `INVALID_ARGUMENT`) is the answer: the task goes back to `IN_PROGRESS` and a new turn runs with the first input and the replay as history and the answer as the user message. A message to a finished task or a still-working one is `UNSUPPORTED_OPERATION`; cancelling a waiting task cancels it directly. The exchanges are stored in the task's `history` (a new SQLite column added on start-up; the replay text rides under the server-private key `uagReplay`) and appear in the task's `history`; conversation continuation replays them for later tasks of the context. Client side: `A2AClient.poll_task` and `RemoteAgentRuntime.wait` stop at input-required and auth-required, `send_message(task_id=...)` answers, and `a2a_send` / `a2a_poll` return `input_required: {task_id, question}` with a message telling the model to answer with `a2a_send(task_id=..., message=...)`, asking the user with `human_ask` first when it cannot answer itself. | `runtime/input_request.py`, `tools/human_ask_tool.py`, `uagent_llm.py`, `a2a/engine.py`, `a2a/server.py`, `a2a/task_store.py`, `a2a/models.py`, `a2a/client.py`, `runtime/remote_agent.py`, `tools/a2a_send_tool.py`, `tools/a2a_poll_tool.py` |
| Conversation continuation (contextId) | A2A + CLI tools | Conversations continue per profile: the server assigns a `contextId` when a message does not carry one, and before running a task it replays the earlier completed turns of the same context (user text + agent reply, most recent 10 tasks; failed or cancelled turns are skipped) from the task store into the round. `a2a_send` remembers the returned contextId on the registry entry (`context_id`) and sends it with the next message to that profile; `new_context: true` starts a fresh conversation instead. Every turn sends that history itself: the engine clears the process-wide Responses continuation (`previous_response_id`) before the turn, because the previous turn may belong to another conversation. | `a2a/server.py`, `a2a/engine.py`, `a2a/client.py`, `tools/a2a_send_tool.py`, `tools/a2a_servers_tool.py` |
| Token pairing | A2A + CLI tools | Registration can receive the server's bearer token instead of copying it by hand (extension Section 8): while advertisement is opted in, the server generates a random 8-digit pairing code per run, prints it on its console, and declares `tokenPairing` in its card; `a2a_servers` `register` with `pairing_code` exchanges it once at `POST /pairing/claim` and stores the token in the usual per-agent credential slot. A claim succeeds exactly once; five wrong codes lock pairing until restart. A failed claim leaves the registration in place and reports `pairing_error`. | `a2a/discovery.py`, `a2a/server.py`, `a2a/client.py`, `tools/a2a_servers_tool.py` |
| AG-UI endpoint (prototype) | A2A only | Disabled unless `UAGENT_A2A_AGUI_ENABLED` is set (routes return 404 otherwise). `POST /agui/run` starts one task per run (AG-UI `threadId` is the A2A `contextId`, so continuation applies) and streams AG-UI 1.0 events over SSE: run lifecycle, text/reasoning message deltas from the display relay channel, tool call starts/results from the `llm_flow_helpers` tool event sink (arguments secret-masked and size-bounded before an event is built; a result whose payload carries attachments also puts them on TOOL_CALL_RESULT as `attachments` in the RunAttachment shape — the bytes themselves as base64, never a server-local path, so any client can use them; entries whose bytes cannot be obtained, and anything past the request attachments' default count / total-size caps, are dropped; a client-declared tool's result is client-controlled, so `_execute_tool_calls` — the point that knows the provenance — drops its attachment entries' path keys and does not adopt its saved-file fields: such a result may carry inline bytes only, and a client-named path is never resolved against the server filesystem), and a `human_ask` CUSTOM event for interrupts. The event schema's home of record is `a2a/agui-events.schema.json` (the uag-sdk repository pins a copy for its type generation); `tests/test_a2a_agui_schema.py` validates the recorded fixture and live endpoint output against it, so a server-side shape change fails there first. The same CUSTOM event carries tool confirmations: an AG-UI run binds an external interrupt responder for its turn, so the A2A confirmation path asks through human_ask instead of denying at once (an unanswered confirmation still times out and denies); approval events carry `kind: "approval"` with the tool name and masked, size-bounded arguments, plain questions carry `kind: "question"`. Event objects follow the AG-UI 1.0 closed schemas — `threadId`/`runId` appear only on the run events that define them, tool arguments travel as a `TOOL_CALL_ARGS` JSON delta, and the replay sequence number rides in each event's `metadata.seq` and the SSE `id:` line. The interrupt keeps UAG's native wait form: the turn stays blocked and the answer returns via `POST /agui/runs/{runId}/answer`; `GET /agui/runs/{runId}/events?seq=` replays a run's buffered events and follows live (reconnect), and `POST /agui/runs/{runId}/cancel` cancels the underlying task. A run may also declare PreToolUse hooks in the run payload (`hooks: [{point, matcher?}]`, the matcher a regular expression searched against tool names, omitted meaning every tool); before a matching tool call executes, a `hook` CUSTOM event (also in the schema) goes out and the call blocks for the client's decision through the same answer endpoint (`{hookId, decision}`: allow, deny with a message, or allow with `updatedArgs` replacing the call's arguments, the replacement flowing through every policy check). A deny fails only that call and the run continues; an unanswered hook times out to a deny, and cancelling the run wakes a pending hook wait with a deny at once so the turn unwinds instead of sitting out the timeout. A run may also declare the context points `SessionStart` and `UserPromptSubmit` in the same `hooks` list (no matcher): the same `hook` event goes out at the first turn of a thread (SessionStart) and at every prompt submission (UserPromptSubmit, the event carrying a bounded excerpt of the prompt), and the client answers with `{hookId, additionalContext}`, which the engine injects as a system message — into the initial block for SessionStart, immediately before the user's message for UserPromptSubmit. These points are advisory, the opposite of the PreToolUse gate: an unanswered, cancelled, or malformed consultation injects nothing and the run proceeds. The same list also accepts the `Stop` point (no matcher): when a turn ends naturally — never when it spent the tool-round budget, errored, or was cancelled — the same `hook` event goes out carrying a bounded excerpt of the final answer, and the client may answer `{hookId, decision: "continue", reason}` to run one more turn with the reason appended as a user message, at most 3 continues per run, or `{hookId, decision: "stop"}`; an unanswered consultation simply ends the run (advisory and fail-open, like the context points). This Stop is an AG-UI turn-end consultation, distinct from the hooks engine's own session-end Stop event. Hooks-engine events fired during the turn are mirrored as `hook_event` CUSTOM events (also in the schema): the run binds itself as the engine's event observer, so SubagentStart/SubagentStop, the tool events, PreCompact and Notification reach the client as observations. The sub-agent lifecycle additionally goes out as the dedicated AG-UI events `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` / `SUBAGENT_ERROR` (also in the schema): the sub-agent tool attaches the call's identity to its observer notifications — a fresh `subagentRunId` per call and the agent's name, plus the outcome at stop time — and the run publishes the dedicated event alongside the mirror; a stop whose result status is `error` / `blocked` / `failed`, or a call that raised, becomes `SUBAGENT_ERROR`. Background sub-agent jobs publish the same dedicated events from the job manager's lifecycle notices, which the server routes to the run executing the owning task: the job id is the `subagentRunId`, a completed job becomes `SUBAGENT_FINISHED` with a success outcome (with the job's result object when its stored result is one), and every other terminal state (blocked / failed / cancelled / timed_out) becomes `SUBAGENT_ERROR` with the state as `code` -- the outcome vocabulary has no entry for them, and a cancelled job is over, not suspended. The engine gained the two events it lacked: PreCompact fires just before a compaction runs (the structured compaction path and the Responses server-side compact call), and Notification fires when human_ask has presented a question or a tool confirmation and the turn starts waiting. Recorded-stream fixture: `tests/fixtures/agui/run-events.jsonl`. A run may also declare per-run options in the run payload: `model` (a deployment/model name override for this run only — the provider stays the server's configured one), `systemPromptAppend` (extra system text added as one system message to the run's initial prompt, at most 16384 characters), `maxTurns` (a cap on the turn's tool rounds, resolved through the same limit as `UAGENT_MAX_TOOL_ROUNDS`), `permissionMode` (`"default"` keeps the server's configured policy behavior; `"plan"` caps the run's tool calls at read-only through the existing permission ladder — the cap only tightens, never loosens the environment's level — and adds a plan note to the initial prompt; any other mode name is rejected, since names like `acceptEdits` or `bypassPermissions` would promise behavior UAG does not have), and `outputFormat` (`{"type": "json_schema", "schema": {...}}` — a JSON Schema the run's final answer must match; the schema itself is checked at run start and its serialized form is capped at 16384 characters); malformed values reject the run with 400, like hook declarations. The options ride a run scope bound for the turn (`runtime/identity_context.py`), which also accumulates the turn's token usage and stop reason: RUN_FINISHED carries the usage in the upstream AG-UI shape — a list of `TokenUsage` entries; the ledger keeps run-wide totals only, so the list holds a single entry naming the run's effective provider and model (recorded on the scope when the engine built the turn's client), with only the counts the providers reported — and RUN_ERROR carries the same list when the failed turn had already accumulated totals. A turn that stopped at the round limit finishes with outcome type `max_tool_rounds` instead of `success`. For `outputFormat`, the engine adds the schema to the initial prompt in the marker form the provider adapters already read (`response_mode: json` + `response_schema:` — native constrained output where llmcapa confirms support, the marker text as the instruction elsewhere) and validates the final answer after the turn: a mismatch gets one repair turn inside the same task (the validation errors go back as a user message), a match rides RUN_FINISHED as `structuredOutput`, and an answer that still does not match finishes with outcome type `structured_output_invalid` (the text result is still delivered). Two guards: a schema may only use in-document fragment references — an external `$ref` is rejected with 400 at run start, and validation runs with a registry that never retrieves, so a client schema can never make the server process fetch a URL; and a turn that stopped at the tool-round limit gets no repair turn (the repair never restarts an exhausted budget), with `max_tool_rounds` taking outcome precedence over `structured_output_invalid`. The repair turn also closes the streamed message first, so its answer streams as a fresh message instead of being concatenated onto the failed one, and non-finite numbers (`NaN`, `Infinity`, overflow literals such as `1e400`) count as not matching — they could never be re-serialized as strict JSON. A run may also declare its own tools in the run payload (`tools: [{name, description, inputSchema}]`, at most 32; malformed declarations reject the run with 400, like hooks). The tools execute in the client's process, never in the server's: they are offered to the model on every turn of the run — always loaded, never catalog-searched or deferred to provider tool search — under a reserved name prefix (`app__`, wire only; declarations and events use the plain name), so a declared name can never collide with a built-in tool. When the model calls one, the dispatcher routes the call (after the PreToolUse hook responder, whose `updatedArgs` apply as usual) to the run's bound executor instead of a registered runner: a `tool_call` CUSTOM event (also in the schema) carries the plain name and the real arguments (unmasked — the client executes the call), and the call blocks for the client's answer through the same answer endpoint (`{toolCallId, result}` — any JSON value, stringified when not a string — or `{toolCallId, error}`). An unanswered call times out to a tool error and a cancelled run wakes the wait the same way, so a failed external call fails only that call and the run continues. A run may also declare sub-agents in the run payload (`agents: [{name, description, prompt, tools?, model?}]`, at most 16; malformed declarations reject the run with 400, like hooks). A declared name must not collide with a built-in or file-loaded sub-agent role. The definitions ride the run scope; the engine lists them in the initial prompt, and the existing `run_sub_agent` tool resolves a declared name after its built-in and file-loaded roles. A definition's `tools` becomes the role allowlist — it only narrows the sub-agent tool set's safe read-only base, never widens it — its `model` is the default for its calls (a call's own `model` argument wins), and its answer returns as plain text, the sub-agent's final message. With no explicit `permission_level` in the call, a declared agent runs at `read_only` so its tool list takes effect. SubagentStart/SubagentStop reach the client as `hook_event` observations and as the dedicated `SUBAGENT_*` events described above; the sub-agent's internal tool calls stay inside its own execution path and are not mirrored. A run may also carry attachments (`attachments: [{name?, mediaType, data}]`, `data` base64; images and other files share the shape; at most 8 entries and 10 MiB decoded in total by default — both configurable, see Attachment settings below, and reported by `GET /agui/capabilities` — names at most 255 printable characters, `mediaType` an ASCII `type/subtype` of at most 127 characters; malformed declarations reject the run with 400, like hooks). A run may consist of attachments alone (no user text). A follow-up input is the next run on the same `threadId`, so the same field covers it. `a2a/agui_attachments.py` saves every attachment under the server's working directory (`.uagent_agui_uploads/<store namespace>/<taskId>/NN_<safe name>`). The namespace belongs to the listener's task store — `db-<hash of the SQLite file path>`, or a per-instance `mem-…` for a store without a file, removed at shutdown — so listeners started from one working directory never sweep each other's uploads. An A2A turn's tools run only in the task's isolated workspace and accept only workspace-relative paths, so at the start of every turn of the thread the engine copies the thread's saved files (earlier turns' and this one's) into that workspace as `attachments/<taskId>/NN_<safe name>` through a trusted host-side path (`MxcSessionManager.stage_files`: plain relative destinations only, no symlinked component; a staging failure is logged and the turn goes on). The user message gives that workspace path so the model can process the file with the sandbox tools (`read_file`, `archive_ops`, `python_exec` …): images also become `image_url` content parts plus the message's `attachments` list (`{type, mime, name, data_url, saved_path}`, the shape the Web UI path builds), text files (`text/*` and common structured text types that decode as UTF-8) are also inlined into the message text (at most 100000 characters each, marked when truncated), and other files are given by path, with a hint naming the sandbox tool that reads them: `document_extract` for PDF, DOCX, PPTX, XLSX, ODT, EML and RTF, `archive_ops` for zip. Whether an image, PDF or audio file also goes in the provider's own input form is decided per model by `attachment_routing.route_attachment` (see Attachment routing). Each message attachment records how it reached the model as `delivery`: `native` (the provider's own input form), `inlined` (its text copied into the message, with `inlineTruncated` when cut) or `path` (nothing more; the model reads the saved file with tools). A natively routed PDF that does not fit the request-wide page and size budget its adapter applies (newest first; `attachment_routing.request_pdf_budget` reads each adapter's values) is not sent, so it is reported as `path`. The engine records the report into the run scope (`record_attachment_delivery`); the run publishes it as an `attachment_delivery` CUSTOM event (`{kind, attachments: [{index, name, mediaType, delivery, inlineTruncated?}]}`, in the schema) once the message is built, and the server writes each `delivery` into the turn's stored `metadata.aguiAttachments`. Image generation progress rides the same scope-callback pattern: the image tools report streamed partial and final images through the core `image_event` callback, `build_app` points that callback at a dispatcher into the bound run scope (`record_image_event`; an `image_event` a host already installed is left alone, that host owns image presentation in its process), and the run publishes each one as an `image_progress` CUSTOM event (`{kind, partial, index, image: {name, mediaType, data}}`, in the schema) — the live preview the Web UI shows, with the completed image also arriving as the tool result's attachment. A save failure rejects the run with 500 before its task exists. The stored input message keeps metadata only, `metadata.aguiAttachments` (`{name, mediaType, size, path}`, `path` being the workspace path; a key of its own, so a plain A2A client's message metadata is never read as attachments, and only paths of the shape written here map back to files under the upload root); conversation continuation replays it as an `[Attached: name (mediaType) at path]` note in that turn's user text, and the session history lists it per turn as `attachments` without the path (with `delivery` once the turn has built its message). `GET /agui/sessions/{threadId}/messages/{taskId}/attachments/{n}` (same gate and bearer auth; `n` is the 0-based position in that turn's `attachments`) returns the saved bytes with the stored media type (`application/octet-stream` if a stored value is not a valid ASCII media type), always as a download (`Content-Disposition: attachment` with an RFC 5987 UTF-8 name, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`), so a client can show past attachments. The turn must belong to the thread (404 otherwise); an index that is not a non-negative integer is 400, one past the list 404, and a file already swept 404. A forked turn downloads the source turn's file while it still exists. A task's upload directory is removed once the task is gone from the store: after `DELETE /agui/sessions/{threadId}` and after a retention sweep, an orphan sweep removes, inside the store's own namespace only, task-id-named directories (never following symlinks) whose task no longer exists, skipping directories younger than 10 minutes so a run whose files are saved but whose task is not yet created is never caught. A fork's copied turns keep pointing at the source turn's files, which go when the source session is deleted. Session management (same gate and bearer auth): a session is an A2A context, existing while the store holds a task for it, and resuming needs no route (a run with the same `threadId` continues it). `GET /agui/sessions` lists every context in the store — AG-UI and plain A2A alike — newest activity first, each with `threadId`, `createdAt` / `updatedAt` (over all of its tasks, whatever their status), `turns` (SUCCEEDED tasks only), `active` (a task is running or being cancelled), `activeRunId` (the AG-UI run still running on the thread — the run registry's latest unfinished run for it, read from the registry with no storage of its own — or `null`; a task started over plain A2A has no run id, so `active` can be true while `activeRunId` is `null`), `title` (see below, or `null`) and `preview` (the first task's user text, at most 200 characters); contexts with no completed turn are listed with `turns: 0`. `GET /agui/sessions/{threadId}/messages` returns the completed turns oldest first as `{taskId, createdAt, updatedAt, user, assistant}` (plus `attachments` on a turn that carried any) — the projection `_context_history` replays, but complete instead of the last-10 window, an empty side `null`; tool calls of past turns are not stored and do not appear. An unknown `threadId` (no task at all) is 404; a context without a completed turn returns `turns: []`. Both page with `pageSize` (default 50, clamped to 1–200 like `GET /tasks`) / `pageToken` and return `nextPageToken` (`""` on the last page); each route's token kind is rejected by the other and by `GET /tasks` (400 `INVALID_ARGUMENT`). The session list reads every task's light fields on each call (like `GET /tasks`), and a context that gains activity while a client pages moves ahead of its token and is not repeated. `GET /tasks?contextId=` stays the raw, A2A-shaped view of the same records (every status, task objects). The store side is `list_contexts` / `context_turns_page` on both task stores; SQLite gains `idx_tasks_context_created` on the input message's contextId, which also serves conversation continuation's per-context query. `POST /agui/sessions/{threadId}/fork` (optional body `{"throughTurn": n}`, a 1-based count of completed turns; omitted copies all) creates a new session holding copies of the source's completed turns and returns `201 {threadId, sourceThreadId, turns}`; the source is untouched, and running with the new `threadId` resumes from the copied turns (so SessionStart is not consulted on the fork's first run, the history being non-empty). The source's SUCCEEDED records are read once (`context_succeeded_snapshot`: one SQLite statement or one lock hold), so turns that finish meanwhile — runs on one thread can complete out of creation order — cannot change which prefix `throughTurn` selects; running turns are never copied. Each copy gets the new contextId, a fresh task id and messageId (the store finds a task's context only through the input message's contextId), the source turn's own `created_at` but the fork time as `updated_at` (so a fresh fork of an old conversation counts as recent activity for retention and sorts first in the session list), and no checkpoint, error or `background_jobs` report (those jobs belong to the source task). Because both stores break timestamp ties by task id, the fresh ids are drawn, sorted and assigned in source order, so tied turns replay in the same order from the fork. All copies are written with `create_many` (one SQLite transaction, one lock hold in memory): a failure writes none. Errors: unknown thread 404; a thread without a completed turn, a `throughTurn` that is not a positive integer or exceeds the completed turns (not clamped), or a body that is not a JSON object → 400 `INVALID_ARGUMENT`. `DELETE /agui/sessions/{threadId}` deletes every task of a session atomically (`delete_context`) and returns 204; 404 for an unknown thread, 409 `CONFLICT` while a task of it is running or being cancelled (its runtime, run buffer and sub-agent jobs still refer to it). Design and reasoning: `docs/design/AGUI_SESSION_MANAGEMENT_DESIGN.md`; deletion and retention: `docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`. `POST /agui/sessions/{threadId}/title` (body `{"title": "..."}`) sets a session's mutable display title and returns `{threadId, title}`; the title is trimmed, at most 200 characters, and an empty one clears it (`title: null`). It is stored next to the tasks (`set_context_title`: a dict in memory, a `context_titles` table in SQLite) and goes away with the session (`delete_context`, retention pruning), so a later conversation reusing the id starts untitled; a fork does not copy it. Unknown thread 404; a body that is not a JSON object, a non-string title or one over the cap → 400 `INVALID_ARGUMENT`. The schema file also records these request/response shapes as `$defs` outside the event union (`RunAttachment`, `AttachmentMetadata`, `SessionListItem`). | `a2a/agui.py`, `a2a/agui_attachments.py`, `a2a/server.py`, `a2a/engine.py`, `a2a/task_store.py`, `runtime/identity_context.py`, `llm_flow_helpers.py`, `tools/__init__.py` |
| AG-UI settings endpoints | A2A only | Under the same AG-UI gate and bearer auth, `GET /agui/settings` returns the `UAGENT_*` settings catalog with current values and `POST /agui/settings` (`{name, value}`; `null` unsets) changes one value. The catalog derivation and the validate-and-save path are shared with the Web UI (`web_impl/settings_catalog.py`, the `/api/settings/catalog` endpoints), so the two surfaces cannot drift: secret values are never returned (reads report `is_set` only) and secret writes are write-only; validation failures are 400 with the Web endpoint's messages, carried in this server's AIP-193 error body. The A2A server's single bearer token is the credential; there is no finer admin notion. | `a2a/agui_settings.py`, `a2a/server.py`, `web_impl/settings_catalog.py` |
| AG-UI operations endpoints | A2A only | Under the same AG-UI gate and bearer auth, `GET /agui/tools-enabled` returns `{"enabled": ...}` and `POST /agui/tools-enabled` (`{enabled}`) changes whether tools are sent to the LLM, mirroring the Web UI's `/api/tools-enabled`: the flag is the process-wide `core.tools_enabled` this server's own turns read on every round. A change is rejected with 409 (the Web endpoint's busy message, in the AIP-193 body) while any turn is in flight in this process — an AG-UI run that has not reached its terminal event (a run parked on a human_ask answer included) or an A2A task in an active status (`IN_PROGRESS` / `CANCEL_REQUESTED`). The Web side's room skill-catalog refresh has no counterpart here: AG-UI turns rebuild their initial messages on every run and history replay carries only user/assistant messages, so no stored catalog can go stale and the new value applies from the next run. The sandbox precondition follows the server's sandbox mode (MXC is opt-in for A2A): in the default `off` mode the tools run on the host, so enabling always goes through; in an opted-in mode (`auto` / `mxc`), enabling tools is also rejected with 409 (`FAILED_PRECONDITION`) when no compliant MXC sandbox backend is installed — a server started with tools disabled (`--no-use-tool` / `UAGENT_USE_TOOL=0`) never initializes one, so the error says a restart with tools enabled is required instead of reporting a success whose sandbox tools would all be denied; disabling always goes through. `GET /agui/logs` mirrors `/api/logs`: the paginated session listing (`page` / `per_page` / `q`) with the same envelope and item shape, from the same sources — the SQLite session store (opened ad hoc like the task-artifact endpoints; A2A turns attach to it per turn) or the JSONL log files. The single bearer token is the credential, so the listing is the local-equivalent unfiltered one; unlike the Web file branch it includes the current log file, because this server does not rotate `core.LOG_FILE` between tasks and in JSONL mode that file holds every turn the process has run. Log-content previews and live log streaming are not part of this surface. | `a2a/agui_ops.py`, `a2a/server.py` |
| AG-UI memory endpoints | A2A only | Under the same AG-UI gate and bearer token, `GET /agui/memories` lists the long-term memory entries, `POST /agui/memories` (`{note}`) appends one, `PUT /agui/memories/{memory_id}` replaces one entry's text, and `DELETE /agui/memories/{memory_id}` forgets one. The store and the semantics are the Web UI's local-mode `/api/memories`: both go through `tools.long_memory`, the local (unscoped) layer over the SQLite store (or the JSONL file), which opens the store fresh on every call, so these endpoints read and write exactly the records the CLI, the agent tools and the local Web UI see, and deletes run the same forget propagation the tools use. Entries are addressed by `memory_id` rather than the Web list index (every record carries a stable id, and an index shifts whenever any entry changes); list items keep the Web shape (`idx` / `ts` / `datetime` / `note`) and additionally carry `memory_id`. A replace reports the store layer's screening distinctly (an over-long or credential-looking note is a 400) where the Web index path collapses the same failure into its 404; appends keep the Web behavior exactly. The principal/project-scoped `/api/me/memories` surface (revisions, grants) is exposed separately under a configured principal (see the personal-memory endpoints row below): the single bearer token is the credential. Mutation responses mirror `/api/memories` (`{"ok": true}`); errors use the AIP-193 body with the Web endpoint's messages where it has them (an unreadable store is 503 `memory_unavailable`). | `a2a/agui_memories.py`, `a2a/server.py`, `tools/long_memory.py` |
| AG-UI personal-memory endpoints | A2A only | Under the same AG-UI gate and bearer auth, the Memory V3 personal surface mirrors `/api/me/memories` and its neighbours: `GET`/`POST /agui/me/memories`, `PUT`/`DELETE /agui/me/memories/{memory_id}` (revision-checked; a stale `expected_revision` is 409), `GET`/`POST /agui/me/memories/{memory_id}/grants` and `DELETE /agui/me/memories/{memory_id}/grants/{grant_id}`, `GET /agui/me/shared-memories` (plus `/{memory_id}`), and `GET /agui/me/projects`. Identity comes from server configuration only: the routes are registered only when `UAGENT_A2A_MEMORY_PRINCIPAL` names the principal this server acts as (unset: the routes do not exist), and the project is the server binding (`UAGENT_MEMORY_PROJECT`, else the server workspace project); principal or project values carried by a request are ignored. Records go through `ScopedMemoryStore` behind the policy's membership check (viewer for reads, editor for writes), built exactly as the Web routes build it; memberships are never created or widened here, so the operator must grant the configured principal membership of the bound project (or name it in `UAGENT_ADMIN_PRINCIPALS`), or the endpoints answer with the store's 403. **Caveat: with a principal configured, the bearer token effectively acts as that principal** -- a bearer token holder can read, write, delete and share that person's V3 memories, and grants are recorded under their name, so the bearer token must be guarded like that person's credential. V3 requires the SQLite memory backend (the Web store's failure surfaces unchanged). Errors mirror the Web split in the AIP-193 body (403 access refusals, 409 revision conflicts, 400 invalid input). Project-shared and room memories are exposed separately (see the shared-memory endpoints row below). Agent runs started through this server also run under the configured principal (`a2a/run_identity.py`): the run's turn carries the principal, the bound project, and a private-session binding to the principal's own private room, so run recall and marked-note saves use this same V3 personal shelf and the legacy local memories are not visible to those runs; with no principal configured, runs keep the local identity and the legacy shelf exactly as before. Run preparation is fail-closed like the Web private-session route: without the SQLite backend, a project binding, or the principal's project membership, the run fails before it starts, with the check's own message. | `a2a/agui_me_memories.py`, `a2a/run_identity.py`, `a2a/engine.py`, `a2a/server.py`, `runtime/memory_access.py`, `runtime/project_access.py` |
| AG-UI shared-memory endpoints | A2A only | Under the same AG-UI gate and bearer auth, the remaining two Memory V3 shelves mirror `/api/projects/{project_id}/memories` and `/api/rooms/{room_id}/memories`: `GET`/`POST /agui/projects/{project_id}/memories`, `PUT`/`DELETE /agui/projects/{project_id}/memories/{memory_id}` (revision-checked; a stale `expected_revision` is 409), and `GET`/`POST /agui/rooms/{room_id}/memories`, `PUT`/`DELETE /agui/rooms/{room_id}/memories/{memory_id}` (likewise revision-checked). Identity comes from server configuration only, exactly as for the personal-memory endpoints: the routes are registered only when `UAGENT_A2A_MEMORY_PRINCIPAL` names the principal this server acts as, and the project is the server binding (`UAGENT_MEMORY_PROJECT`, else the server workspace project) -- a project id in the path that is not the binding is refused, and the room routes take their project from the binding alone; project and room ids in the path are resource identifiers, not identity. Records go through the Web routes' own services (`ProjectMemoryService`, `RoomMemoryService`) behind the policy layer's checks: project membership (viewer for reads, editor for writes, admin deletes any record, an editor only its own), the room-to-project binding, room membership (any membership reads, editor or admin writes, admin deletes any record, an editor only its own), and the private-room owner check. Memberships and room bindings are never created or widened here, so the operator must grant the configured principal the project and room access (or name it in `UAGENT_ADMIN_PRINCIPALS`), or the endpoints answer with the policy layer's 403. **Caveat: with a principal configured, the bearer token effectively acts as that principal** -- a bearer token holder can read and write the project and room memories that principal may reach, under that principal's name, so the bearer token must be guarded like that person's credential. V3 requires the SQLite memory backend (the Web store's failure surfaces unchanged). Errors mirror the Web split in the AIP-193 body (403 access refusals, 409 revision conflicts, 400 invalid input). Agent runs under the configured principal use these same shelves (see the personal-memory endpoints row); this surface is the management window onto them. | `a2a/agui_shared_memories.py`, `a2a/server.py`, `runtime/project_access.py`, `runtime/room_access.py` |
| AG-UI profile endpoints | A2A only | Under the same AG-UI gate and bearer auth, `GET /agui/profile` returns the current user profile, `POST /agui/profile/rebuild` rebuilds it from past logs, and `DELETE /agui/profile` removes the profile file. The semantics are the Web UI's `/api/profile` family (read, `/api/profile/fromlog`, `/api/profile/clear`) with the `/api/me/profile` identity keying, and everything goes through `profile_manager`: profiles are JSONL snapshots keyed by identity (the default `scheck_profile.jsonl` for the local identity, a digest-named file under `profiles/` for a named principal), so these endpoints read and write exactly the profile the Web UI, the CLI and the profiling worker use. Identity comes from server configuration only: with `UAGENT_A2A_MEMORY_PRINCIPAL` set, the endpoints operate on that principal's profile -- the same identity A2A agent runs use -- and with it unset, on the local profile; the routes are always registered, since a profile exists for the local identity too. The rebuild runs `profile_from_logs` inside the run identity binding (`a2a/run_identity.py`), because that function takes its identity from the bound turn context, so it reads the same sessions and writes the same file as the identity's own runs; the binding's preparation refusals (no SQLite backend, no project binding, no project membership) are 409 `FAILED_PRECONDITION`, and when there is nothing to build from, the Web route's failure message is carried in the AIP-193 body as a 500. **Caveat: with a principal configured, the bearer auth effectively acts as that principal** for their profile as well, as with the personal-memory endpoints. | `a2a/agui_profile.py`, `a2a/server.py`, `profile_manager.py`, `a2a/run_identity.py` |
| AG-UI direct tool calls | A2A only | Under the same AG-UI gate and bearer auth, `GET /agui/tools` lists the tools a client may call (`{name, description, inputSchema}`; in a sandbox mode only the sandboxed ones), and `POST /agui/run` with `{"toolCall": {"name", "args"}}` instead of `messages` runs one of them without asking a model. It is an ordinary AG-UI run: it goes through the common dispatcher under the Remote execution profile, so the policies, confirmations (`human_ask` with `kind: "approval"`, denied when nobody answers), PreToolUse hooks, `permissionMode`, the sandbox, replay and cancellation work as for a call the agent makes. The stream carries the tool call events, and `RUN_FINISHED` has the whole result in `toolResult: {status, content}`; a tool that fails or is refused still ends the run with outcome `success`. Only `runId`, `hooks` (PreToolUse) and `permissionMode` may be combined with `toolCall`; anything else is a 400. Tools that act on a conversation or on the model's tool list (`human_ask`, `session_resume`, `skills_load`, `tool_catalog`, `tool_load`, `unload_tool`, `finish_skill` and the sub-agent job tools) are refused, and 409 is returned while tools are disabled. The call belongs to no session, and the task stores neither its arguments nor its result. **Caveat: whoever holds the bearer token can call these tools, as they could already have the agent call them.** | `a2a/direct_tool.py`, `a2a/server.py`, `a2a/agui.py`, `runtime/identity_context.py` |
| AG-UI embeddings endpoint | A2A only | Under the same AG-UI gate and bearer auth, `POST /agui/embeddings` (`{"input": "text"}` or `{"input": ["text", ...]}`) returns `{ok, provider, model, embeddings, usage?}` with one vector per text in input order. The provider and model come from server configuration only (`UAGENT_EMBEDDING_PROVIDER` / `UAGENT_<PROVIDER>_EMBEDDING_*`, the ones semantic search uses), so an unknown field such as `model` is a 400. Texts are sent whole: there is no chunking, nothing is stored, and a failure returns no partial result. One call takes 256 texts, 32,000 characters each and 1,000,000 in total; `GET /agui/capabilities` reports these limits and whether a provider is configured under `embeddings`. Larger calls are split over several provider requests. Errors: 409 `FAILED_PRECONDITION` (not configured), 400 (invalid input, or refused by the provider), 429 (provider rate limit), 502 (other provider failures). | `embeddings.py`, `a2a/agui_embeddings.py`, `a2a/server.py`, `tools/semantic_search_files_tool.py` |
| AG-UI chunks endpoint | A2A only | Under the same AG-UI gate and bearer auth, `POST /agui/chunks` (`{text, size?, maxSize?, overlapSentences?, onOversize?}`) splits a long English or Japanese text for embedding and returns `{ok, chunks: [{text, cut}]}`. No model is called and nothing is stored. Sentences are never cut: they are packed up to `size` characters (default 500 when the text is mainly Japanese, else 1,500), a longer sentence becomes a chunk of its own, and an unclear end (an abbreviation, a quotation that goes on) keeps the text together. Blank lines, Markdown headings and list items also end a passage; a single line break is a wrapped line unless the passage is over `size`. A heading stays with what follows it. Each chunk repeats up to `overlapSentences` (default 1) sentences of the one before when they fit. A passage with no sentence end over `maxSize` (default 4 x `size`) is a 400 that names its line; with `onOversize: "split"` it is cut instead and its chunks have `cut: true`. The text may have 1,000,000 characters (`chunking` in `GET /agui/capabilities`). The semantic-search tools use the same splitter. | `text_chunks.py`, `a2a/agui_chunks.py`, `a2a/server.py` |
| Send diagnostics | CLI tools | `a2a_send` and `a2a_poll` record their outcome on the registry entry as `last_send` (time, ok, kind, detail): client failures are bucketed by `classify_a2a_error` (`unreachable` / `auth` / `timeout` / `server_error` / `not_found` / `http_<code>`), a task that failed on the server records `task_failed` with the server's error message, and `a2a_servers` `list` shows the record, so a failed send stays diagnosable after the fact. | `a2a/client.py`, `tools/a2a_send_tool.py`, `tools/a2a_poll_tool.py`, `tools/a2a_servers_tool.py` |

______________________________________________________________________

## 1. Repository structure / key modules

Key modules:

- Core state + UI integration: `src/uagent/core.py`
- Exchange-rate lookup: `src/uagent/tools/exchange_rate_tool.py` queries Frankfurter and ExchangeRate-API Open Access concurrently, returns each available daily reference rate, and marks provider data as external content.
- File existence tool: `src/uagent/tools/file_exists_tool.py` requires an ordered `paths` array (use a one-item array for one path) and always returns per-path metadata as JSON.
- CLI UI loop: `src/uagent/cli.py`
  - Standard input loop, `:cd` / `:ls` / `:cp` / `:mv` / `:head` / `:tail` / `:auto`, and startup-time workdir initialization (mode A initializes the workdir inside `main()`).
  - Side-effect confirmations use localized `human_ask` choices: `1` = yes, `2` = no, and `3` = allow this tool for the session when that option is available.
  - `:head <path> [n]` prints the first n lines (default 20), and `:tail <path> [n]` prints the last n lines (default 20).
  - `:cp` / `:mv` are treated as safe file operations inside the workdir.
- Full-screen CLI renderer: `src/uagent/cli_impl/console_view.py`
  - The upper rule keeps the current working-directory name on the left and shows the local date/time on the right, formatted according to the active UI locale. While a human_ask reply is open, the ask's prompt (`[REPLY]`, `[PASSWORD]`, ...) replaces the working-directory name on the left; the clock stays on the right.
  - Full-screen CLI tool traces use a local `[HH:MM:SS]` prefix instead of `[TOOL]`, while preserving the localized action, content, and result.
  - With `UAGENT_TOOL_ARGS=full`, `python_exec` source is shown in a separate syntax-coloured code segment; `NO_COLOR` disables highlighting.
  - The bottom status line shows the token ledger's line by default, for
    example `ctx 48,210/200k (24%) | Session: in 120,430 / cached 98,000 / out 3,400`;
    `UAGENT_SHOW_USAGE=0` hides it. `:tokens` prints the same line.
    - `ctx` is how much of the context window the conversation fills now;
      `Session` is what the session used so far, including the requests of
      sub-agents. `~` marks a value that is
      partly estimated.
    - `src/uagent/runtime/token_ledger.py` holds both numbers. It takes the
      prompt size each response reports and estimates only the messages added
      since. The count published after a model call is the reported one, without
      the round's tool results, so a tool loop does not keep it estimated.
    - Other interfaces bind a `runtime/usage_report.UsageReport` around the
      turn. Its listener receives a `TokenUsage` (`lines()` for display,
      `to_dict()` for programs). A host with several conversations gives each
      its own ledger: a Web room (`WebRoom.usage_report()`, which travels to
      worker processes with the room) and an AG-UI run (`AguiRun.on_token_usage`:
      a `token_usage` CUSTOM event per model call, and `context` in
      RUN_FINISHED). The GUI and the editor WebSocket server use it too.
    - `src/uagent/runtime/provider_usage.py` is the only place that reads
      provider usage objects. Add new providers there.
- LLM orchestration entrypoint: `src/uagent/uagent_llm.py`
  - Round/message/tool-call helpers are split into:
    - `src/uagent/llm_helpers.py`
    - `src/uagent/llm_message_helpers.py`
    - `src/uagent/llm_round_helpers.py`
    - `src/uagent/llm_flow_helpers.py`
  - Parts of the round loop live in their own modules (re-exported by `uagent_llm`):
    - `src/uagent/llm_loop_guards.py`: tool-loop guards (per-conversation state)
    - `src/uagent/llm_turn_context.py`: per-turn context preparation and the round context plan
    - `src/uagent/llm_responses_runtime.py`: Responses continuation state and remote recovery
    - `src/uagent/llm_registry_round.py`: the provider-registry round path
    - `src/uagent/llm_computer_use_nav.py`: Computer Use direct navigation
  - Retry / backoff helpers live in `src/uagent/llm_errors.py`
- Opt-in SQLite session store: `src/uagent/runtime/session_store.py` (`SessionStore`:
  connection, schema, sessions, messages, policy decisions). Other areas are mixins:
  `session_store_tools.py` (tool calls/results/context), `session_store_agent_state.py`,
  `session_store_receipts.py` (Sub-Agent receipts), `session_store_compaction.py`,
  `session_store_index.py` (term index, search, summaries). Shared definitions are in
  `session_store_common.py`; attach/detach in `session_store_attach.py`. Import
  everything from `session_store`, which re-exports the public names.
  `session_store_storage.py` keeps the file small. A row of `messages` with
  `compact > 0` has its text once: the payload omits `content`, inline media is in
  `message_media` as bytes, the search index `message_index` reads the text from
  `messages`, and `tool_calls.result_message_id` names the message with the result.
  Read content and payload through `_expand_row()`, not from the columns. Rows with
  `compact = 0` (0.8.49 and earlier) are converted when the CLI starts at a
  terminal (`compact_now()`), with the progress shown: small transactions, each row
  compared after reading it back. Ctrl+C stops it and the next start goes on. A
  trigger keeps the index and the tool results right when messages are deleted.
  Long `tool_results.persistent_json` is compressed; read it with `unpack_text()`.
  The table `context_decisions` of earlier versions is emptied and dropped, and
  `response_states` keeps the newest row of a session. When a quarter of the file
  (at least 100 MB) is unused, the same start shrinks it. This needs the file for
  itself, and a process that starts meanwhile waits (`<store>.shrinking`).
  `:sessions compact` does all of it on request and `:sessions size` shows the contents.
  0.8.49 and earlier can open a converted store, but show compact tool calls and
  results without their text.
  A message made of parts (text and images) is stored as its string form.
  `list_messages()` and `list_indexed_messages()` return a user message's original
  parts; show content with `content_text()` from `runtime/message_text.py`. On
  resume, images become a text note when the current model does not take them.
  `last_used_at` moves on when a session is resumed and when a message other than
  a system one is stored; the "most recent first" order of `:cont`, `:logs`,
  `:sessions prune` and others is by this column. System messages do not count, so
  that a session that was only started does not come first.
- Decision-provider core: `src/uagent/decision/`
  - `settings.py` resolves `--decision-provider` > `UAGENT_DECISION_PROVIDER` >
    the main-provider default > `none` consistently across CLI/GUI/Web/A2A.
    OpenAI defaults to its Decisions API (`gpt-6-luna`); Gemini defaults to
    Google's Decisions API (`gemini-decision-1`); Alibaba Cloud/Qwen defaults to
    the Alibaba System One adapter, which requires its workspace ID and API key.
    `UAGENT_DECISION_PROVIDER` can explicitly override these defaults. `auto` routes catalogued
    models using `UAGENT_DECISION_MODEL` and optional
    `UAGENT_DECISION_MODEL_PROVIDER`. Azure uses the Microsoft Foundry
    `Microsoft-Decision-1.1` model through `auto`; setup asks for the Foundry
    endpoint and deployment name because Azure OpenAI and Foundry endpoints
    differ. When the main provider is `vllm`, a configured VLLM base URL and
    decision model name (`UAGENT_DECISION_OPENAI_DEPNAME` or
    `UAGENT_DECISION_VLLM_DEPNAME`) select the matching Decisions adapter without
    requiring `UAGENT_DECISION_PROVIDER`.
    An explicit `none` always disables it.
  - `models.py` and `base.py` define provider-neutral typed decision requests/results and the common protocol.
  - `registry.py` lazily imports only an explicitly selected adapter; `none` returns no active provider and performs no adapter import/initialization.
  - `openai.py` supports the native OpenAI Decisions API and OpenAI Decisions-compatible custom endpoints. For vLLM, it inherits `UAGENT_VLLM_BASE_URL` when `UAGENT_PROVIDER=vllm` and no `UAGENT_DECISION_OPENAI_BASE_URL` override is set; configure `UAGENT_DECISION_OPENAI_DEPNAME` for the decision model. Custom endpoints can omit authentication, and stored/global OpenAI keys are not forwarded unless `UAGENT_DECISION_OPENAI_API_KEY` is explicitly set.
  - `vllm.py` exposes a dedicated `vllm` provider name for vLLM servers implementing the OpenAI Decisions API. It uses `UAGENT_DECISION_VLLM_DEPNAME`, `UAGENT_DECISION_VLLM_BASE_URL` (or `UAGENT_VLLM_BASE_URL`), and only sends `UAGENT_DECISION_VLLM_API_KEY` when explicitly configured.
  - `cloudflare.py` implements the opt-in Cloudflare Workers AI Clef adapter using
    `httpx`. It calls the account-scoped `/ai/run/{model}` endpoint, maps UAG
    `boolean/choice/score` to the `noul/choice/score` question schema, and reads
    `UAGENT_DECISION_CLOUDFLARE_MODEL`, `UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID`,
    `UAGENT_DECISION_CLOUDFLARE_API_TOKEN`, and
    `UAGENT_DECISION_CLOUDFLARE_BASE_URL` only on the Cloudflare path. The default
    model is `@cf/cloudflare/clef`; `clef-flash` and `clef-omni` IDs can be selected
    in configuration. Media inputs are not yet represented in the shared
    `DecisionRequest` model.
  - `typesafe.py` implements the TypeSafe/Jev System One adapter using `httpx`;
    `alibaba.py` reuses its typed request/response mapping for Alibaba Model
    Studio's System One-compatible `decision-model` and
    `decision-model-preview` APIs. Alibaba configuration uses
    `UAGENT_DECISION_ALIBABA_DEPNAME`, `UAGENT_DECISION_ALIBABA_API_KEY` (also
    accepts `UAGENT_ALIBABA_API_KEY` / `DASHSCOPE_API_KEY`), and either a full
    `UAGENT_DECISION_ALIBABA_ENDPOINT` or
    `UAGENT_DECISION_ALIBABA_WORKSPACE_ID` plus optional
    `UAGENT_DECISION_ALIBABA_REGION` (default `ap-southeast-1`).
  - `catalog.py` implements the opt-in metadata router. It uses llmcapa
    endpoint/protocol and compatibility metadata for OpenAI Decisions, OpenRouter
    Decisions, TypeSafe/System One, Perplexity System One-compatible, and Microsoft
    Foundry System One endpoints. Microsoft uses `UAGENT_AZURE_BASE_URL` /
    `AZURE_ENDPOINT` and the Azure API key unless a full endpoint or
    `UAGENT_DECISION_API_KEY` is supplied. Unknown protocols fail closed;
    OpenAI-compatible Chat Completions decision responses are not yet translated.
  - `openrouter.py` implements OpenRouter's Decisions API path using `httpx`. It defaults to `~typesafe/jev-latest`, calls `/api/alpha/decisions`, and can reuse the normal OpenRouter API key.
  - `google.py` implements Google's native Gemini Decisions API (`POST /v1beta/decisions`). It defaults to `gemini-decision-1`, maps UAG boolean/choice/score questions to Google's `noul`/`choice`/`score` schema, and validates documented decision capabilities through llmcapa while allowing unknown custom models. See [Google's Decisions API guide](https://aistudio.google.com/docs/decisions-api).
  - `laya.py` implements the opt-in local Laya adapter. The optional `laya` package and `Router` are loaded only on the first `decide()`; `UAGENT_DECISION_LAYA_DEPNAME` defaults to `laya-multilingual`, `UAGENT_DECISION_LAYA_DEVICE` defaults to `auto`, and the optional runtime is installable with `pip install "uag[decision-laya]"`.
- Provider wiring (Azure/OpenAI/Bedrock/OpenRouter/Ollama/Gemini/Vertex AI/Grok/Claude/NVIDIA/DeepSeek/Z.AI/Alibaba/Moonshot/MiMo/LM Studio/MiniMax/Sakana/Sakura/Novita/Together/Vercel/etc.): `src/uagent/providers/util_providers.py`
  - To add a new provider, modify: `provider_caps.py` (add to `ALL_PROVIDERS`), `setup_cli.py` (PROVIDERS list / PROVIDER_FIELDS), `util_providers.py` (get_model_name/make_client), `providers/provider_caps.py` (`_TEMPERATURE_ENV_NAMES`), `providers/runtime_registry.py` (the runtime), `runtime/runtime_banner.py` (banner display). The `detect_provider()` and `env_validate.py` validation are now centralised via `provider_caps.ALL_PROVIDERS`.
- Common helpers (commands, callbacks injection, messages building, etc.): `src/uagent/util_tools.py`
  - **`:auto <goal> [--max-rounds N]`** — Automated multi-round execution.
    - Runs the goal through iterative LLM rounds. Each round consists of a
      continuation query (Step A) followed by a reviewer judgment (Step B).
    - `uag_setup` can configure `none`, `auto`, `cloudflare`, `vllm`, `typesafe`,
      `alibaba`, `openrouter`, `openai`, `google`, or `laya` and writes
      provider-specific Decision Provider settings to the generated environment.
    - When Laya is selected, `uag_setup` attempts to install the optional `laya`
      runtime through the shared `UAGENT_AUTO_INSTALL=allow|prompt|off` policy.
      Model loading remains lazy until first inference; first use retries runtime
      installation if setup could not complete it.
    - With `UAGENT_DECISION_PROVIDER=none`, judgment uses the same
      provider/code path as the main query via
      `run_llm_rounds(judgment_mode=True)`, including Responses API support.
    - With `auto`, `cloudflare`, `typesafe`, `alibaba`, `openrouter`, `openai`,
      `google`, `laya`, or `vllm`, auto-pilot first requests a typed
      `COMPLETE / CONTINUE` Decision Provider judgment.
      Provider failures or invalid output fall back to the existing LLM
      reviewer; confidence is logged only and is not used as a threshold.
    - **Exit mechanisms:**
      - Press F12 to interrupt the current LLM response and stop Auto-pilot; there is no legacy key compatibility or `:auto resume`.
      - Reviewer returns `COMPLETE` → auto-pilot stops.
      - `--max-rounds N` reached (default 10).
      - `:auto off` to stop.
    - Key modules: `_handle_cmd_auto()`, `_run_auto_pilot_loop()`,
      `_ask_reviewer_judgment()` (all in `util_tools.py`).
    - LLM round logic: `_run_one_round()` + `run_llm_rounds(judgment_mode=...)`
      in `uagent_llm.py`.
    - State flags: `core.auto_pilot_active`, `core.auto_pilot_exit_requested`,
      `core.auto_pilot_round`, `core.auto_pilot_max_rounds`, `core.auto_pilot_goal`.
    - Shared control loop: `src/uagent/runtime/agent_loop.py` owns provider-agnostic judge/continue/complete and round-limit flow; Auto-pilot supplies its own judgment, follow-up execution, UI, and observability callbacks.
    - Shared completion judge: `src/uagent/decision/goal_completion.py` owns typed goal-completion requests/results for Decision Providers. Auto-pilot supplies its bounded state, telemetry, and LLM fallback policy; Sub-Agents can reuse the same evaluator.
    - Sub-Agent autonomy: `src/uagent/runtime/sub_agent_autonomy.py` mirrors Auto-pilot completion precedence (regex -> optional sentinel -> Decision Provider -> LLM fallback) and `run_sub_agent` separates `max_tool_turns` from `max_agent_rounds`.
    - Sub-Agent chain review gates: `run_sub_agent_chain` can attach a reviewer to any worker step; `retry` feeds concrete reviewer feedback back into the worker until approval or the review retry budget is exhausted.
    - Sub-Agent parallel groups: consecutive chain steps sharing a non-empty `parallel_group` run concurrently with ContextVar propagation, deterministic input-order results, barrier-delayed store publication, sibling-dependency validation, and bounded workers. Active Sub-Agent runs use a shared busy reference count, and each parallel group holds an orchestration lease through its barrier so the host stays interruptible even between bounded worker batches. Web room and locale are propagated with ContextVars. Web `human_ask` confirmations are serialized per room, while CLI/GUI `human_ask` calls are serialized process-wide because each host exposes a single confirmation input slot.
- Workspace isolation prototype: `runtime/workspace_manager.py` owns safe Git-worktree lifecycle; `runtime/multi_agent.py` supports explicit `AgentTask.workspace_mode="worktree"` with a task-scoped ContextVar root. Core file editors, `read_file` and `excel_ops` paths, and command wrappers resolve relative paths against that root. Managed worktrees suppress UAG-generated `.org` overwrite backups for in-worktree destinations; explicit external destinations and shared mode keep the existing backup behavior. The `parallel_edits` tool uses it to make several changes at the same time (`runtime/worktree_task.py`; see [`docs/MULTI_AGENT_RUNTIME.md`](../../../docs/MULTI_AGENT_RUNTIME.md)). There are no workspace commands yet. See [`docs/design/UAG_WORKSPACE_MANAGER_DESIGN.md`](../../../docs/design/UAG_WORKSPACE_MANAGER_DESIGN.md) for scope and limitations.
- Startup initialization: `src/uagent/runtime/runtime_init.py` (compatibility re-export)
  - `src/uagent/runtime/runtime_workdir.py`: `decide_workdir()` / `apply_workdir()`
  - `src/uagent/runtime/runtime_banner.py`: `build_startup_banner()`
  - `src/uagent/runtime/runtime_env.py`: `validate_or_exit_startup_env(context=...)`
  - `src/uagent/runtime/runtime_memory.py`: `append_long_memory_system_messages()`
- Policy description: `src/uagent/runtime/policy_view.py` `build_policy_view()` describes the configured enterprise policy for administration tools. It never creates, changes, or activates a policy file, reports a missing or broken file as `state`, hides secrets in URL rules, and lists settings that have no effect.

Implementation notes:

- `runtime/runtime_init.py` provides `load_dotenv_custom()` and `reload_dotenv_custom()` for loading `.env` and `.env.sec`.
- The load order is `.env` first, then `.env.sec` decrypted with `.uagent.key` if present.
- Startup still loads these files early, but CLI startup can re-run the loader after workdir selection so a newly created `.env.sec` can take effect without restarting.
- Treat this as startup-sensitive behavior: avoid relying on late mutations of cwd or secret files after import unless the reload path is used intentionally.
- Startup `.env.sec` sync never prompts: on mismatch the file is updated with the current `UAGENT_*` values, and a missing `.env.sec` is created from them.
- A `.env.sec` that could not be decrypted is never rewritten, neither by the sync nor by saving a setting (`runtime_env.EnvsecUnreadableError`): the settings that only it has would be lost. Setup keeps it as `.env.sec.old1` (and so on) before replacing it. Rewriting keeps the entries other than `UAGENT_*` and the comments.

Documentation:

- Tool development: `src/uagent/docs/DEVELOP_TOOL.md`
- Host-side i18n: `src/uagent/docs/DEVELOP_I18N.md` (compile: `python scripts/compile_locales.py`, QC: `python scripts/po_qc_summary.py`)
- Auto-pilot (`:auto` command): `src/uagent/docs/AUTO_REVIEW.md` (design & implementation record)
- Web Memory resource lifetime: `src/uagent/docs/WEB_MEMORY_RESOURCE_LIFETIME.md`
- User-facing Memory/Web identity: `docs/MEMORY.md`, `docs/WEB_IDENTITY_MEMORY.md`
- User-facing `:auto` guide (en): `README_AUTO.md` (usage instructions)
- User-facing `:auto` guide (ja): `docs/README_AUTO.ja.md` (usage instructions)

______________________________________________________________________

## 2. High-level execution flow

1. Start one of the entry points (`uag` / `uagg` / `uagw`).
1. Startup initialization (`runtime/runtime_init.py`):
   - Decide workdir (`--workdir/-C`, `UAGENT_WORKDIR`, or current directory)
   - Create directory if needed and `chdir`
   - Build and print startup banner
   - Load `.env` and `.env.sec` from the current working directory if `python-dotenv` is available
1. Tool plugins are loaded from `src/uagent/tools/` (and optionally from an external directory).
1. Provider client is created based on environment variables (`util_providers.make_client`).
   - OpenAI-compatible local endpoints (including vLLM) use the Chat Completions
     adapter unless that provider explicitly advertises another transport. vLLM
     requires the configured served model ID. When vLLM Responses is explicitly
     enabled, each round sends full history; `previous_response_id` continuation
     is disabled because it can repeat tool calls on compatible endpoints.
   - muse-inference rejects request fields it cannot honor, so
     `providers/llm_muse_inference.py` maps reasoning levels and cleans images and
     tool-call arguments in the history before each request.
1. UI loop (CLI/GUI/Web) receives user input and enqueues events.
1. LLM rounds run via `uagent_llm.run_llm_rounds()`:
   - If the assistant returns tool calls, tools are executed and results are appended.
   - Retry/backoff behavior for rate limits is implemented in `llm_errors.py`.
   - Foundry Local progress labels are mapped in its provider module and delivered
     through the optional `RoundOrchestrator` event observer. These labels report
     observable inference/output/tool-call phases. Inline `<think>` boundaries,
     when emitted by a model, change the status only; the observer does not expose its text.

### Gemini / Vertex API mode

`UAGENT_GEMINI_API_MODE` explicitly overrides transport for the `gemini` and
`vertexai` main-chat providers. When unset, `gemini_api_mode(model, provider)`
selects Interactions only if llmcapa positively reports `interactions_api` for
that exact model/provider pair; unknown or unsupported models retain the
`generate_content` path. An explicit Interactions request still rejects a
catalogued model marked unsupported. Vertex AI Express mode (an API key with
no `UAGENT_VERTEXAI_PROJECT` / `GOOGLE_CLOUD_PROJECT`) always uses
`generate_content`, even when the variable asks for Interactions: the
Interactions API needs a project-scoped path, and the SDK otherwise falls back
to `/v1beta1/interactions`, which returns 404 (`vertexai_express_mode()` in
`providers/util_providers.py`). The Interactions mode dispatches to
`providers/llm_gemini_interactions.py`. That adapter
serializes provider-native Interactions steps into `_gemini_content` so stateless
follow-up requests (`store=false`) can replay thought signatures and tool-call
history. The adapter reads the `steps` response schema of Interactions API
revision `2026-05-20` (the default since May 26, 2026) and pins it on every
`interactions.create` call with the documented `Api-Revision: 2026-05-20`
header (`_INTERACTIONS_API_REVISION`; Gemini API and Vertex AI), so a later
default revision does not change the response shape. google-genai sends this
header only for Live interactions. Move to a newer revision deliberately, together
with the response parsing. `llm_message_helpers._init_gemini_cache()` must not create or clear
GenerateContent caches in Interactions mode. The SDK call is currently buffered
even when UAG streaming is enabled, then rendered through the existing stream
callbacks after completion.

______________________________________________________________________

## 3. Tools system (how it works)

### 3.1 Tool discovery and registration

Tools are plugin modules under `src/uagent/tools/`.

- A module is registered as a tool when it provides:
  - `TOOL_SPEC: dict` (OpenAI function schema compatible)
  - `run_tool(args: dict) -> str` (runner)

Tool loading happens in `src/uagent/tools/__init__.py` and is triggered at import time.
The package also keeps the registry, `get_tool_specs()` and `run_tool()`; helpers
live in private submodules that the package re-exports:

- `tools/_manifest.py`: cached tool-spec manifest for lazy plugin loading

- `tools/_catalog.py`: `get_tool_catalog()` and CJK query tokenizers (imported on first search)

- `tools/_trace.py`: tool trace lines and localized action sentences

- `tools/_dynamic_commands.py`: `CMD_SPEC(S)` command registry (`_DYNAMIC_COMMANDS`)

- Internal tools: discovered by `pkgutil.iter_modules([tools_dir])`

- External tools (optional): loaded from `UAGENT_EXTERNAL_TOOLS_DIR` (each `*.py` file)

### 3.2 Callbacks injection (host → tools)

Tools can require host features (Busy status updates, human_ask synchronization, env access).

`util_tools.init_tools_callbacks(core)` injects callbacks into the tools runtime (`tools.init_callbacks`).

This is how tools share state with the CLI stdin loop (especially `human_ask`).

### 3.3 Tool specs passed to the LLM

`tools.get_tool_specs()` returns specs for LLM calls.

Important details:

- Extended fields such as `function.system_prompt` are removed before sending to the LLM.
- For compatibility, the function name may be mirrored to top-level `name`.

### 3.5 Tool trace output

By default (`UAGENT_SHOW_TOOL_RESULTS=2`), a localized action line is printed
to stdout before tool execution. Tools with a `TOOL_DESCRIBER` supply the line;
other tools use a short generic summary of the action and main target. Free-form
payloads are represented by size, and secrets are masked. On the CLI the mode-2
display is a tree: a content tier under the action line shows the arguments
with their contents, and the bounded result summary follows as the third
tier — nested under its call when that call's trace was the last one printed,
otherwise as a standalone line naming the tool (the parallel-batch shape).
In the content tier (CLI and Web), a patch is shown as a coloured diff of up to
200 lines and any other long argument with its first 20 lines, followed by the
number of lines left out. Secrets are masked. Environment variables, headers,
keys, encoded data, login codes and the text given to the `secrets` tool are
shown by size only. The action sentence itself, which also goes to remote
progress feeds, never carries contents.
Mode `0` restores the classic `[TOOL] 2025-... name=<tool> args=<masked-json>`
trace; mode `1` adds a bounded result summary after execution.

In the GUI/Web hosts, the bounded result line replaces the tool message in
the host's message feed. A result whose payload carries `attachments` (a
generated image, for example) is the exception: the tool message itself is
logged as well, because the host renders those attachments inline and the
bounded line cannot carry them.

What the Web client receives for an attachment is the bytes, never a
server-local path: `_enrich_message_attachments` (`web_impl/helpers.py`)
turns every attachment entry it sends out — images, audio and other files
alike — into a `data_url` (inline base64 carried by the entry, or the
file's bytes read under the same 10 MB cap as image data URLs) and drops
the entry's `path` / `saved_path` / `file_path` keys, filling a missing
`name` from the file name first. A relative path resolves against the
room's base directory (the base `/local-file` uses), never the server
process's working directory, so a room living elsewhere still reads its
own files. An entry whose bytes cannot be obtained keeps no path either;
the client renders its name only.

With the console view active, a parallel batch's result lines are instead
inserted into the output document at the end of their own call's block, so
every result nests under its call: the trace records a document bookmark
(epoch + char offset) per call, results are matched to calls by the LLM
tool-call id, and `OutputDocument.insert_line_at` splices the line in and
bumps the epoch so the view rebuilds. A bookmark invalidated by a
mid-document change (trimming, a snapshot replacement) falls back to the
standalone appended line, as does plain print, which cannot insert.

Reasoning in the console view is rendered by the projection, never by
changing the document: while a reasoning segment is the streaming tail
of a busy turn it shows as a small frame holding its last 8 lines; once
finalized (a following segment arrives, or the turn goes idle) it
collapses to a single header line with its line count. Clicking the
header expands the full text under it, and clicking again re-collapses;
the expansion state is view-local and resets when the document epoch
changes.

The trace line's timestamp is opt-in: it is omitted by default and shown
only with `UAGENT_TOOL_TRACE_TIMESTAMP=1`.

A tool may also expose a `TOOL_WARNING` callable returning a warning line
for the call ("" when there is none) — e.g. a dangerous git operation run
with the override, or a checkout that charges. Warnings are shown on
their own line under the action line, in yellow (`tool_warning` segment
kind), above the argument details. Result lines are green on success and
red on failure (`tool_success` / `tool_failure`); a successful
write/patch result also shows its line-change counts (`+N -M`) derived
from the call arguments, and any result whose call took at least one
second shows its elapsed time (`(2.5s)`), measured to when the call
itself finished rather than when the result line is rendered. With
`UAGENT_TOOL_ARGS=full`
the content tier shows argument values in full instead of the bounded
summaries; values stay secret-masked either way.

A tool may suppress its trace using the extended flag:

- `TOOL_SPEC['function']['x_scheck']['emit_tool_trace'] = False`

`human_ask` uses this to suppress its trace in every mode. See
`DEVELOP_TOOL.md` section 3.4.1 for the describer contract.

### 3.5.1 Large tool-result artifacts

Textual tool results above `UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS`
(default: `100000`) are stored below `<state-dir>/artifacts/` (normally
`~/.uag/artifacts/`). The LLM receives a
bounded preview and an `artifact://...` reference instead of the full result.
Artifact storage uses the active session store when available and redacts
common credential values before writing the text artifact.

### 3.5.2 Tool Result persistence limits

The SessionStore persistence boundary caps each Tool Result record at 512 KiB
of UTF-8 data. The `metadata_json` field is limited to 8 KiB, and the stored
summary to 4 KiB. These limits apply to the durable copy; the in-memory result
used by the active interaction is not truncated by this boundary.

Before writing, persistent result content is recursively sanitized:
credential-like fields and inline credential values are redacted, and binary
payloads are replaced with bounded omission markers. If content must be
shortened, the persisted history remains valid JSON and carries
`_uagent_persisted_history: "truncated"` (or `"omitted"` when it cannot be
retained); metadata shortening is marked by
`_uagent_metadata_truncated: true`. The persistence metadata records the
original history size, and an available `artifact_ref` is retained so callers
can retrieve the full result through the artifact path. Existing stored records
and artifacts are not retroactively rewritten.

The read-only `artifact_read` tool accepts an artifact ID or reference and
returns a bounded line range. It permits access only to the active session's
artifacts. This keeps artifact retrieval provider-neutral and prevents a
provider adapter from receiving an unknown metadata field.

Session and artifact SQLite connections use WAL mode, `synchronous=NORMAL`,
foreign-key enforcement where applicable, and a busy timeout. Artifact writes
use a temporary payload followed by an atomic rename, and shared SessionStore
access is serialized. Message replacement and JSONL import are single
transactions; query indexes cover session-scoped messages, tool calls, policy
decisions, and artifacts. Deleting a session removes its new global Artifact
records and directories; legacy workdir-local Artifact paths are deliberately
left untouched. Before SQLite or JSONL persistence, tool-message copies are
also sanitized so inline image, audio, PDF, screenshot, and MCP binary fields
are replaced by bounded markers; the in-memory UI/remote attachment copy is not
modified.

Structural schema changes are versioned through `PRAGMA user_version` and
applied once, in a single transaction, on the first open of an older store.
Version 1 rebuilt `tool_calls` and `tool_results` with `(session_id, call_id)`
and `(session_id, result_id)` primary keys: provider- and import-supplied IDs
are only unique inside one conversation, so a store-wide key made any second
session that reused an ID abort its LLM round. The rebuild reuses the same DDL
constants as a fresh store so the two cannot drift. When auxiliary persistence
fails afterwards, the log callback disables SQLite writing for the remainder of
the run and reports it, instead of failing the interaction.

### 3.5.3 Exec progress: streaming, background runs, auto-slice

The four exec tools (`cmd_exec_json`, `pwsh_exec`, `bash_exec`,
`python_exec`) share one streaming base in `tools/safe_exec_ops.py`.
Reader threads drain the child's stdout/stderr into a per-process
buffer as the data arrives, so output is observable before exit while
the final result keeps exactly the bytes `subprocess.run()` would
have returned (children are spawned with binary pipes and decoded by
the reader threads, reproducing text-mode decoding and universal
newlines). Interrupt and timeout behave as before, except that an
interrupted result now also carries the output collected so far
(timeout already did).

On top of that base, `tools/exec_background.py` keeps a registry of
background execs keyed by `exec_id`:

- Each exec tool accepts `background: true` to start a command and
  return its `exec_id` immediately. `exec_poll` returns the output
  produced since the caller's last poll plus the status; `exec_kill`
  stops the whole process tree.
- Auto-slice: a synchronous call that runs longer than the slice
  threshold moves to the background and returns
  `{running: true, exec_id, output so far}` instead of blocking until
  the tool timeout. The feature is opt-out: `UAGENT_EXEC_PROGRESS`
  (ToolCallbacks `exec_progress_enabled`) defaults to on; setting it
  to `0`/`false`/`no`/`off` restores the previous synchronous-only
  behavior. The slice is `UAGENT_EXEC_SLICE_MS` (`exec_slice_ms`,
  default 15000 ms, minimum 250).
- At most 4 background execs run at once; further starts are refused
  with a clear reason. Background execs are in-memory only:
  `exec_kill` or host exit stops them; a generation cancel (Esc)
  never does.
- A background exec completes when its main process exits, not when
  its output pipes reach EOF: a descendant that inherits the pipes
  cannot keep the entry running, and output it writes afterwards
  still lands in the capture buffer for `exec_poll`. The entry
  records its process group at start, so `exec_kill` and host exit
  can still stop such a descendant after the entry has finished.
  A finished entry whose descendant may still be alive is kept past
  the finished-entry retention limit, so pruning never drops that
  cleanup handle; descendants that have exited but remain as
  zombies do not count as alive for this retention. Once the
  recorded group is gone, cleanup ownership is retired instead of
  signalling a group id that may have been reused.
- When a background exec finishes, exactly one
  `{"kind": "exec_job_notice", ...}` event is queued on the host
  event queue (the same shape as `sub_agent_job_notice`), carrying
  the exit code and whether unpolled output remains. The CLI renders
  it as a one-line notice and also hands it to the LLM at the next
  round boundary, relabeled as a timer event carrying a bounded
  notice text (never the output itself; the model fetches that with
  `exec_poll`). The LLM hand-off is suppressed when `exec_poll`
  already delivered the terminal state with all output read, and is
  claimed exactly once
  (`exec_background.claim_notice_llm_delivery`). Notice failures
  never affect execution.
- In Web, commands run in the worker process bound to the room.
  Pooled workers install a notice handler
  (`web_impl/exec_notices.py`), so auto-slice applies there too: the
  notice crosses the worker's pipe, is shown in the room, and starts
  a turn as the person who started the command. If they are no longer
  connected, it goes to the model with the room's next message. A
  worker that is recycled stops its commands and the room says so.
  Without a pooled worker (`UAGENT_WEB_WARM_WORKERS=0`, one room
  worker, or the sandbox) and in A2A, calls wait as before.
- In A2A, a command started with `background: true` belongs to the
  conversation (contextId, the AG-UI threadId; see
  `a2a/background_commands.py`). A turn binds the conversation as the
  notice sink (`exec_background.bind_notice_sink`). If the command ends
  during the run, the model gets the notice in one more turn before the
  run finishes. A command that is still running is not waited for, since
  it may be a server; the model hears of its end at the start of the
  conversation's next run. AG-UI clients get a `background_command`
  CUSTOM event when a command ends (at the start of the next run if none
  is active), and `backgroundCommands` in RUN_FINISHED lists what is
  still running.

While a foreground exec runs, new output lines are also shown under
the tool trace (tail lines only, ANSI-stripped) via
`tools/_trace.py`; this display path is best-effort and never affects
execution. New output fetched by `exec_poll` is shown the same way.

### 3.6 Tool levels

- **Tool Level (`tool_level`)**: Specified in `TOOL_SPEC` to control tool loading. `-1` is disabled, `0` is enabled, and `1` is conditional loading (disabled by default).

### 3.6.1 Tool-less mode (UAGENT_USE_TOOL / :tools on/off)

- **Environment variable**: `UAGENT_USE_TOOL=0` (or `false`/`no`/`off`) disables tool sending to the LLM at startup. All providers (OpenAI/Azure, Gemini/VertexAI, Claude, DeepSeek/Z.AI) are supported.
- **CLI argument**: `--use-tool` / `--no-use-tool` (all entry points: CLI/GUI/Web/A2A). Overrides `UAGENT_USE_TOOL` env var when specified. When neither is given, the env var (or default ON) is used.
- **Runtime toggle (CLI)**: `:tools on` enables tool sending; `:tools off` disables it. The change takes effect from the next LLM round.
- **Runtime toggle (Web)**: `GET /api/tools-enabled` returns the current state; `POST /api/tools-enabled` with `{"enabled": true/false}` toggles it (rejected while busy).
- **Implementation**: The runtime flag is `core.tools_enabled` (boolean, default `True`). It is initialized from `UAGENT_USE_TOOL` at startup in all entry points and read by `uagent_llm.run_llm_rounds()` each round via `getattr(_core_module, "tools_enabled", True)`.
- **Web settings catalog**: `GET /api/settings/catalog` returns `{"ok": true, "settings": [...]}` with one entry per known `UAGENT_*` setting: `name`, `kind` (`bool`/`number`/`enum`/`secret`/`string`), `group`, `default`, `is_set`, `restart_required`, and — for non-secret entries — the current `value`. `UAGENT_PROVIDER` entries also carry `choices` (the `ALL_PROVIDERS` list). Any authenticated identity may read it. `POST /api/settings/catalog` with `{"name": ..., "value": ...}` requires an admin principal (`value: null` unsets the setting). The value is validated against the catalog (unknown name, number format, enum membership; HTTP 400 on failure), applied to `os.environ`, and persisted through the same `save_uagent_envsec()` path as the CLI `:env set` / `:env save`; it returns `{"ok": true, "setting": ...}`. If persistence fails, the previous `os.environ` value is restored, so a rejected edit leaves no unpersisted runtime change.
- **Catalog derivation**: There is no stored settings registry. `web_impl/settings_catalog.py` derives the catalog at runtime from `get_known_uagent_env_keys()` (the source scan behind `:env`) unioned with the keys present in the process environment; kinds and defaults come from literal defaults and the `_env_bool`/`_env_int`/`_env_float` helpers at call sites, so the catalog cannot drift from the code. Number entries also carry `integer: true` when a consumer parses the value with `int(...)` (derived from `int()`/`float()` parses and int/float helper calls at call sites); integer settings are validated as integers, so spellings such as `1.5` or `1e3` that `int()` cannot parse are refused. Numeric literal defaults are parsed in full and normalized: digit separators are removed, so a default written as `100_000` is reported as `100000`.
- **Secrets and runtime-only keys**: Keys matching the `SECRET_RE` convention (`API_KEY|AUTH_KEY|ACCESS_KEY|ACCESS_TOKEN|_TOKEN$|TOKEN_IDENTITIES|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL` — the uag-settings pattern extended with `AUTH_KEY`/`ACCESS_KEY` so credentials such as `UAGENT_DEEPL_AUTH_KEY` are covered, and with `TOKEN_IDENTITIES` for `UAGENT_TOKEN_IDENTITIES`) are kind `secret`: their values are never returned (the entry carries `is_set` only) and writes are write-only. Keys in `_RUNTIME_ONLY_UAGENT_KEYS` are listed read-only (`runtime_only: true`) and writes are refused, because `save_uagent_envsec()` preserves them from the stored file, so an edit would silently not persist.
- **Restart semantics**: Env settings are consumed at startup, so every entry is marked `restart_required: true` and a saved change takes effect on the next start; the settings tab shows that note. Unlike `/api/tools-enabled`, the catalog POST has no busy check — a write cannot disturb a running turn, matching `:env set`.

### 3.6.2 GPT-5.4+ / Responses API tool flow

When `UAGENT_RESPONSES=1` and using OpenAI/Azure + GPT-5.4+, the tool sending logic changes:

**Default (native mode)**: All tools are sent to the server. The server-side `tool_search` narrows them. Management tools (`tool_catalog`/`tool_load`/`unload_tool`) are included. Eligible OpenAI/Azure Responses requests explicitly set `context_management: [{"type":"compaction","compact_threshold":...}]`, using the local auto-shrink threshold. Eligibility (`is_server_side_compaction_enabled`): the provider table in `responses_manager.py` says whether the transport sends compaction at all (OpenAI and Azure only); within those, llmcapa decides per model when it knows the model — its `server_compaction_forms` must contain `"threshold"` — and a model llmcapa has no compaction data for (e.g. an Azure deployment under its own name) keeps the provider default. llmcapa can thus turn compaction off for a model but never on for a provider whose transport lacks it. All three call sites (the request, the local auto-shrink skip, the structured auto-shrink projection) pass the same `depname`, so they always agree. The server compacts when the rendered input crosses that threshold; UAG does not separately call `/responses/compact` on this path. If a provider still returns a structured `context_length_exceeded` error, UAG makes at most one bounded retry after removing older history while preserving the latest user request. Persistent conversation history is not mutated.

**`UAGENT_GPT54_TOOL_SEARCH=legacy`**: Tools are narrowed client-side via `_select_tool_specs_legacy()`. Initially only `tool_catalog`/`tool_load`/`unload_tool`/`human_ask` are sent. The LLM discovers tools via `tool_catalog` and loads them via `tool_load`.

**`UAGENT_GPT54_TOOL_SEARCH=native`** (explicit): Same as default but management tools are excluded. `_should_preload_lazy_specs()` becomes True, registering all tools for server-side narrowing.

**Gemini/Vertex Interactions Tool Retrieval**: When llmcapa positively reports `tool_search` for the selected model and its Gemini API mode is `interactions`, UAG sends `{"type":"tool_search"}` plus eligible function definitions marked `defer_loading: true`. The provider retrieves schemas on demand; UAG still executes returned function calls under its normal permission checks. Unknown capability data keeps the existing `tool_catalog` flow. This is independent of `UAGENT_GPT54_TOOL_SEARCH`. The provider extra requires `google-genai[httpx]>=3.9.0,<4`; Gemini Developer API retrieval requests use `v1beta` explicitly because SDK 3.x defaults to `v1`.

**Anthropic Messages tool search**: When llmcapa positively documents server-side `tool_search` on the Messages API for the selected Claude model, UAG sends the official `tool_search_tool_bm25_20251119` tool and the registered tool catalog, excluding the redundant `tool_catalog`/`tool_load`/`unload_tool` bootstrap tools. Deferred definitions use `defer_loading: true`; a small direct-call set remains immediately available. Returned Anthropic content blocks (including `server_tool_use` and `tool_search_tool_result`) are retained and replayed unchanged on continuation, while ordinary discovered `tool_use` calls still execute through UAG's normal policy checks. Unknown capability data fails closed to the existing tool flow. `UAGENT_ANTHROPIC_TOOL_SEARCH` accepts `native` (default; prefers BM25), `bm25`, `regex`, or `off`; variants are still gated by llmcapa.

**Anthropic prompt caching**: On the direct Claude route only, UAG sets two stable explicit cache breakpoints — the last regular tool definition and the system block — and also sends the top-level automatic `cache_control`, whose breakpoint moves to the last cacheable block each request so the growing conversation is read from cache. Compatible gateways receive none of these directives and keep their own cache policy; if a platform rejects the top-level directive, the request is retried once without automatic caching. `UAGENT_CLAUDE_CACHE_TTL` selects the TTL of the two stable breakpoints. Both use the 1-hour cache by default: with server-side tool search the tool definitions are sent as one fixed set, so the prefix is stable, and the longer lifetime covers pauses over 5 minutes in interactive sessions. The two layers share one TTL because a longer-TTL breakpoint may not follow a shorter one. Setting `5m` selects the 5-minute ephemeral cache for both; any other value keeps the 1-hour default. The automatic breakpoint always stays at the 5-minute default, because longer-TTL entries must precede shorter ones.

**Anthropic server compaction**: On the direct Claude route, models that support on-demand compaction — decided by llmcapa (`server_compaction_forms` contains `"on_demand"`, via `llmcapa_util.server_compaction_forms`) when it knows the model, otherwise by the model-name rule in `_claude_on_demand_compaction_by_name` (Fable 5+, Mythos 5+, Opus 4.6+/5+, Sonnet 4.6+/5+, Haiku 5.5+) — use Anthropic's server-side compaction (beta `compact-2026-09-04`) instead of growing the cached history without bound. When a session resumes on a fresh user turn after an idle gap of `UAGENT_CLAUDE_COMPACTION_IDLE_MIN` minutes (default 10) and the converted history is estimated at `UAGENT_CLAUDE_COMPACTION_MIN_TOKENS` tokens or more (default 50000), UAG first sends the history in a separate summarization request and replaces it with the returned signed compaction block; the block is stored verbatim in the session store (`server_compaction_states`, provider `claude`) with a fingerprint of the messages it replaced, and is reapplied on later turns while the history still starts with those messages. If the history no longer matches, or the API rejects the block, the block is dropped and the full history is sent. Mid-loop rounds never trigger a compaction, and a failed or empty summarization simply proceeds with the full history. Set `UAGENT_CLAUDE_SERVER_COMPACTION=off` to disable the feature.

**xAI (Grok) server compaction**: On the Grok gRPC route (`grok_runtime.py`), `providers/xai_compaction.py` uses xAI's on-demand compaction (`client.chat.compact_context` in xai_sdk; xAI has no automatic threshold option). Only models llmcapa reports with the `"on_demand"` form are compacted — there is no model-name rule. On a fresh user turn (never mid-tool-loop) whose earlier history is estimated at `UAGENT_XAI_COMPACTION_MIN_TOKENS` tokens or more (default 50000), UAG compacts that history when either the session was idle `UAGENT_XAI_COMPACTION_IDLE_MIN` minutes (default 10) or the request is estimated to reach the model's long-context price threshold (llmcapa `extra.long_context_threshold_tokens`, `llmcapa_util.long_context_threshold_tokens`). Leading system messages are never compacted; the item goes right after them and is rebuilt each round as xai_sdk does (`ROLE_USER` message with `encrypted_content`). The item (`{"id", "encrypted_content", "model"}`) is stored in `server_compaction_states` (provider `grok`) with the fingerprint of the replaced messages, reapplied while the history still starts with them and the model is the same, and re-compacted together with newer turns on a later trigger. A failed or empty compaction, a rewritten prefix, a model switch, or a request that fails while an item is in use all fall back to the full history; the local auto-shrink stays as the safety net. The compaction call's usage is added to the round's usage. Set `UAGENT_XAI_SERVER_COMPACTION=off` to disable the feature. Stores written before the provider column existed keep their Claude rows: `SessionStore` moves `claude_compaction_states` into `server_compaction_states` on open.

**OpenRouter Responses Tool Search**: When the Responses transport is active and llmcapa positively reports server-side `tool_search` with the `regex` variant for the selected model, UAG sends `{"type":"openrouter:tool_search"}` and marks deferred function definitions with `defer_loading: true`. `human_ask`, `calculator`, `fetch_url`, `search_web`, and `python_exec` stay eager; `tool_catalog`/`tool_load`/`unload_tool` are omitted. UAG still executes returned functions under its normal permission checks. OpenRouter documents the server tool as beta and currently supports only `regex`. Since this route is stateless, UAG preserves structured Responses input, replays complete raw output items (including reasoning and search state), and sends matching `function_call_output` items; it does not use `previous_response_id`. `UAGENT_OPENROUTER_TOOL_SEARCH` accepts `native` (default when llmcapa confirms support), `legacy`, or `off` and is independent of `UAGENT_GPT54_TOOL_SEARCH`. Unknown capability data or missing raw history falls back to the existing schema/catalog path.

**OpenRouter Messages Tool Search**: Opt in with `UAGENT_OPENROUTER_API=messages`. UAG uses the Anthropic-compatible Messages endpoint (default Anthropic SDK base URL `https://openrouter.ai/api`, override with `UAGENT_OPENROUTER_MESSAGES_BASE_URL`). When llmcapa confirms server-side Messages `tool_search` with `regex`, UAG sends `tool_search_tool_regex_20251119`, defers non-eager function definitions, and replays the returned Anthropic content blocks unchanged. Tool execution remains local and permission-checked. This setting is independent of `UAGENT_RESPONSES`; without it OpenRouter retains its existing Chat/Responses route.

**DeepSeek Responses client-side Tool Search**: When llmcapa confirms client execution on the Responses API for `deepseek-flash`, UAG sends `{"type":"tool_search","execution":"client"}`. It maps the returned `tool_search_call` to the local catalog, then replays the matching `tool_search_output` with the selected full function schemas. Actual functions still run through UAG's normal permission checks. This is client-side search, not server retrieval; the conversation is stateless and replays its history without `previous_response_id`. Chat Completions does not support deferred loading, and llmcapa does not mark `deepseek-v4-pro` as supported. `UAGENT_DEEPSEEK_TOOL_SEARCH` accepts `native` (default when llmcapa confirms support), `legacy`, or `off`, independently of the OpenAI and OpenRouter switches.

**DeepSeek Messages Tool Search**: Opt in with `UAGENT_DEEPSEEK_API=messages` (default Anthropic SDK base URL `https://api.deepseek.com/anthropic`, override with `UAGENT_DEEPSEEK_MESSAGES_BASE_URL`). On `deepseek-flash`, UAG uses the client-side Messages deferred-loading protocol: the callable `tool_catalog` performs local search, and the catalog result is converted to declared `tool_reference` blocks in the next user message. Tool definitions remain deferred until referenced; actual tool execution remains local and permission-checked. `UAGENT_DEEPSEEK_TOOL_SEARCH=legacy` or `off` disables deferred loading. llmcapa does not mark `deepseek-v4-pro` as supported. This API selection is separate from `UAGENT_RESPONSES`; Chat Completions remains unchanged.

**Meta Responses hosted tool search**: When llmcapa positively confirms `tool_search` support for a Meta model on the Responses surface with server execution, UAG sends `{"type":"tool_search"}` and marks non-eager function tools with `defer_loading: true`. Meta's hosted search runs on the server: a deferred tool's name and description stay visible while its parameter schema is withheld, and the API returns the loaded definitions as `tool_search_call` / `tool_search_output` items in the same response, after which the tool is called normally. `human_ask`, `calculator`, `fetch_url`, `search_web`, and `python_exec` stay eager (the same eager set as the OpenRouter route), and client-declared tools are never deferred. UAG still executes returned functions under its normal permission checks. Client-executed search is not used on this route. Meta shares the `UAGENT_GPT54_TOOL_SEARCH` switch (there is no separate Meta switch): `native` (default when llmcapa confirms support) enables hosted search, `legacy` keeps the `tool_catalog` / `tool_load` interaction, and `off` sends the ordinary upfront schemas. Unknown capability data fails closed to the existing tool flow.

**Bedrock Converse (default route)**: Unless `UAGENT_BEDROCK_API` selects another route, UAG calls Bedrock through the Converse API (`providers/llm_bedrock_converse.py`) with a boto3 `bedrock-runtime` client. boto3 is not a base dependency: the provider dependency check installs it lazily the first time the Bedrock provider is used, and the client factory imports it only when creating the client. The region comes from `UAGENT_BEDROCK_REGION` (falling back to `AWS_REGION` / `AWS_DEFAULT_REGION` / the active AWS profile) and credentials from the standard AWS chain; startup validation requires only a resolvable region. `UAGENT_BEDROCK_BASE_URL`, when set, becomes the client `endpoint_url` (for VPC endpoints or proxies; a gateway-style `/openai/v1` suffix is stripped), and `UAGENT_BEDROCK_API_KEY`, when set, is used as a Bedrock API key: it is registered on the boto3 session's token provider chain as the `AWS_BEARER_TOKEN_BEDROCK` bearer token, backed by a private environ mapping, and the client config pins `signature_version="bearer"` — botocore's bearer-preference check reads `os.environ` only, so the pin is what makes the bearer signer win over any SigV4 credentials in the chain. The key stays scoped to this client (the process environment is never mutated, so clients built later still use their own credentials) and API-key-only authentication works without AWS access keys. The default model ID is `global.openai.gpt-6-luna` (`UAGENT_BEDROCK_DEPNAME`). Converse has no server-side tool search, so tool discovery fails closed to the selected-schemas behavior (the same treatment as Bedrock native mode) and no `tool_search` constructs are ever sent on this route. Prompt caching uses Converse `cachePoint` blocks in the Messages route's layout: stable breakpoints after the system blocks and the tool definitions, plus a moving breakpoint at the end of the last message so the growing conversation is read from cache (tool-less auxiliary calls keep only the system breakpoint). The stable breakpoints carry a one-hour TTL (`ttl: "1h"`) by default, like the Messages route; `UAGENT_BEDROCK_CACHE_TTL=5m` selects Bedrock's five-minute default TTL instead. A model that rejects the one-hour TTL is retried at the default TTL, and a model that rejects cache points entirely gets one retry without them; the rejection is remembered per model for the process, so later rounds start at the supported setting instead of paying the rejected request every round. When llmcapa's prompt-cache record covers the model, the record decides instead of the retries: a model recorded as not supporting explicit cache points on the Converse route — denied outright, denied on the `bedrock-runtime` endpoint, or with explicit support scoped to other APIs — is sent no `cachePoint` blocks at all, and for a recorded model that does support them the TTL is clamped to the recorded values and checkpoints are limited to the recorded fields. Models without a record keep the retry behavior. `UAGENT_BEDROCK_PROMPT_CACHE=0` disables prompt caching on this route. Cache reads and writes are reported through the usage fields `cacheReadInputTokens` / `cacheWriteInputTokens`, normalized to the same snapshot keys as the Messages route.

**Bedrock Messages tool search**: Opt in with `UAGENT_BEDROCK_API=messages`. UAG then calls Bedrock's Claude models through the AnthropicBedrock SDK client (InvokeModel), reusing the Anthropic Messages request path (`llm_claude.py` with `provider="bedrock"`) instead of the default Converse route. The region comes from `UAGENT_BEDROCK_REGION` (falling back to `AWS_REGION` / `AWS_DEFAULT_REGION`). A configured `UAGENT_BEDROCK_API_KEY` is passed to the SDK and sent as a bearer token (the SDK also reads `AWS_BEARER_TOKEN_BEDROCK` from the environment itself); without a key, credentials come from the standard AWS chain. `UAGENT_BEDROCK_BASE_URL` does not apply on this route, and neither setting is required by startup validation. When llmcapa positively documents server-side `tool_search` on the Messages surface for the selected model (the Amazon profile records InvokeModel only, never Converse), UAG sends `tool_search_tool_bm25_20251119` (or the regex variant when requested), defers non-eager function definitions, and replays the returned Anthropic content blocks unchanged. Prompt-cache directives and server compaction stay off on this route; they are direct-Anthropic features. `UAGENT_BEDROCK_TOOL_SEARCH` accepts `native` (default; prefers BM25), `bm25`, `regex`, or `off`; when it is unset, the shared `UAGENT_GPT54_TOOL_SEARCH` mode applies, as it always has for Bedrock. The gateway route is selected with `UAGENT_BEDROCK_API=gateway`; its Responses discovery is governed by the client-side gate below. On the gateway route the base URL is normalized for AWS's official hosts: a bare `bedrock-runtime` / `bedrock-mantle` endpoint (for example one carried over from a Converse setup) gains the `/openai/v1` suffix the OpenAI-compatible surface lives under, a base already ending in `/v1` or `/openai/v1` is preserved (on Mantle most models are served under `/v1` and only some under `/openai/v1`), and a full request URL ending in `/openai/v1/responses`, `/openai/v1/chat/completions`, `/v1/responses` or `/v1/chat/completions` is reduced to the base form; any other host is used unchanged.

**Bedrock Responses client-side Tool Search**: On the gateway route (`UAGENT_BEDROCK_API=gateway`), client-executed tool search runs only when the configured `UAGENT_BEDROCK_BASE_URL` host is Bedrock's official OpenAI-compatible endpoint (`bedrock-runtime.<region>.amazonaws.com`, including the FIPS variant, or `bedrock-mantle.<region>.api.aws`; a proxy in front of it opts in explicitly with `UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1`) AND llmcapa records client execution on the Responses surface for the model (the Amazon profile keeps per-surface execution in `extra.execution_by_surface`). UAG then sends `{"type":"tool_search","execution":"client"}`, marks non-eager function tools with `defer_loading: true`, maps the returned `tool_search_call` to the local catalog, and replays the matching `tool_search_output` with the selected full function schemas — the same client protocol as DeepSeek, over the standard structured Responses builder instead of the flattened-transcript gateway builder. The route is stateless and never sends `previous_response_id`. Hosted (server-executed) search is not available on these endpoints and is never claimed. Claude models, unknown endpoints, and missing records keep the fail-closed selected-schemas behavior. `UAGENT_BEDROCK_TOOL_SEARCH` is read first (shared with the Messages gate; `native` default, `legacy`, or `off`), then the shared `UAGENT_GPT54_TOOL_SEARCH` switch.

**Other providers**: Use the standard Chat Completions or Responses API path. Tools are discovered and individually loaded through `tool_catalog` → `tool_load`. The `UAGENT_GPT54_TOOL_SEARCH` setting has no effect.

**Discovery diagnostics (opt-in)**: Set `UAGENT_DEBUG_TOOL_DISCOVERY=1` to append one JSON line per tool-sending round to `tool_discovery.jsonl` in the log directory. Each record carries the discovery decision (`mode`, `reason`), the provider/model, and whether `tool_catalog` was among the sent tools (`catalog_sent`), so a round where the model called `tool_catalog` unexpectedly can be checked after the fact. Off by default; when off, the round path pays only an env check.

**Prompt steering reconcile**: The system prompt is built once at session start, possibly from environment-derived route values, so its tool_catalog steering can disagree with the discovery mode a later round actually runs (for example after a mid-session model switch). In `_run_one_round`, before the semantic message transform, the prompt is rebuilt for that round's route and the stored system entry is swapped when it holds a stale variant; a `[System Prompt] Rebuilt for ...` line is printed when a swap happens. The hook lives in the shared path on purpose: the default-on registry runner returns before the OpenAI-compatible fallback, so a hook inside that fallback would never see those rounds. It also runs before the semantic transform on purpose: with translation on, the transform rewrites the system entry, so a reconcile after it would no longer recognize the entry and would miss the outgoing copy. Sub-agents are unaffected: they use their own role prompts and never carry the steering text.

**`previous_response_id` continuity**:

- OpenAI/Azure Responses: keep `previous_response_id` across tool loops when valid (`resp_*`).
- **Grok / OpenRouter / DeepSeek client Tool Search / Bedrock client Tool Search**: never send `previous_response_id`; continuity uses full local history. OpenRouter's non-native compatibility path stringifies `input`; OpenRouter native Tool Search, DeepSeek client Tool Search, and Bedrock client Tool Search replay structured Responses items and search state.
- On stale rid / `invalid_prompt` / `APIResponseValidationError` (e.g. string `error.code`): clear rid, set `responses_state["_stale_rid_occurred"]`, retry once with full history; second failure clears continuation.
- Compat strip: `apply_openrouter_responses_compat` and `_normalize_openrouter_send_kwargs` always pop `previous_response_id`.

**Auto-unload**: Skipped when `previous_response_id` is set (any provider), or when native GPT-5.4 tool_search, Gemini Interactions Tool Retrieval, OpenRouter Responses Tool Search, DeepSeek Responses client Tool Search, or Bedrock Messages Tool Search is active.

See `TOOL_FLOW.md` for full details.

### 3.7 Agent Skills lifecycle

- `:skills` appends the selected skill as **this turn's user message** at the current position (`util_message.build_skill_user_message`): a readable first line `[Skill] <name> (<path>)`, then the skill body and the execution instructions. The activation record (name, path, declared `allowed-tools`, hooks digest, `seq`, `active`) travels in the message's `_uagent_skill` key, which session logs and the session store keep (`normalize_message_from_log` keeps it on reload) and `project_messages_for_provider` strips before any provider call. Nothing before the new message changes, so the prompt cache, the Responses continuation and the Gemini cache stay valid. `UAGENT_SKILL_INJECTION=system` opts back into the earlier behavior: a `[SKILL] name=… path=… allowed-tools=… hooks_sha256=… seq=…` system message at the end of the leading system block (the confirmation then says "system-level instruction", the continuation is reset and the Gemini cache cleared). Design: `docs/archive/SKILL_INVOCATION_MESSAGE_DESIGN.md` (#665).
- Both forms are activation records everywhere: reconcile (Web workers), `:skills active`, the duplicate check, `:skills clear`, `finish_skill`. Ending a skill removes a `[SKILL]` system message as before but only marks a user-form message `active: false` (deleting a past user message would rewrite the history, break the prompt cache and invalidate a server compaction item). `finish_skill` says in its tool result that the skill is finished (no message can go between a tool call and its result); `:skills clear` appends one `[Skill finished] …` user note (`_uagent_skill_note`).
- An active user-form skill message is never summarized away: `shrink_messages` and `compress_history_with_llm` put it back right after the summary when the shrink would drop it, the structured projection keeps those older than its checkpoint after the checkpoint summary, and the Claude and xAI server compaction paths re-send it right after the compaction item when the item covers it (recognized by its text, `skill_history.active_skill_message_contents`, since provider-bound copies carry no record). A finished skill's message is summarized and compacted like any other. `:skills apm use` follows the same mode: by default it appends the skill as a user message built by the same builder (and records its text for the compaction paths); with `UAGENT_SKILL_INJECTION=system` it inserts its `[SKILL]` system message as before.
- Skill messages are persisted to the session log and restored on reload.
- Supporting files are not loaded up front. The skill message ends with a `[Skill files]` note giving the skill directory and telling the model to read a file only when needed with `skills_read_file`. That tool returns a line range (`start_line` from 1, `max_lines` default 500, at most 5000; never more than 60,000 characters, cutting an oversized single line with `line_truncated`) and reports `start_line` / `end_line` / `total_lines` / `has_more` / `next_start_line`. The `maxb` file-size limit is unchanged.
- `load_skill_frontmatter_only` (used when listing skills) reads SKILL.md only up to the closing `---`; the 2 MB size limit is still checked on the file size.
- Skill roots (`agent_skills_shared.get_skill_roots`), highest precedence first: `UAGENT_SKILLS_DIRS` (scope `configured`); project roots under the working directory (`project`): `./.agents/skills`, `./.uag/skills`, `./skills`, `./.claude/skills`, `./.cursor/skills`, `./.github/skills`, `./.uag/plugins/*/skills`, `./.claude/plugins/*/skills`; then user roots (`user`): `~/.agents/skills`, `~/.uag/skills`, `~/skills`, `~/.claude/skills`, `~/.uag/plugins/*/skills`, `~/.claude/plugins/*/skills`. When two skills share a name, the earlier root wins (project overrides user); `skills_list` marks the other with `shadowed_by`, and the catalog leaves it out with a log warning.
- Project roots are searched only in trusted projects, so a repository cannot add skills silently. `:skills trust` records the working directory (it then covers its subdirectories) in `<state dir>/trusted_skill_projects.json`, `:skills untrust` removes it and `:skills trusted` lists the entries; the home directory always counts as trusted, and so does every project in embedded mode (`--embedded` / `UAGENT_EMBEDDED=1`), which runs without interactive commands. When an untrusted project has skills, the user is told once per project (display notice) and they are left out of discovery.
- Scans are bounded: at most 6 levels below a root and 2000 directories, skipping `.git`, `node_modules`, `__pycache__`, `.venv` and `venv` (`iter_skill_dirs`).
- At session start `build_initial_messages` adds one `[SKILL CATALOG]` system message (`runtime/skills_catalog.py`) listing each skill's name, description and SKILL.md location in `<available_skills>`, and telling the model to activate a matching skill with `skills_load`. It is omitted when no skills are found, when `UAGENT_SKILLS_CATALOG=0`, in Sandbox mode (the skill roots are host directories), or when tools are off at startup (`core.tools_enabled`, from `--no-use-tool` or `UAGENT_USE_TOOL=0`). When a catalog is sent, `skills_load` and `skills_read_file` are loaded (`skills_catalog.ensure_skill_tools`, with `enable_single_tool(append=True)` so they follow the `--enable-tool` tools) and pinned, because embedded mode hides `tool_load`. `:skills trust` / `untrust` rebuild it in the current history, and turning tools off or on (`:tools off|on`, the Web toggle) drops or restores it, and when a model rejects tools and they are auto-disabled the retry and later rounds drop it; a history whose catalog changed resends its system messages on the next round (the Responses continuation is cleared). Like project instruction files, it is not carried over by `:load`.
- Loading is lenient, validation is not: `skills_load` and the catalog retry malformed frontmatter once with colon-containing plain values quoted (`parse_frontmatter_yaml(lenient=True)`), and list a skill whose name has problems (warning in the log, directory name used when it has none); a skill with no description or unreadable frontmatter is skipped. `skills_validate` still reports all of these as errors.
- A model-initiated `skills_load` becomes a user-form activation (`runtime/skill_load_activation.py`, called from `_execute_tool_calls`): the tool result is replaced by a short note (path, `resources`, hooks) and the skill message built by `build_skill_user_message(selected_by_user=False)` (which says the model loaded the skill and may load others, instead of the `:skills` user-selection text) is appended after the round's tool results, so the truncation, shrinking, structured-projection and Claude/xAI compaction paths treat it like a `:skills` activation and a repeat load returns `already_active` while the loaded definition (frontmatter and body, `definition_sha256` in the record) is unchanged; a changed definition ends the earlier activation (`_clear_skill_messages`) and is delivered again (`superseded`). A Responses API continuation cannot take a user message after tool outputs, so there the body stays in the tool result, which is marked with `_uagent_skill_load` (path and definition digest); a repeat load is deduplicated only while that marked message is still in the history and the skill is active at runtime (a superseding load removes the earlier markers, and a result large enough to be stored as an artifact is not marked, since only its preview reaches the model), so the model can load the skill again after shrinking drops it. `skills_load` results are exempt from `UAGENT_TOOL_RESULT_MAX_CHARS` (`runtime.history.UNBOUNDED_RESULT_TOOLS`); results above the artifact threshold are still stored as artifacts.
- Running by name (`runtime/skill_invocation.py`): `:skills <name> [request]` selects the skill directly (`find_skill`; `<plugin>:<skill>` matches a skill under `.../plugins/<plugin>/skills/`), and `util_tools.handle_command` tries `:<name> [request]` (`invoke_skill_shortcut`) only after every built-in and dynamic command, just before "Unknown command", so a skill never replaces a command. `RESERVED_COLON_COMMANDS` now lists every built-in handled in `handle_command` (`otel`, `credential(s)`, `session(s)`, `mem-restore` were missing). The request text is appended as a user message after the activation.
- Invocation control (Claude Code frontmatter): `skill_model_invocable` / `skill_user_invocable` in `agent_skills_shared`. A `disable-model-invocation: true` skill is left out of the catalog (it still owns its name) and `skills_load` refuses it unless called inside `user_skill_invocation()` (a context variable set by `:skills`, so a tool argument cannot claim it); the tool policy then asks no hook confirmation. A `user-invocable: false` skill is hidden from `:skills` and the shortcut. `skills_list` reports both as `model_invocable` / `user_invocable`.
- `skills_load` returns `resources`: the skill's bundled files relative to its directory, listed but not read (at most 200; `resources_truncated` is set when there are more).
- A skill is identified by its canonical directory (`skill_history._skill_key`): two skills with the same frontmatter `name` from different roots (for example `~/.claude/skills/pdf` and `./skills/pdf`) keep separate pins, hooks and records, and the name is only the display label (and the key of a registration without a path). A skill reference passed to `finish_skill` or `unpin_skill_tools` may be a path or a name; a name resolves only when exactly one active skill carries it — otherwise `finish_skill` returns an error listing the paths and nothing is cleared. When a `[SKILL]` message and a record both have a path, the path decides whether they match. The hooks engine labels skill hooks `skill:<directory>`.
- `allowed-tools` (the tools pinned and loaded while the skill is active; uag does not use it to restrict tool use) is a string of names separated by commas and/or spaces, or a list of strings (`agent_skills_shared.parse_allowed_tools`). Claude Code tool names map to uag tools (`Read`→`read_file`, `Write`→`create_file`, `Edit`/`MultiEdit`→`replace_in_file`, `Bash`→`bash_exec`, `Grep`→`file_grep`, `Glob`→`search_files`, `LS`→`list_dir`, `WebFetch`→`fetch_url`, `WebSearch`→`search_web`); an argument pattern such as `Bash(git log:*)` is dropped and the whole tool is pinned. Claude Code tools with no uag counterpart (`Task`, `TodoWrite`, `NotebookEdit`, …) produce a validation warning, are listed in `skills_load`'s `allowed_tools_ignored`, and are not pinned. A list is written to the `[SKILL]` header joined with `, ` (`format_allowed_tools`), never as a Python repr. Object skills (`agent_skills_object`) keep their own parsing, since it feeds their definition digests.
- `:skills status` shows active skill messages; `:skills clear` removes them.
- Keep skill instructions separate from the base `SYSTEM_PROMPT`.
- Active skills are tracked per skill in `tools/skill_history.py`, keyed by (owner, frontmatter `name`) — the name falling back to the skill directory path. Each record holds the tools that skill pinned, so finishing one skill releases only its own messages and pins; a tool pinned by several skills stays pinned until the last of them finishes. `finish_skill` without a `skill` argument finishes all of the current owner's active skills (the historical behavior); with `skill` (a name or directory path) it finishes only that one.
- A skill may declare Claude-style `hooks` in its SKILL.md frontmatter (event name -> matcher groups -> hook defs). On load they are registered in the hooks engine's in-memory overlay (`hooks_engine.register_skill_hooks`), never written to the plugin registry file, and merged into every `load_hooks_registry()` result while the skill is active, annotated as `skill:<name>` with the skill directory as the plugin-root analog. They are removed when the skill finishes or when skill state is cleared (`:skills clear`). An invalid hooks definition is ignored with a warning and never blocks loading the skill.
- Loading a skill whose hooks include an executable type (`command` / `http` / `mcp_tool`) requires host confirmation: `tool_policy.policy_for("skills_load", ...)` classifies that call as destructive, so the common dispatcher asks before any hook is activated (the interactive `:skills` path already asks for the skill itself; its confirmation lists every hook the skill registers — event, matcher, type and the command, HTTP target or MCP tool, with long payloads cut by an explicit `+N chars` marker — warns when any of them executes something, and lists the validation errors and warnings `skills_list` found. The hooks digest shown is compared with the one `skills_load` registers; if SKILL.md changed in between, the activation is undone and the command is cancelled). The `:skills apm use` path does not go through the dispatcher, so it asks via `human_ask` before applying a skill with executable hooks, and cancels the apply when the answer is not a confirmation. Active-skill state carries an owner key (`hooks_engine.current_skill_owner`): a Web room — resolved from the session-selection context the Web routes bind around command handling, from the Web room context the Web worker binds for the room it is running, or from the bound turn context's `room_id`, all spelling the same key — an A2A session, or the default owner for the CLI and other ownerless contexts. The Web worker also binds the turn context around its `UserPromptSubmit` dispatch, which runs before the turn binding for the LLM rounds. Every clear path (`:load` / `:sessions load` via `_clear_session_skills`, `:skills clear`, finish-all) releases only the current owner's skills, and `load_hooks_registry()` merges only the current owner's skill hooks, so rooms sharing one process never release or fire each other's skill state. Within an owner, `:load` / `:sessions load` release every active skill's pins and hooks on the switch, so the previous session's hooks never fire in the loaded one. The loaded session's skills are not re-registered (the same treatment tool pins already had); loading a skill again re-activates it. Skill directory paths are stored in canonical absolute form at registration, so `finish_skill` by directory still resolves after `:cd`. In the `:skills` selector, a restored `[SKILL]` message whose runtime state was cleared is not treated as already active: selecting it again goes through confirmation and registration (replacing the stale message), while a skill with live runtime state still reports Already active. Web turns run in worker processes that never saw the parent process's activation (registrations are process-local and do not travel with the room state), so at turn start the worker re-derives the room's active skills from the history it is about to run with (`tools/skill_history.reconcile_active_skills_from_messages`): each `[SKILL]` message's skill is re-registered from its current SKILL.md frontmatter under the room's owner before any hook fires, a skill whose file can no longer be read is skipped, and a derived registration is released once its message leaves the history (e.g. the skill was finished in the parent). Registrations made directly in the worker process (an in-turn `skills_load`, which inserts no message) are not governed by the reconciliation and persist as before. No confirmation is asked at derivation time, but hooks are bound to the activation: each `[SKILL]` message records a SHA-256 digest (`hooks_sha256=`) of the hooks definition that was activated, and derivation registers hooks only when the file's current hooks still match that digest. Hooks added or changed after activation — and messages written before digests were recorded, which carry none — derive the skill and its pins without hooks, until the skill is activated again through a confirming path. A derived registration records the activation metadata it was built from (the hooks digest and the declared `allowed-tools`); when the history's activation message for the same skill carries different metadata (the skill was cleared and re-activated with changed hooks or changed `allowed-tools`, which rewrote its message), reconciliation rebuilds the registration from the new activation instead of adopting the stale one, so the old commands stop running in the worker, the newly approved hooks take effect, and the pins are replaced with the newly declared tools. Re-applying a skill through the APM path replaces its previous activation message (as the local `:skills` apply path does), so the history carries one activation per skill; if a history nevertheless carries two activation messages for the same skill, reconciliation takes the latest one, since it is the activation approved most recently.
- Which side wins when a registration and the history's activation message disagree is decided by activation order. Every activation is stamped with a sequence number from a monotonic counter (`tools/skill_history.next_skill_activation_seq`): an activation message records it as the last header field (`seq=`), a direct registration carries it on its record, and the transferable snapshot carries it per entry, so a restored registration keeps its place in the order. For a Web room the counter's high-water mark also travels with the room (`WebRoom.skill_activation_seq`, part of the room state sent to and returned by workers), so the server and its workers draw stamps for the room from one lineage; on the CLI and other single-process hosts the process-local counter is the whole story. Reconciliation compares stamps when the activation metadata differs: the higher stamp wins — a direct registration stamped newer than the history's activation is an approved in-turn reload of an edited skill (it inserts no message) and is kept exactly as registered, while one stamped older is rebuilt from the newer activation message, as is a derived registration whose message is stamped newer than the record. Equal stamps with identical metadata adopt as a no-op; equal stamps with differing metadata fall back to rebuilding from the history. Messages written before sequences were recorded carry no stamp and read as sequence 0 — older than every stamped activation — so a stamped direct registration wins over a legacy history entry, while an unstamped history still derives and rebuilds exactly as it did before stamps existed. A skill reset (`skill_reset_generation`) still releases every registration regardless of stamp, and the counter never rewinds, so activations after a reset always carry higher stamps than the ones before it.

### 3.8 Batch state helper

- `src/uagent/tools/batch_state_tool.py` provides SQLite-backed state and event history for multi-file tasks. The database defaults to `~/.uag/batches/task_history.sqlite3` (override with `UAGENT_BATCHES_DIR`), uses WAL and transactions, stores `conversation_id` and `instructions`, and does not create JSON state files.
- Default database: `~/.uag/batches/task_history.sqlite3`
- Override the database directory with `UAGENT_BATCHES_DIR`
- `load` can resume an existing task and restore `task_description`, `instructions`, `conversation_id`, target files, progress fields, and event-backed state.
- Supported actions: `init`, `load`, `status`, `current`, `complete_file`, `skip_file`, `error_file`, `reset`, `finalize`, `list`

### 3.9 OS-level scheduling (set_timer with os_persist=True)

`set_timer` supports OS-native scheduling via `os_persist=True`. When enabled, the timer is registered with the OS scheduler instead of the in-process `SchedulerStore`, allowing it to fire even when uag is not running.

**Supported OS backends:**

| OS | Primary | Fallback |
|---|---|---|
| Windows | `schtasks` | - |
| Linux | `systemd-run` (transient timer unit) | `at` |
| macOS | `at` (requires `atrun` daemon) | - |

**Flow:**

1. `set_timer(os_persist=True, seconds=..., message=..., on_timeout_prompt=...)` is called.
1. `tools/os_scheduler_helper.py` registers a job with the OS scheduler.
1. At the scheduled time, the OS runs: `python <package>/scheduled_launch.py --scheduled-payload-id <id> --scheduled-payload-dir <dir>`. It is started by its path, so it also works for a UAG that runs from a source folder without being installed. If the run fails, it leaves a record that a running CLI or GUI shows (`scheduler/os_failures.py`). The prompt and the workdir are read from that payload file and never appear on the command line.
1. If another process has the conversation that set the timer open (`runtime/session_store_presence.py`), uag stores the timer as a due timer of that process and exits once it is taken. Otherwise it continues that conversation in non-interactive mode, or a new one if it cannot be restored (`scheduler/os_timer.py`). It passes the message to the LLM as a timer, runs one turn, and exits.

**Actions:**

- `action="create"` (default): Creates an OS schedule. Returns a job name (`uag_timer_<uuid>`).
- `action="delete"`: Deletes an OS schedule by job name.
- `action="list"`: Lists all uag-created OS schedules.

`list` returns the same job names that `create` returned, and `delete` accepts those names on every backend. Because `at` queues jobs even when its daemon is not running (macOS `atrun` ships disabled; Linux `atd` may be stopped), creation on the `at` path first checks that the daemon is actually able to run jobs and fails with an explanatory error otherwise, instead of reporting success for a job that would never fire.

On Windows the task is registered from an XML definition (`schtasks /create /xml`), not from the schtasks options, which reject this kind of timer and take the date in the format of the user's region. A task whose start was missed (the PC was off or asleep) runs when the PC is available again, for up to 7 days, and tasks also run on battery power. The task needs its user to be logged on. It is removed as soon as uag has started from it.

**Implementation:**

- OS backend logic: `src/uagent/tools/os_scheduler_helper.py`
- `--inject-message` / `-M` CLI option triggers one-shot LLM processing at startup (see Section 0.1).
- CLI startup injects the message and runs LLM rounds before the interactive loop (see `cli_startup.py`).

### 3.10 APM (Agent Package Manager) skill integration

Microsoft [APM](https://github.com/microsoft/apm) (`apm install`) materializes
packages under `apm_modules/`; each package carries its skills at
`<package-dir>/.apm/skills/<skill-name>/SKILL.md`. The package directory
depends on the dependency kind:

```
<project-root>/
  apm_modules/
    <alias>/                    aliased dependency
    <owner>/<repo>/             git dependency
    <org>/<project>/<repo>/     Azure DevOps git dependency
    _local/<name>/              local dependency
    _local/<hash>/<name>/       transitive local dependency
      .apm/
        skills/
          <skill-name>/
            SKILL.md
```

The `:skills apm` subcommand (implemented in `src/uagent/tools/skills_apm_tool.py`)
discovers and activates those skills without requiring APM CLI integration.

**Subcommands:**

| Command | Description |
|---|---|
| `:skills apm list` | Scan `apm_modules/` package directories for `.apm/skills/` SKILL.md files and list them |
| `:skills apm use <name\|#>` | Load and activate an APM skill |
| `:skills apm dir` | Show current APM project root (default: workdir) |
| `:skills apm dir <path>` | Set APM project root directory |
| `:skills apm help` | Show help |

**Behavior:**

- APM project root defaults to `os.getcwd()` (workdir). Can be overridden with
  `:skills apm dir <path>` or via module-level `_apm_dir`.
- Skills are loaded via existing `load_skill_doc()` / `load_skill_frontmatter_only()`
  from `agent_skills_shared.py` (same Agent Skills spec format).
- `:skills apm use` adds the skill to the conversation history as a user message
  built by the same builder as `:skills <name>`, or as a `[SKILL]` system message
  with `UAGENT_SKILL_INJECTION=system` (see section 3.7).
- The user runs `apm install` themselves; uagent only reads the resulting files.
- The tool provides no `TOOL_SPEC` (CLI-only; LLM does not call it directly).

______________________________________________________________________

## 4. Workdir / banner / long-term memory

### 4.1 Workdir selection

Workdir is decided in this priority order:

1. CLI option: `--workdir` / `-C`
1. Environment variable: `UAGENT_WORKDIR`
1. Fallback: current directory

CLI/Web/GUI perform workdir initialization inside `main()` (not at module import time).

### 4.2 Startup banner

The startup banner (workdir/provider/base_url/api_version/LLM API mode, etc.) is generated by:

- `runtime.runtime_init.build_startup_banner()` (via `runtime/runtime_banner.py`)

The mode line reports Gemini Developer API or Vertex AI as `Interactions API` or
`GenerateContent API`, based on the active model and configuration. Claude is
reported as `Anthropic Messages API`; Bedrock is reported as `Bedrock Converse`
or `Bedrock Messages API (InvokeModel)` for those routes (the gateway route
keeps the generic labels below); OpenAI-compatible Responses routing keeps
its existing `Responses` / `ChatCompletions` labels.

For the cloud providers the banner also reports the configured auth method
(`auth = ...`, method only, never key material): Bedrock resolves the method
per API route — Converse and Messages show `API key (Bearer)` when a
Bedrock API key is configured (on the Messages route the SDK's own
`AWS_BEARER_TOKEN_BEDROCK` read counts too) and
`AWS credential chain (SigV4)` otherwise, and the gateway route shows
`API key (Bearer)` only when a key is configured; Vertex AI shows `API key`, `credentials file`, or the ADC
fallback; Azure shows `API key` when one is configured.

### 4.3 Long-term memory and shared memory

Long-term memory and shared memory can be inserted as system messages at startup.

Insertion order is:

1. base system prompt
1. long-term memory messages
1. shared memory messages
1. skill messages (if active)

Keep memory content concise and stable; it should augment, not replace, the base prompt.

______________________________________________________________________

## 5. MCP server tooling notes

MCP-related tools include:

- `mcp_servers_tool.py`
- `mcp_tools_list_tool.py`
- `handle_mcp_v2_tool.py`
- `mcp_servers_shared.py`

Recommended development flow:

1. Confirm the server definition in `mcp_servers.json`.
1. List available tools with `mcp_tools_list`.
1. Add or update the server entry with `mcp_servers`.
1. Validate the configuration.
1. Test the target tool via `handle_mcp_v2`.

If something fails, first check whether the server entry is reachable and whether the listed tools match the expected transport.
Validate again after each config change.

For a UAG-managed HTTP MCP server that is explicitly trusted for distributed tracing, set `"trusted_trace_propagation": true` in that server's `mcp_servers.json` entry. The default is false; only the JSON boolean `true` enables propagation, direct URL calls cannot enable it, and stdio ignores it.

Recent smoke tests cover template creation and the basic add/list/validate/set_default/remove flow.

`mcp_servers_validate_tool.py` is hardened so it can still return raw output when callback-based truncation is unavailable.

______________________________________________________________________

## 6. Development checks

Common checks during development:

- Python syntax: `python -m py_compile src/uagent/` (or use the repository's validation tools)
- Format/lint: install `.[quality]`; Black is the canonical formatter (`python -m black src tests`) and Ruff is the lint gate (`python -m ruff check src tests`). Use the pinned versions from `pyproject.toml`, then verify with `python -m black --check src tests`.
- Type check: `mypy src/uagent` (config in `pyproject.toml` `[tool.mypy]`; `python_version` = project minimum `3.11`. Recent numpy ships `.pyi` with 3.12-only `type` statements, so `typings/numpy` + `mypy_path` shadow them and `follow_imports = skip` is set for `numpy*`.)
- Locale compile: `python scripts/compile_locales.py`
- Locale QC: `python scripts/po_qc_summary.py`
- Targeted tests: `pytest -q <path>` or the relevant `run_tests` flow
- If startup/tool/MCP behavior changed, run the affected path end-to-end
- Run the relevant test suite for the touched area

### Session summary diagnostics

`:sessions summarize` summarizes the full stored message history for each selected
session; bulk operation is still limited to ten sessions per invocation. It uses
the rolling, token-budgeted history compressor with no recent-message tail and
asks the model to retain the user's goal, success criteria, status, decisions,
constraints, and pending work. Automatic in-conversation compression uses the
same compressor but preserves the recent tail. Very long sessions can require
multiple sequential model requests; CLI exit summarization is
off by default and can be enabled with `UAGENT_SUMMARY_ON_EXIT=1`.

### Session keywords and topic relevance

`runtime/session_store_keywords.py` labels each session without an LLM. A
background thread (`kick_keyword_refresh`, at attach and after messages, at most
once a minute; a later message waits for the next run) counts the words of new user and assistant messages per session in
`session_keywords`, then picks up to four words that are frequent in the session
and rare in the others, by BM25's term weight. That weight also removes function
words, so no language needs a stop-word list; with fewer than five sessions there
are no keywords. A rewritten history is counted again from the start. Listings
use `session_title()`: the stored summary, else the first message and keywords.

`text_terms.py` finds the words. Japanese, Chinese, Korean and Thai need Janome,
jieba, Kiwi or PyThaiNLP; the background thread installs one only when a stored
conversation uses that language and `UAGENT_AUTO_INSTALL` is `allow`. Japanese and
Korean verbs stay searchable but do not become keywords. Until it is installed,
only the Latin words of such a text count. All other languages are split at
spaces. `session_resume` orders topic matches by `rank_sessions()` (BM25 over
messages); with `when=latest` it takes the newest clearly relevant session.
Run `tests/test_session_keywords.py` when changing this path.

Set `UAGENT_SESSION_SUMMARY_DEBUG=1` before launching the CLI to write
`[session-summary-debug]` diagnostic records to stderr while `:sessions summarize`
or history compression runs. The records include provider/model, selected API
path, response status/shape, and text lengths, but not prompt or response text.
Disable the variable (or set it to `0`) to turn diagnostics off. For example, in
PowerShell:

```powershell
$env:UAGENT_SESSION_SUMMARY_DEBUG = "1"
python -m uagent
```

If a change affects startup, tools, or MCP behavior, verify the corresponding flow end-to-end.

### 6.1 Runtime process-exit policy

Interactive/runtime paths must not kill the whole process for recoverable failures.

- Runtime helpers **raise** (`ValueError` / `RuntimeError`) instead of calling bare `sys.exit`.
- Callers **return or report** errors (CLI/GUI/Web/A2A print or map to protocol errors).
- Intentional **startup fail-fast** may still exit (codes `1` / `2`) from entry/startup modules only.
- Tool host (`tools/__init__.py` `run_tool` / `run_tools_parallel`) converts `Exception` and `SystemExit` from tool runners into error strings so a tool cannot terminate the agent. `KeyboardInterrupt` is not swallowed at that boundary.
- Do not reintroduce bare `sys.exit` on post-startup runtime helper paths.

______________________________________________________________________

## 7. Source code navigation tools (idx family)

The `*2idx` tools let you fetch a numbered index or a specific definition section from a source file without reading the whole thing. All follow the same interface:

```
<tool>(path="...", mode="index")   → numbered table of contents
<tool>(path="...", mode="section", section=N) → source code of the N-th definition
```

All idx tools return the standard result envelope (see `DEVELOP_TOOL.md`
§4.0), not the raw text. On success the envelope is
`{"ok": true, "msg": "<first line of the text>", "d": {"text": "..."}}`:
the index or section text itself is the payload at `d.text`, so callers
read the source text from there. On failure the envelope is
`{"ok": false, "st": <outcome code>, "msg": "<what went wrong>"}` with no
`d` payload (`st` is `err` for a plain failure; a missing `path` returns
`args` because the call did not run).

| Tool | File(s) | Parser | Detects |
|--------|-----------------|---------------|---------|
| `md2idx` | .md | heading parser | ATX/setext headings |
| `py2idx` | .py | `ast` | class, def, method, decorator |
| `ts2idx` | .ts / .js | regex | class, interface, type, enum, function, arrow, method, namespace |
| `jv2idx` | .java | regex | package, class, interface, enum, record, field, constructor, method, throws |
| `cs2idx` | .cs | regex | namespace, class, struct, record, interface, enum, property, constructor, method, delegate, event, operator |
| `dart2idx` | .dart | regex | library, mixin, extension on, typedef, class, factory, getter/setter, top-level function |
| `cpp2idx` | .c/.cpp/.h/.hpp | regex | namespace, class, struct, union, enum, template, function, constructor, destructor, method, field, typedef, using |
| `cobol2idx` | .cbl/.cob/.cpy | regex | division, section, paragraph, data (01-66, 77, 78), program-id, fd, select, copy, declaratives |
| `cl2idx` | .cl/.clp/.clle | regex | pgm, endpgm, dcl, dclf, label, call, callprc, control commands, monmsg, include |
| `dds2idx` | .pf/.lf/.dspf/.prtf/.dds | regex (fixed-column aware) | record, field, key, select/omit, join, file keywords, REF/REFFLD follow, DSPF indicator/attr/const |
| `rpg2idx` | .rpg/.rpgle/.sqlrpgle | regex (fixed/free) | ctl-opt, dcl-f/s/c/ds/pi/pr/proc, begsr, /copy, F/D/P/C-spec, EXEC SQL, /IF |
| `rs2idx` | .rs | regex | mod, struct, enum, trait, impl, fn, const, type alias, macro_rules! |
| `go2idx` | .go | regex | package, type struct/interface, func (including receiver), const, var |
| `php2idx` | .php | regex | namespace, class, interface, trait, enum, function, method, const, property, define |
| `swift2idx` | .swift | regex | class, struct, enum, protocol, extension, func, init/deinit/subscript, var/let, case |
| `kt2idx` | .kt | regex | class, interface, object, enum class, data class, fun, val/var, init, companion, extension function |

All idx tools have zero external dependencies (stdlib only).
| `ppt2idx` | .pptx | `python-pptx` | slide title, body text, speaker notes |
| `excel2idx` | .xlsx/.xlsm | `openpyxl` | sheet names, dimensions, headers, cell data |
| `pdf2idx` | .pdf | `pdfplumber` | page list, text previews, page text content |
| `json2idx` | .json | `json` | key paths, array counts, structural summaries |
| `csv2idx` | .csv / .tsv | `csv` | header previews, row block ranges |
| `docx2idx` | .docx | `python-docx` | heading table of contents, paragraph sections |
| `html2idx` | .html / .xml | `beautifulsoup4` | headings (h1-h6), section structures, body text |
| `sql2idx` | .sql | regex | CREATE TABLE/VIEW/PROCEDURE, DDL/DML blocks |
| `log2idx` | .log / .txt | regex | timestamp blocks, error/warning events |

#### IBM i \*2idx residual (out of scope — no open implementation work)

`cl2idx` / `dds2idx` / `rpg2idx` implementation track is **complete**. Remaining items are intentional non-goals (see also `SPEC_CL2IDX_DDS2IDX.md` §5.9 / §10):

| Area | Residual | Notes |
|------|----------|-------|
| Shared | EBCDIC source | `read_index_source` encodings: utf-8-sig, utf-8, cp932, shift_jis, euc_jp only |
| Shared | `ibmi2idx` auto-dispatcher | **Do not add**; extension → tool via LLM + description |
| `dds2idx` | Multi-library / full object resolve | Same-workdir REF follow, depth 1 only |
| `dds2idx` | Full DSPATR bit-combo semantics | Keep arg strings on index labels |
| `dds2idx` | PRTF coordinate rendering | Index only, no print layout engine |
| `dds2idx` | ICF / special device / binary source | Out of scope |
| `rpg2idx` | Full fixed-column dialect variants | Common F/D/P/C/H/I/O paths only |
| `rpg2idx` | Embedded SQL deep semantics | Index `EXEC SQL`; no full SQL meaning expansion |
| `rpg2idx` | `/IF` expression evaluation | Detect/index conditional-compile lines only |

Regression: `tests/test_cl2idx_tool.py`, `tests/test_dds2idx_tool.py`, `tests/test_rpg2idx_tool.py`.

______________________________________________________________________

## 8. プロジェクト全体スキャン (code_map 2026-06-19)

### 8.1 アーキテクチャ図

```mermaid
flowchart TD
    subgraph EntryPoints["エントリポイント"]
        CLI["cli.py<br/>stdin_loop / main"]
        GUI["scheckgui.py<br/>PySide6 MainWindow"]
        WEB["web.py<br/>FastAPI + WebSocket"]
        A2A["a2a/server.py<br/>A2A Protocol Server"]
    end

    subgraph Core["コアエンジン"]
        direction TB
        LLM["uagent_llm.py<br/>run_llm_rounds"]
        CMD["util_tools.py<br/>handle_command"]
        CORE["core.py<br/>system_prompt / messages<br/>sanitize / shrink"]
        I18N["i18n.py<br/>gettext 翻訳"]
        PROF["profile_manager.py<br/>長期記憶 / profiling"]
        STARTUP["cli_startup.py<br/>起動時ツール選択"]
        SETUP["setup_cli.py<br/>セットアップウィザード"]
        ENV["runtime/runtime_env.py<br/>環境変数管理"]
        WORKDIR["runtime/runtime_workdir.py<br/>作業ディレクトリ"]
    end

    subgraph Providers["LLMプロバイダ"]
        CLAUDE["llm_claude.py<br/>Anthropic"]
        GEMINI["llm_gemini.py<br/>Google"]
        DS["llm_deepseek.py<br/>DeepSeek"]
        OAI["llm_openai_responses.py<br/>OpenAI Responses API"]
        OR["llm_openrouter.py<br/>OpenRouter"]
        OLLAMA["llm_ollama.py<br/>Ollama (local)"]
        ZAI["llm_zai.py<br/>ZAI (iai)"]
        BR["llm_bedrock_responses.py<br/>AWS Bedrock"]
    end

    subgraph Tools["ツール (200+)"]
        direction TB
        TOOL_DISCOVERY["TOOL_SPEC / tool_level<br/>ツールを個別に発見・ロード"]
    end

    subgraph Subsystems["サブシステム"]
        SCHED["scheduler/<br/>タイマー/定期実行"]
        A2A_PROTO["a2a/<br/>A2A Protocol (server/client)"]
        WS["ws_server.py<br/>WebSocket Server"]
        SECRET["PyPI dependency: uag-envsec<br/>.env.sec 暗号化"]
        UTILS["utils/<br/>paths, scan_filters"]
    end

    subgraph Extras["付属"]
        VSCODE["vscode-extension/<br/>TypeScript 拡張"]
        SCRIPTS["scripts/<br/>i18n ツール, locale 管理"]
        TESTS["tests/<br/>pytest (120+ テスト)"]
        DOCS["docs/<br/>ユーザーマニュアル"]
    end

    CLI --> Core
    GUI --> Core
    WEB --> Core
    A2A --> Core

    Core --> Providers
    Core --> Tools

    Core --> Subsystems
    Core --> Extras
```

### 8.2 ディレクトリ構成

| パス | 説明 | 概算ファイル数 |
|---|---|---|
| `src/uagent/` | メインパッケージ | 25 |
| `src/uagent/providers/` | LLMプロバイダ実装 | 16 |
| `src/uagent/tools/` | ツール実装 | 147 |
| `src/uagent/a2a/` | A2Aプロトコル | 7 |
| `src/uagent/runtime/` | ランタイム (env/workdir/memory/banner) | 6 |
| `src/uagent/scheduler/` | スケジューラー | 4 |
| `src/uagent/utils/` | ユーティリティ | 3 |
| `uag-envsec` (PyPI) | .env.sec 暗号化ライブラリ／CLI | 外部依存 |
| `scripts/` | ビルド/管理スクリプト | 7 |
| `tests/` | テスト | 30+ |
| `vscode-extension/` | VSCode拡張 (TypeScript) | 5 |
| `skills/` | エージェントスキル | 1 |

**総ファイル数: 354**

### 8.3 主要データフロー

```
ユーザー入力
  → エントリポイント (CLI/GUI/Web/A2A)
    → cli_startup / runtime_init (環境・workdir初期化)
      → run_llm_rounds (uagent_llm.py)
        → _build_call_messages (メッセージ構築)
        → プロバイダ別ラウンド関数 (claude/gemini/deepseek/openai_responses...)
          → LLM API 呼び出し
          → レスポンス解析 (テキスト or tool_calls)
        → tool_calls がある場合:
          → _execute_tool_calls (llm_flow_helpers.py)
          → ツール実行 → 結果を次のラウンドへ
        → ツールがない場合:
          → 最終応答をユーザーへ表示
```

### 8.4 ツール一覧 (ジャンル別)

**basic**
browser_playwright, fetch_url, search_web, human_ask, calculator, get_geoip,
wttrin, get_current_time, get_env, db_query, generate_qr_code, date_calc,
zipcode_check, file_type, system_specs, list_windows_titles, change_workdir,
get_workdir, add/get_long_memory, tool_catalog, generate_prompt,
stat_test

**file**
create_file, read_file, replace_in_file, delete_files, search_files, file_grep,
file_hash, file_exists, list_dir, rename_path, binary_edit, zip_ops, disc_image_ops,
markitdown

**exec**
cmd_exec, cmd_exec_json, python_exec, python_compile, bash_exec, pwsh_exec,
spawn_process

`disc_image_ops` uses `pycdlib>=1.21.0` for general ISO9660/Joliet/Rock Ridge/UDF
inspection and extraction, and `xverter>=1.5.0` for CHD info/verify/conversion.
Both dependencies are lazy-installed through the shared
`UAGENT_AUTO_INSTALL=allow|prompt|off` policy when absent. ISO-to-CHD and
CHD-to-ISO conversion follows xverter's supported image formats; unsupported CHD
shapes fail explicitly rather than silently falling back to an unrelated converter.

`markitdown` converts local workdir files to Markdown. It lazily installs
`markitdown[all]` on first use through the shared `UAGENT_AUTO_INSTALL` policy,
keeps plugins and URL fetching disabled, and caps input size. Use the dedicated
Office conversion tools when their richer Excel/PowerPoint-specific options are
needed.

`stat_test` compares groups, describes columns and computes correlations with scipy.
It reads the same `data` as `forecast` (a CSV path or DataFrame JSON). numpy, pandas
and scipy are installed on first use through the shared `UAGENT_AUTO_INSTALL` policy.
`method=auto` chooses from the shape of the data, never from the p-value of a
normality test: Welch's test for numbers, chi-square for categories, and the paired
t-test when `pair_column` is given. Skew, outliers and unequal variances change only
`recommended_method` and `warnings`, so the reported test is always the one named in
`method`. With three or more groups the pairs are compared too, and their p-values
are corrected (`holm` by default). The confidence intervals stay two-sided when the
test is one-sided. The entries in `warnings` have a stable `code`.

`pdf_export` renders a conversation as an A4 PDF through Chromium. The page is built
in `tools/pdf_export_html.py`. The default layout is meant for reading: assistant
Markdown is formatted (`markdown-it-py`, lazily installed; plain text when absent),
system prompts are left out, and tool arguments and results are shortened. `full=true`
outputs every message verbatim. Tool arguments are secret-masked in both layouts;
message text and tool results are not. `max_messages` keeps the newest N messages of
the chosen layout (default 500, `0` for all). `:sessions pdf` and `:logs pdf` take the
same choices as `--max N|all` and `--full`, parsed in `util_pdf_export.py`. Logged
HTML stays escaped and images are not rendered, so opening a log fetches nothing.

**devel**
code_map, lint_format, run_tests, git_ops, system_reload

- 言語別索引: py2idx, ts2idx, go2idx, rs2idx, cs2idx, cpp2idx, jv2idx, kt2idx,
  php2idx, dart2idx, swift2idx, cobol2idx, cl2idx, dds2idx, rpg2idx, md2idx

**external (外部サービス連携)**
bluesky, discord_channel, gmail_read/send, teams_webhook, mcp_servers,
mcp_tools_list, handle_mcp_v2, a2a_send/poll/servers, secrets

**iot (IoT/産業機器)**
BACnet (read/write/scan/cov_subscribe/unsubscribe)
DALI (read/write/scan)
ECHONET Lite (scan/control/monitor/subscribe/property系/object_list/node_status)
Modbus (read/write/scan/monitor)
OPC UA (read/write/scan/browse/subscribe/unsubscribe)
MQTT (publish/subscribe/unsubscribe)
Matter (controller/bridge/device_status/endpoint/cluster/control/subscribe/unsubscribe/history/cache)
SwitchBot BLE (scan/status/control)
SwitchBot Cloud (list/status/control/batch)
UPnP (scan/device_info/igd_control)
USB Camera

**media**
generate_image, img2img, preprocess_image, analyze_image
(OpenAI/Gemini/DeepSeek/Ollama/ZAI), screenshot, audio_speech, audio_transcribe

**office**
excel_ops, recalc_excel, read_pptx_pdf, document_extract, exstruct,
parse_eml, pdf_export, translate_text

**index (ファイル索引)**
py2idx, ts2idx, go2idx, rs2idx, cs2idx, cpp2idx, jv2idx, kt2idx,
php2idx, dart2idx, swift2idx, cobol2idx, cl2idx, dds2idx, rpg2idx, md2idx

**その他**
batch_state, image_session, index_files, semantic_search_files

### 8.5 コードオントロジー (JSON-LD)

code_map の `format="ontology"` で生成したプロジェクト全体のオントロジー:

- [repository-ontology.jsonld](../../../docs/repository-ontology.jsonld) (JSON-LD形式, project_only=true)

生成コマンド:

```
code_map(path=".", format="ontology", project_only=true, include_symbols=true, include_relations=true)
```

ノードタイプ: SourceFile / Function / Class / Interface / Struct / Enum / Symbol / ImportRelation / Project / ScanStats

#### プロジェクト構造図 (Mermaid)

code_mapの `format="mermaid"` で生成した現在のプロジェクト構造図:

- MMD ファイル: [code_map_20260920_105019_150369.mmd](../../../docs/code_map_20260920_105019_150369.mmd)

## Realtime Voice Architecture

- Supports OpenAI Realtime, xAI Grok Voice API, and Google Gemini Multimodal Live API (`gemini-3.1-flash-live-preview`).
- Azure OpenAI Realtime uses the same module. Amazon Nova Sonic runs in `src/uagent/realtime_bedrock.py`, where `_realtime_region()` resolves the region from `UAGENT_BEDROCK_REALTIME_REGION` first.
- Kept strictly isolated in `src/uagent/realtime.py` to prevent side effects on standard text execution flows.

## Maintenance Notes (util_tools split and tests)

- `util_tools.py` is now a facade and command-dispatch hub. Implementations are split into `util_common.py`, `util_image.py`, `util_mode.py`, `util_help.py`, `util_message.py`, `util_model.py`, `util_cmd_files.py`, `util_cmd_auto.py`, and `util_cmd_session.py`.
- Claude 4.6+ uses `thinking.type=adaptive` and `output_config.effort` according to the Anthropic API. Model effort support is obtained from `llmcapa` whenever available.
- Run the test suite in both languages:
  - `UAGENT_LANG=en python -m pytest -q`
  - `UAGENT_LANG=ja python -m pytest -q`
- `tests/__init__.py` is present so Matter tests can import shared fixtures reliably.

Auto-pilot Jev review sends `goal_satisfied` and `material_work_remaining` boolean
questions together (native `noul`), deriving COMPLETE only from true/false.
Its masked state excludes execution budgets and call IDs and contains goal,
latest answer and bounded tool/prior-assistant evidence for cumulative completion.
Laya's choice/order guard and LLM fallback
remain unchanged. See `docs/design/AUTO_PILOT_DECISION_PROVIDER_DESIGN.md`.

The shared startup banner displays the resolved Decision Provider and model
immediately after the workdir line. It honors the already resolved CLI/environment
provider selection and provider-specific `UAGENT_DECISION_*_DEPNAME` overrides;
blank model values use the adapter defaults. Disabled review displays `none` with
model `-`. Rendering this line does not initialize adapters, require credentials,
connect to remote APIs, or load Laya models.

Process workers inherit the resolved decision-provider selection (including CLI
overrides and provider defaults). During an active process turn, room reconnects
use live display messages; after completion they use the returned LLM history.

Reasoning visibility is explicitly transferred to spawned turns. When a child
exits without a final snapshot, reconnects continue to use live display messages
until a successful turn or explicit history replacement supersedes the stale
history. The active-worker flag is still cleared to release room admission.

## Sandbox tool-routing status (Remote Web / A2A MXC)

`runtime/execution_broker.py` defines execution classes, trusted scope contracts,
and the Remote minimum isolation setting. The common `tools.run_tool()`
dispatcher consults it before a Host runner can be invoked. Remote Web defaults
to `--sandbox auto` (MXC ProcessContainer). MXC is opt-in for A2A: by default its
tools run on the host. When a sandbox mode is selected, a tool-enabled A2A server
initializes the already-installed MXC backend at startup and binds each task to a
server-created scope (see [the default policy](../../../docs/REMOTE_MXC_DEFAULT.md)). The default Web identity mode is `browser`: an opaque signed HttpOnly cookie
provides a separate anonymous guest principal/private Project per browser
profile. It is not human authentication; OIDC or a secured identity adapter is
required for identified users. Exact `127.0.0.1` bind with `browser` (default)
or explicit `local` identity remains trusted local Web with Sandbox off. The
browser cookie is history separation, not authentication between hostile local
users. Other Web binds are Remote regardless of the connecting client's address
or headers and use the MXC baseline by default. Missing backend/capabilities fail closed; there is no Host fallback or
non-interactive dependency installation. `--no-use-tool` / `UAGENT_USE_TOOL=off`
keeps A2A tool-less without initializing MXC.

The default MXC ProcessContainer tier is a process/container boundary, not a VM
and not proof that Enterprise E0 acceptance is complete. Set
`UAGENT_REMOTE_SANDBOX_MIN_ISOLATION=vm` when VM-level isolation is required;
the current backend fails closed for that request. Remote Web worker children
receive profile, Sandbox setting, Room identity and trusted authorization data
from a server-internal payload, not request fields. Web scopes are revalidated
against current Room/Project authorization; A2A scopes are task-local and are
closed at task completion. Remote tool declarations remain the static MXC
allowlist. A fixed `get_current_time` operation uses the narrow broker, not a
generic Host runner. Remote and sandbox-enabled hook execution is denied before
command, HTTP, MCP, prompt, or agent hook dispatch. Web plugin activation is
skipped for Remote deployments, and parallel eligibility checks do not import
plugins for Remote calls. The Web `human_ask` UI path independently revalidates
its Room/Principal authorization and Policy revision before returning a reply.

Web command input is separately fail-closed at both the WebSocket `command`
event and `POST /api/command` entry points. Remote Web allows only reasoning /
verbosity mode commands; help is denied because its catalog may import Host
plugins. Filesystem, credential, skills, dynamic, and unclassified commands are
denied before `handle_command()` or a plugin command handler can run. General
Sandboxed tools use the static MXC catalog, while explicit Sandbox-off Remote
Web denies tool execution. Legacy command behavior is retained only for
`local_trusted` Web with Sandbox off. Empty human-confirmation retries reuse
the original private IPC event so the initiating principal and Job binding
survive re-display.

Computer Use (including provider-native declarations, local handler calls, and
explicit navigation) is available only to trusted local CLI/GUI/Web execution
with Sandbox off. It is hidden from model tool definitions and rejected at the
execution boundary for Remote ingress or whenever Sandbox is enabled. No host
Browser/Desktop action is redirected into an unverified Sandbox backend.

Only explicitly fixed broker operations may execute without a sandbox. Do not
expose a localhost Web server through a proxy, port forward, or SSH tunnel while
relying on local-only behavior.

The PR 1 Mock tests verify routing contracts, not OS isolation. The trusted-local
MXC backend supports Windows x64 ProcessContainer and Linux x86_64 Bubblewrap
with a verified systemd/cgroup-v2 scope; neither is VM isolation or proof of
Remote E0 acceptance. While Sandbox is enabled, startup must not activate project
plugins or load host tools with `--enable-tool`. Scheduled
CLI/GUI runs validate required tools against the static sandbox allowlist and
never load Host tools while sandboxed. Windows workspace quota scanning includes
NTFS alternate data streams; Linux uses the host cgroup for aggregate memory,
task and CPU limits. If quota/resource verification fails, execution fails
closed. Windows requests forbid MXC host-DACL mutation; Node/runtime overrides
are accepted only from process-startup environment, never project dotenv, and
sandboxed realtime is refused. Local Web Room scopes
include a server-process nonce so concurrent `uagw` processes cannot share or
clear one another's workspaces for the same room. See [the Sandbox
design](../../../docs/design/UAG_SANDBOX_SESSION_DESIGN.md) and [the staged
implementation handoff](../../../docs/plans/UAG_SANDBOX_IMPLEMENTATION_HANDOFF.md).

### Tools available in MXC Sandbox

The static MXC catalog provides workspace-only file listing/search/grep/hash/count, create/read/replace/diff/rename/delete, ZIP create/list/view/extract, structured JSON/CSV/XML/TOML/YAML inspection, read-only SQLite queries, Python AST inspection, EML/document text extraction (PDF, DOCX, PPTX, XLSX, ODT, RTF), file-type detection, safe arithmetic, redacted credential-pattern scanning, bounded binary edits, optional local image transforms/QR generation, and offline Git operations confined to a repository inside the workspace. Git mutations require confirmation; remote/network subcommands are not exposed, and Git works only if its executable is already installed in MXC. On Linux and macOS the system Git (/usr/bin) qualifies as-is. On Windows the sandbox PATH and read-only mounts cover only System32 and the Python directories, so the host side detects a Git for Windows install (the UAGENT_MXC_GIT override, the pre-dotenv startup PATH, then the fixed Program Files / per-user Programs roots) and the adapter mounts that install read-only with its `cmd` directory added to the sandbox PATH; without a detected install, `git_ops` reports Git as unavailable. The catalog also includes host tools ported into the worker, which run inside the isolation boundary with the same argument/output contracts: `get_weather_wttr` (wttr.in with an Open-Meteo fallback), `reverse_geocode` (Nominatim), `zipcode_check` (jpzip CDN), and a bounded generic `http_request`, all read-only or caller-parameterized network access without credentials; pure-compute `get_current_time`, `geodesic_distance`, `date_calc`, and `quantities`; workspace-confined `apply_patch` (unified diffs), `preprocess_image`, `svg_to_image`, `mermaid_render`, `mmd_to_svg`, `path_alias`, `url_alias`, and `generate_prompt`. Ported tools that need an optional package (Pint, CairoSVG, mermaidx, resvg_py, python-dateutil, holidays, qrcode) use it when it is already importable; on first use the worker installs it with pip --target into the workspace-local `.uag/site-packages` directory (the Python environment itself is mounted read-only), and returns a clear error only when installation fails. Alias state for `path_alias`/`url_alias` is stored per workspace under `.uag/` in the workspace, and `@A{...}` / `@B{...}` tokens in sandbox-routed calls are expanded by the worker against that store: the host dispatcher skips its own alias resolution for sandbox-routed calls, since the host store sits outside the isolation boundary. The sandbox `apply_patch` mirrors the host defaults (an omitted `dry_run` is a preview, `strip` defaults to 0 after git `a/`/`b/` prefix normalization). Host tools that are not ported stay unavailable in Sandbox mode because they would execute on the host outside the isolation boundary. Optional format/image support is available only when the required library is already present in the sandbox; no dependency is installed dynamically. Archive extraction rejects traversal and links and enforces file/size limits; SQLite is opened read-only; image and document processing is size-bounded. All paths are relative to the isolated workspace. These tools do not access the host filesystem, devices, host credentials, browser, or desktop. Outbound network access is available to code running inside MXC, but Git remote subcommands are not yet exposed by `git_ops`; access to host-only services and other sessions remains restricted. Operations requiring host resources remain unavailable in Sandbox unless separately implemented through a narrow broker.

## Independent Web host boundary

The migration plan and dependency inventory are in
[`docs/design/UAG_WEB_MIGRATION.ja.md`](../../../docs/design/UAG_WEB_MIGRATION.ja.md).
Web installs its masked tool-description sink through `ToolCallbacks.tool_trace`
and registers its room-owned Job resolver with
`runtime.sub_agent_job_access.register_web_job_runtime_resolver`.
The common runtime must not import Web host modules. Authentication and foreground
Job gates remain in UAG; room/session ownership checks remain in the host adapter.

### Standard OTel user attributes

With OTel enabled, canonical `invoke_agent` spans include `user.id` for an
authenticated turn and `user.name` when a verified login name is available.
CLI/GUI use the local OS account (`local:<hostname>:<username>` for `user.id`).
Web/A2A never substitute the server OS account for a remote user. OIDC uses the
verified `preferred_username` claim; enterprise verifiers may supply `username`.
Anonymous guests omit both fields. Existing pseudonymous-correlation mode omits
raw user attributes. No additional Admin setting or content-capture flag is
required for user attributes. Values are bounded to 512 characters, reject control
characters, and do not become metric labels or authorization inputs.

Image-generation telemetry and reviewed content projection are documented in
`DEVELOP_OBSERVABILITY.md` under "Tool and image-generation telemetry".
