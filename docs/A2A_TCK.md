# Running the A2A TCK against uag

The official A2A Technology Compatibility Kit
([a2aproject/a2a-tck](https://github.com/a2aproject/a2a-tck)) checks the A2A
server against the specification. This page records how to run it against
`uaga` (HTTP+JSON binding) and what to expect.

## Scripted scenarios: `--tck-scenarios`

Some TCK tests expect the system under test to follow a script selected by the
message's `messageId` prefix (defined in the TCK's `scenarios/*.feature`): for
example `tck-artifact-data` must complete with the data artifact
`{"key": "value", "count": 42}`, and `tck-message-response` must answer with a
Message instead of a Task. A real agent answers with model output, so these
tests fail unless the server runs with `--tck-scenarios`.

With the flag, messages whose `messageId` starts with a scripted prefix are
answered from the script without calling the model; all other messages run
normally. The prefixes are listed in `src/uagent/a2a/tck_scenarios.py`.
`tck-input-required` leaves the task waiting for input, as a model's
`human_ask` does; a later message on the task follows its own prefix
(`tck-complete-task` completes it). `tck-reject-task` is not scripted,
because the server has no rejected task state; those messages run
normally.

**Never enable `--tck-scenarios` on a server used by real users**: anyone who
can send a message could make it return the scripted payloads. The server
prints a warning at start-up when the flag is on.

## Harness

The TCK (5e6f37c) has no way to send a bearer token, and `uaga` requires one.
The runs so far put a small local proxy in front of the server that adds the
`Authorization` header, and pointed the card's interface URL at the proxy:

```bash
pip install -e ".[core,providers,tools,development,platform,web,test]"
UAGENT_A2A_TOKEN=<test token> \
UAGENT_A2A_PUBLIC_BASE_URL=http://127.0.0.1:8766 \
  python -m uagent.a2a.server --tck-scenarios      # listens on 8765
# a proxy on 127.0.0.1:8766 adds "Authorization: Bearer <test token>"

# in the a2a-tck checkout (Python >= 3.15, uv); unset proxy variables first
./run_tck.py --sut-host http://127.0.0.1:8766 --transport http_json --level must
./run_tck.py --sut-host http://127.0.0.1:8766 --transport http_json --level should
```

Tests that are not scripted still call the model, so configure a provider. A
local OpenAI-compatible stub that answers instantly is enough.

## Results so far

HTTP+JSON binding, TCK 5e6f37c, tracked in awaku7/agent-requests #1 and
#4–#7:

| Run | uag | `must` passed / failed | `should` passed / failed | `may` passed / failed |
|---|---|---|---|---|
| #1 | before the conformance fixes | 44 / 20 | 1 / 5 | — |
| #5 | fixes up to #704 | 60 / 5 | 6 / 0 | — |
| #6 | #706, `--tck-scenarios` | 65 / 0 | 6 / 0 | 2 / 0 |
| #7 | #707 (input-required) | 72 / 0 | 10 / 0 | 3 / 0 |

- #5 → #6: the 5 failures were the scripted scenarios DM-ART-001 (4) and
  DM-MSG-001, which need `--tck-scenarios`.
- #6 → #7: 12 tests that need an input-required task were skipped before the
  state existed: multi-stream, history length and content, cancel,
  multi-turn and subscribe lifecycle. All of them now pass. #7 also checked
  that an existing task database gains the `history` column at start-up.
- The remaining skips are the tests for the gRPC and JSON-RPC transports,
  which `uaga` does not serve.
- `must` takes about 43 s, of which the three multi-stream tests take about
  10 s each (the TCK's own stream wait).
