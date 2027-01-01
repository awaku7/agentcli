# Web room concurrency

Start Web with a maximum of three simultaneously executing rooms:

```text
uagw --room-workers 3
```

Alternatively set `UAGENT_WEB_ROOM_WORKERS=3` in the Web server environment.
The command-line option takes precedence. The count must be a positive integer;
the default is 5. Set `--room-workers 1` to use the existing serial implementation.

With a count of 3, A, B and C may execute together. D reports `QUEUED` until a
slot becomes available. Each room still runs only one turn at a time. A message
sent during a turn joins it at its next step, or runs as the next turn (see
"Messages during a turn" below). Stop targets only that room's running
child, and confirmation responses are forwarded only to that child. A queued
room's Stop button remains disabled.

## Isolation

For counts greater than 1, the server runs each foreground turn in an isolated
Python process. The child runs the existing Web worker and normal foreground
tools when Sandbox is off. Process cwd, core state, tool callbacks, providers and
interrupt flags are separate. On the non-Sandbox path the child is a pooled
worker bound to one room across its turns (see below), so interpreter startup,
imports and catalog loading are paid once per room instead of once per turn;
Sandbox turns keep one fresh child per turn. The parent owns authenticated connections and
relays streaming, messages, status, images and confirmations over a private
local pipe. For Sandbox-enabled Web (including Remote Web by default), a separate
size-bounded JSON pipe carries only allowlisted Sandbox tool requests. The
parent revalidates the bound Room scope and current authorization, then invokes
its own MXC session manager. Host tool runners are not exposed to the spawned
Sandbox worker.

Different Sandbox-enabled Rooms may execute concurrently, up to the MXC
manager's four live-worker capacity. Each Room remains single-turn-at-a-time and
retains its isolated workspace across turns. When all worker slots are occupied,
the least-recently-used idle Web Room worker is parked; its MXC process closes but
its workspace remains leased to that Room and is resumed on its next tool call.
In-flight sessions are never evicted, and revoking a Room scope removes its
parked workspace. A Stop request reaches the Room's child immediately, but an
already-running parent-side MXC call is bounded by its tool deadline rather than
being forcibly cancelled by the child.

History, Responses continuation, tool context, agent state and dynamically loaded
tool names are returned to the originating room. SQLite writes use the room's
existing session ID without creating empty startup sessions. Parent tool setting
changes override the remembered child tool list for the next turn. JSONL files
have separate room/process names to avoid interleaved logs. Shared files selected
by multiple rooms remain shared; process isolation does not merge file edits.

History/working-directory commands are serialized with that room's worker so a
returned child snapshot cannot overwrite a command issued during its turn.
Connect-time history initialization runs in a bootstrap-only child before the
room accepts user turns. This keeps loading project instructions (including
AGENTS.md) ahead of the first user message without changing the server cwd while
other rooms execute. The bootstrap child returns initialized history to the room
and exits without running an LLM turn; ordinary foreground turns continue to use
one child process each.

## Messages during a turn

The server process keeps the messages that a room has received and not used yet
(`web_impl/pending_messages.py`) and shows them above the input area. The child
that runs the turn gets a message over its pipe and adds it after the results of
the current tool calls. It reports each message as taken or returned.

- Only the person who started the turn can add to it. In local use this applies
  to everyone who has the room open. Another person's message runs as a turn of
  its own, with that person's identity and access checked again.
- A message with an attachment, and one sent after a message that waits for its
  own turn, does not join.
- Messages that the turn did not take run one after the other when it has ended,
  also after Stop. The sender can take a message back or keep it from joining.
- A room keeps at most 20 waiting messages; further ones are rejected.

## Current limits and verification

Sandbox children last for one foreground turn. Process-local tool resources (for example
a browser or MCP connection) are recreated on the next turn; serialized history
and supported continuation state are retained. Background Sub-Agent Jobs are
unavailable inside these children because their runtime cannot outlive the
foreground process. Explicit one-worker mode (`--room-workers 1`) retains existing background Job
behavior. This mode does not change the CLI, GUI or A2A hosts.

Non-Sandbox turns instead run on a pooled worker: the pool keeps
`UAGENT_WEB_WARM_WORKERS` pre-warmed children (default 1; 0 disables pooling
and restores one child per turn). Pre-warming loads the tool plugins and
builds (then discards) a provider client, so a room's first turn does not
pay those one-time costs. The tool load is skipped where it would differ
from the first turn's: for execution profiles other than local_trusted and
on a Sandbox server (Host plugins never load in a spare worker) and when
external-tool directories are relative (discovery
then waits for the room's project directory at turn start). A claimed worker stays bound to its room —
never to a second room — until the room is retired, the turn's settings
fingerprint (execution profile, Sandbox flag, decision provider) changes, the
worker fails, or it has served 200 turns; it is then terminated and replaced.
Within a room, process-local tool resources and the open session store may
therefore persist across that room's turns, matching the CLI's one-process
session behaviour; the store is re-attached whenever the room, session or
store path changes. At most `UAGENT_WEB_WARM_WORKERS` + room-workers rooms
retain a worker at once; binding one more room evicts the least recently
used idle worker (a room that loses its worker keeps its history and simply
claims a worker again on its next turn).

Offline tests run the real spawn/IPC/worker path with a fake provider and actual
`python_exec` file operations. They verify concurrent rooms, capacity overflow,
per-room cwd/session/Responses state, Stop routing, separate confirmations,
duplicate rejection and crash cleanup. Real provider, plugin and multi-turn
browser/MCP verification still needs live testing.

On server shutdown, running children receive a cooperative Stop request. After
a bounded grace period, remaining foreground children are terminated; queued
turns are not started. Existing history and memory databases are retained.
