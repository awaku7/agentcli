# AG-UI event fixtures

`run-events.jsonl` is a recorded AG-UI event stream: one JSON object
per line, in sequence order (each event's `metadata.seq`, mirrored by
the SSE `id:` line on the wire). Event objects follow the AG-UI 1.0
closed schemas: `threadId` / `runId` appear only on the run lifecycle
events that define them, and tool arguments travel as a
`TOOL_CALL_ARGS` JSON delta. It was captured from a real run of the
scenario in `tests/test_a2a_agui.py` (a fake turn driving the real
translation seams: display-channel deltas, the tool event sink, and a
human_ask round trip answered over HTTP), streamed from
`POST /agui/run` on the A2A server with the AG-UI gate enabled.

The recording is a by-product for compatibility testing: the future
`uag-sdk` client tests replay this stream against the SDK's event
decoder to prove the client and the server agree on the wire shape.
The server-side test asserts the event sequence itself and does not
compare against this file, so regenerating it never breaks the test.
Timestamps, message ids, and the ask id differ on every recording;
the event types, field names, ordering, and the secret masking of
tool arguments are the contract being pinned.
