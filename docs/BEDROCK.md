# Amazon Bedrock Setup Guide

How to run UAG against Amazon Bedrock: which route to pick, how
authentication and region resolution work, and what to check when
something fails. The full variable list also lives in the Bedrock
section of [ENVIRONMENT.md](ENVIRONMENT.md) ([日本語版](BEDROCK.ja.md)).

Settings are environment variables. They are usually stored in the
`.env` file in the working directory, or in the encrypted `.env.sec`
store (see the envsec section of ENVIRONMENT.md). Plain environment
variables work too.

## The three routes

`UAGENT_PROVIDER=bedrock` has three routes, selected with
`UAGENT_BEDROCK_API`:

| Value | Route | Talks to |
| --- | --- | --- |
| unset, `converse` | Converse API (default) | AWS Bedrock through boto3 |
| `messages`, `anthropic`, `anthropic_messages` | InvokeModel Messages route | Bedrock's Claude models through the AnthropicBedrock SDK |
| `gateway`, `responses`, `openai`, `chat`, `chat_completions` | OpenAI-compatible gateway route | Any OpenAI-compatible endpoint (a proxy or gateway in front of Bedrock) |

An unknown value falls back to the Converse route, and startup prints
a warning naming the value it did not recognize.

Most users want the default Converse route. Pick the Messages route
when you need server-side tool search with a Claude model (the
Converse API has none). Pick the gateway route when your Bedrock
access goes through an OpenAI-compatible proxy or gateway.

The SDK each route needs is installed automatically on first use:
boto3 for the Converse route, `anthropic[bedrock]` for the Messages
route, and the OpenAI client for the gateway route.

## Quick start: Bedrock API key

The shortest path. A Bedrock API key is a bearer token issued in the
AWS console; no AWS access keys are needed.

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_API_KEY=<your Bedrock API key>
set UAGENT_BEDROCK_REGION=us-west-2
```

(On POSIX shells, use `export` instead of `set`.)

`UAGENT_BEDROCK_DEPNAME` can stay unset; the default model is
`global.openai.gpt-6-luna`. Set it to pick another model:

```
set UAGENT_BEDROCK_DEPNAME=us.anthropic.claude-sonnet-4-20250514
```

You do not need to set `AWS_BEARER_TOKEN_BEDROCK` yourself. UAG hands
the key to its own boto3 session, and on the Converse route the key
wins over any AWS credentials that are also present.

## Quick start: AWS credential chain

Without `UAGENT_BEDROCK_API_KEY`, the Converse and Messages routes
sign requests with the standard AWS credential chain: environment
variables (`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`), the shared
config and credentials files (`~/.aws/config`, `~/.aws/credentials`),
the profile named by `UAGENT_BEDROCK_PROFILE`, `AWS_PROFILE` or
`AWS_DEFAULT_PROFILE`, SSO
sessions, and instance or task roles. Setting the chain up with
`aws configure` is enough; UAG reads the same files.

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_REGION=us-west-2
```

Only the region has to be resolvable at startup. If no region is
found anywhere, startup reports `UAGENT_BEDROCK_REGION` as missing.

## Quick start: Messages route

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_API=messages
set UAGENT_BEDROCK_DEPNAME=us.anthropic.claude-sonnet-4-20250514
set UAGENT_BEDROCK_REGION=us-west-2
```

Authentication works the same as on the Converse route: a configured
Bedrock API key is passed to the SDK and sent as a bearer token,
otherwise the AWS credential chain signs. `UAGENT_BEDROCK_BASE_URL`
does not apply on this route.

## Quick start: gateway route

The gateway route requires both the endpoint and its key:

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_API=gateway
set UAGENT_BEDROCK_BASE_URL=https://<gateway>/v1
set UAGENT_BEDROCK_API_KEY=<gateway API key>
```

No AWS region or AWS credentials are involved; UAG sends plain
HTTPS requests to the endpoint with that key. When the base URL
points at AWS's own bedrock-runtime host, a bare host is completed
with the `/openai/v1` path automatically, and a full request URL
copied from the AWS documentation is reduced to its base form. A base
URL that already carries an explicit path is kept as is, and any
other host (a proxy, a third-party gateway) is passed through
unchanged.

## Setup wizard

`uag setup` and `uag setup --cli` cover all three routes. The route
field sets `UAGENT_BEDROCK_API`. When it is left empty, setup writes
`gateway` if a base URL is given and `converse` otherwise. The gateway
route needs a base URL and an API key. The other routes need a region
unless AWS settings already supply one.

## Region

On the Converse and Messages routes the region is resolved in this
order:

1. `UAGENT_BEDROCK_REGION`
2. `AWS_REGION`
3. `AWS_DEFAULT_REGION`
4. The region of the active AWS profile (through boto3 when it is
   installed, otherwise read from the shared AWS config/credentials
   files directly)

The gateway route does not use a region.

## Endpoint override

`UAGENT_BEDROCK_BASE_URL` means different things per route:

- **Converse**: it becomes the bedrock-runtime endpoint, for VPC
  endpoints or proxies. A bare host works, and a full request URL
  (for example one ending in `/model/<id>/converse-stream`, copied
  from the AWS console) is reduced to the endpoint automatically, as
  is a trailing `/openai/v1` path.
- **Messages**: not used.
- **Gateway**: the OpenAI client's base URL, normalized as described
  in the gateway quick start above.

## What startup shows

For the Bedrock provider the startup banner prints the route and the
authentication in use, so you can confirm both before the first
request:

```
[INFO] LLM API mode = Bedrock Converse
[INFO] base_url = (not set)
[INFO] auth = API key (Bearer)
```

The mode line reads `Bedrock Messages API (InvokeModel)` on the
Messages route. The auth line reads `AWS credential chain (SigV4)`
when no API key is configured. On the gateway route the auth line
appears only when a key is configured.

## Prompt caching (Converse route)

Prompt caching is on by default on the Converse route. UAG places
cache points after the system text and the tool definitions, plus a
moving cache point at the end of the conversation. The stable cache
points use a one-hour TTL by default; set
`UAGENT_BEDROCK_CACHE_TTL=5m` to use Bedrock's five-minute default
instead. Set `UAGENT_BEDROCK_PROMPT_CACHE=off` (or `0`, `false`,
`no`) to turn prompt caching off.

When the model's llmcapa catalog entry carries a prompt-cache record,
the record governs: a model recorded as not supporting explicit cache
points on this route gets none (its automatic caching still applies),
and allowed TTL values clamp what UAG sends. For a model with no
record, UAG adapts from errors instead: if the one-hour TTL is
rejected, the request is retried at the default TTL; if cache points
are rejected outright, it is retried without them. What was learned
is remembered per model for the rest of the process, so later rounds
do not pay for the rejected request again; a restart relearns.

## Tool search

- **Converse route**: the Converse API has no server-side tool
  search, so tools are sent as a selected set of schemas. There is no
  setting that changes this; use the Messages route for server-side
  tool search.
- **Messages route**: server-side tool search is used when the
  model's llmcapa record documents it for the Messages API.
  `UAGENT_BEDROCK_TOOL_SEARCH` selects the search variant: `bm25` or
  `regex` (the recorded default is preferred otherwise, bm25 first).
  `off` (also `0`, `false`, `no`, `legacy`, `old`) disables native
  tool search. When the variable is unset, the shared
  `UAGENT_GPT54_TOOL_SEARCH` switch is the fallback.
- **Gateway route**: tool search on the Responses surface is
  client-executed, not server-side: UAG declares the search tool
  with `execution="client"` and fulfills each search locally.
  Bedrock's Responses endpoints do not offer hosted (server-side)
  search; use the Messages route if you need it. UAG enables
  client-executed search only with positive evidence on every side:
  the search mode is native (same switches as the Messages route),
  the model's record documents tool search on the Responses API
  with client execution, and the base URL is Bedrock's official
  endpoint (`bedrock-runtime.<region>.amazonaws.com` or
  `bedrock-mantle.<region>.api.aws`). When a proxy hides the
  official host, set `UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1` to state
  that the endpoint is the official one. Anything unproven stays
  off.

## IAM permissions

The AWS-native routes call the Converse API, which AWS authorizes as
regular InvokeModel actions. The identity behind your credentials
(the API key's principal, or the IAM user/role of the credential
chain) needs:

- `bedrock:InvokeModel` (one-shot calls)
- `bedrock:InvokeModelWithResponseStream` (streaming rounds)

There is no separate `bedrock:Converse` action. The model itself
must also be enabled for your account in the selected region (Bedrock
console, model access), which is separate from IAM.

## Embeddings

Semantic search can use a Bedrock-named embedding endpoint. With
`UAGENT_EMBEDDING_PROVIDER=bedrock`, all three of these are required,
and embeddings are plain OpenAI-compatible HTTP calls to
`<base URL>/embeddings` with the key as a bearer token:

- `UAGENT_BEDROCK_EMBEDDING_BASE_URL`
- `UAGENT_BEDROCK_EMBEDDING_API_KEY`
- `UAGENT_BEDROCK_EMBEDDING_DEPNAME`

## Realtime voice

The realtime voice path uses Amazon Nova Sonic through the optional
`aws_sdk_bedrock_runtime` package (install it separately; UAG reports
a clear error when it is missing). Unlike the other routes, realtime
voice does not use the AWS credential chain: it reads credentials
from environment variables only, so a shared profile, an SSO session,
or an instance/task role set up for the quick start above does not
carry over. Set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (and
`AWS_SESSION_TOKEN` as well when the credentials are temporary).
`uag realtime` stops with a message when either key is missing.

- `UAGENT_BEDROCK_REALTIME_DEPNAME` (optional, default:
  `amazon.nova-sonic-v1:0`)
- `UAGENT_BEDROCK_REALTIME_VOICE` (optional, default: `matthew`)

- `UAGENT_BEDROCK_REALTIME_REGION` (optional): region for realtime
  voice only. Use it when Nova Sonic is not available in the region of
  the chat model.

The realtime region is resolved in this order:
`UAGENT_BEDROCK_REALTIME_REGION`, `UAGENT_BEDROCK_REGION`,
`AWS_REGION`, `AWS_DEFAULT_REGION`, then `us-east-1`.

## Settings reference

| Setting | Routes | Required | Default |
| --- | --- | --- | --- |
| `UAGENT_BEDROCK_API` | all | no | `converse` |
| `UAGENT_BEDROCK_DEPNAME` | all | no | `global.openai.gpt-6-luna` |
| `UAGENT_BEDROCK_API_KEY` | all | gateway route only | none |
| `UAGENT_BEDROCK_REGION` | converse, messages, realtime | yes on converse and messages, unless a region resolves elsewhere | none |
| `UAGENT_BEDROCK_PROFILE` | converse, messages (without an API key) | no | the AWS default profile |
| `UAGENT_BEDROCK_BASE_URL` | converse, gateway | gateway route only | none |
| `UAGENT_BEDROCK_OFFICIAL_ENDPOINT` | gateway | no | off (detected from the host) |
| `UAGENT_BEDROCK_PROMPT_CACHE` | converse | no | on |
| `UAGENT_BEDROCK_CACHE_TTL` | converse | no | `1h` for the stable cache points |
| `UAGENT_BEDROCK_TOOL_SEARCH` | messages, gateway | no | follow the model's record |
| `UAGENT_BEDROCK_TEMPERATURE` | converse | no | not sent (falls back to `UAGENT_TEMPERATURE`) |
| `UAGENT_BEDROCK_EMBEDDING_BASE_URL` | embeddings | yes, with `UAGENT_EMBEDDING_PROVIDER=bedrock` | none |
| `UAGENT_BEDROCK_EMBEDDING_API_KEY` | embeddings | yes, same condition | none |
| `UAGENT_BEDROCK_EMBEDDING_DEPNAME` | embeddings | yes, same condition | none |
| `UAGENT_BEDROCK_REALTIME_DEPNAME` | realtime | no | `amazon.nova-sonic-v1:0` |
| `UAGENT_BEDROCK_REALTIME_VOICE` | realtime | no | `matthew` |
| `UAGENT_BEDROCK_REALTIME_REGION` | realtime | no | `UAGENT_BEDROCK_REGION`, the AWS variables, then `us-east-1` |

## Troubleshooting

- **Startup reports `UAGENT_BEDROCK_REGION` as missing** (Converse
  or Messages route): no region was found in `UAGENT_BEDROCK_REGION`,
  `AWS_REGION`, `AWS_DEFAULT_REGION`, or the active profile. Set one
  of them, or run `aws configure` so the profile carries a region.
- **Startup warns about an unknown `UAGENT_BEDROCK_API` value**: the
  value is not one of the documented ones, and the Converse route is
  used. Check for typos; the accepted values are in the route table
  above.
- **Authentication fails (AccessDenied, 403, signature errors)**:
  check the banner's `auth =` line first; it shows which credential
  UAG picked. With an API key configured, the key is used even when
  AWS credentials also exist. Without a key, the credential chain
  signs, so verify the chain itself (for example with
  `aws sts get-caller-identity`). Then check the IAM permissions
  above and that the model is enabled in the region.
- **Gateway route will not start**: both `UAGENT_BEDROCK_BASE_URL`
  and `UAGENT_BEDROCK_API_KEY` are required on this route.
- **Gateway route answers with empty replies**: the endpoint path is
  the usual cause. On AWS's official hosts a bare host is completed
  with `/openai/v1` automatically; behind your own proxy the base URL
  is passed through unchanged, so include the path your proxy
  expects.
- **Tool search does not engage**: on the Converse route it never
  does (see the tool search section). On the Messages and gateway
  routes it needs a model whose catalog record documents it, and the
  gateway route additionally needs the official endpoint (or
  `UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1`).
- **Prompt cache errors on a new model**: no action needed. UAG
  retries without the rejected TTL or without cache points and
  remembers the outcome for the rest of the process.
