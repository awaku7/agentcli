# Enterprise Policy Engine

uag can apply organization-level rules to tools, providers, credentials, MCP servers, networks, skills, and plugins.

## Unified policy model

The public policy entry point is `UnifiedPolicy`. It combines the process permission level, the existing side-effect policy, and the enterprise YAML rules. Operators normally need to configure only `UAGENT_POLICY_FILE`; `UAGENT_POLICY_LEVEL` is an optional development-time restriction.

```text
UAGENT_POLICY_LEVEL=read_only
```

Available levels are `none`, `read_only`, `propose_only`, `write`, and `admin`. A stricter runtime permission cannot be relaxed by YAML. Enterprise `deny` rules always win, while `confirm` rules require the normal confirmation callback.

## Enable a policy

Set `UAGENT_POLICY_FILE` to a JSON or YAML policy file:

```text
UAGENT_POLICY_FILE=/path/to/uagent-policy.yaml
```

The file is loaded at startup. A file set in `UAGENT_POLICY_FILE` must exist, and uag never creates it. If it is missing, uag still starts and shows a warning, but tool calls are refused and plugins are not activated. Tool calls work again as soon as the file is restored; restart uag to activate the plugins. To run without rules, create the file with the content `{}`. Use an absolute path, because a relative one is resolved from the current directory.

Without `UAGENT_POLICY_FILE`, uag uses `enterprise-policy.yaml` in its state directory (`~/.uag` by default) if it exists. Without that file there are no rules, and everything is allowed. uag never creates it, so create it yourself to add rules. When the file appears or changes, uag reads it automatically before the next policy evaluation.

If a file that contained rules disappears while uag is running, tool calls are refused until the file is restored, so a deleted file cannot silently turn every rule off. To remove all rules on purpose, set the file content to `{}`. At the default location this protection lasts for the running process: a uag started while the file is missing has no rules until the file is back. Set `UAGENT_POLICY_FILE` where the rules must hold.

If the file cannot be read or contains an error, tool calls and the credentials checked against this policy are refused until it is fixed.

## Example

```yaml
tools:
  shell:
    action: deny
  delete_file:
    action: confirm

providers:
  openai:
    action: allow

credentials:
  provider/openai:
    action: deny

mcp_servers:
  https://trusted.example.com:
    action: allow
  https://untrusted.example.com:
    action: deny

# Per-function MCP gate: key is "server_name:tool_name" as dispatched by
# handle_mcp_v2. Unlisted MCP functions stay allow.
mcp_tools:
  physical_vision:arm_sort:
    action: confirm
  physical_vision:erase:
    action: deny

network:
  default: deny
  allowlist:
    - trusted.example.com

skills:
  unsafe-skill:
    action: deny

plugins:
  untrusted-plugin:
    action: deny

roles:
  viewer:
    tools:
      delete_file:
        action: deny
```

### Provider API keys

`provider/<name>` refuses the API key of an LLM provider, from the credential store or an environment variable. uag still starts and shows a warning; each LLM call is refused until the policy allows the key, and no restart is needed after that. Embeddings and translation that would use the key are turned off. A provider that works without a key, such as a local server or a cloud login, is not affected.

If several names share one environment variable, such as `grok` and `xai`, denying one refuses that variable for all of them. A client that already exists keeps its key, so restart uag after adding a denial. Keys set for one feature, such as `UAGENT_TRANSLATE_API_KEY`, `UAGENT_DECISION_API_KEY`, or `UAGENT_SUB_AGENT_API_KEY`, are refused as well when that feature uses the denied provider.

Supported actions are:

- `allow`: permit the operation
- `deny`: reject the operation
- `confirm`: require the normal user confirmation flow

## Roles

Set `UAGENT_ROLE` to apply a role-specific Tool policy. A role override takes precedence over the global Tool rule.

```text
UAGENT_ROLE=viewer
```

The policy engine records structured events such as `policy.denied` and `policy.confirmation_required`. Secret values are never included in these events.

## Scope and limitations

The policy is enforced at Tool dispatch, Credential resolution, MCP connection, and plugin startup boundaries. Unknown policy actions are rejected. Network and MCP allowlists use scheme, hostname-boundary, port, and path-boundary matching; MCP configurations containing allow actions deny unregistered endpoints.

See also:

- [Implementation roadmap](plans/IMPLEMENTATION_ROADMAP.md)
- [Historical improvement priority](archive/IMPROVEMENT_PRIORITY.md)
- [Architecture](ARCHITECTURE.md)
