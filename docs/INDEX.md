# Documentation index

[日本語](INDEX.ja.md)

Guides and references come first; design documents and work records are at the
end. The Language column links to every available version.

## Start here

| Document | Language |
| --- | --- |
| [Install and first run on Windows](QUICKSTART.md) | [English](QUICKSTART.md) |
| [Interfaces, startup options, and commands](USAGE.md) | [English](USAGE.md) / [日本語](USAGE.ja.md) |
| [Environment variables, providers, and Agent Skills settings](ENVIRONMENT.md) | [English](ENVIRONMENT.md) / [日本語](ENVIRONMENT.ja.md) |
| [CLI keyboard reference](KEYBOARD.md) | [English](KEYBOARD.md) / [日本語](KEYBOARD.ja.md) |
| [Stop the current response (Stop / F12)](INTERRUPT.md) | [日本語](INTERRUPT.md) |
| [VS Code extension](VSCODE.md) | [日本語](VSCODE.md) |

## Providers and models

| Document | Language |
| --- | --- |
| [Amazon Bedrock setup](BEDROCK.md) | [English](BEDROCK.md) / [日本語](BEDROCK.ja.md) |
| [Microsoft Foundry Local](FOUNDRY_LOCAL.md) | [English](FOUNDRY_LOCAL.md) / [日本語](FOUNDRY_LOCAL.ja.md) |
| [vLLM provider](VLLM.md) | [English](VLLM.md) / [日本語](VLLM.ja.md) |
| [llama.cpp API options](LLAMA_CPP_OPTIONS.ja.md) | [日本語](LLAMA_CPP_OPTIONS.ja.md) |
| [Settings for small language models](SLM_TIPS.md) | [English](SLM_TIPS.md) |
| [Computer Use implementation and integration](COMPUTER_USE_IMPLEMENTATION.md) | [日本語](COMPUTER_USE_IMPLEMENTATION.md) |
| [Computer Use support by provider](COMPUTER_USE_PROVIDER_SUPPORT.md) | [日本語](COMPUTER_USE_PROVIDER_SUPPORT.md) |

## Context, memory, and sessions

| Document | Language |
| --- | --- |
| [Context compression](CONTEXT_COMPRESSION.md) | [English](CONTEXT_COMPRESSION.md) / [日本語](CONTEXT_COMPRESSION.ja.md) |
| [Memory and Profile](MEMORY.md) | [English](MEMORY.md) / [日本語](MEMORY.ja.md) |
| [Web identity and Memory](WEB_IDENTITY_MEMORY.md) | [English](WEB_IDENTITY_MEMORY.md) / [日本語](WEB_IDENTITY_MEMORY.ja.md) |
| [Running several Web rooms at once](WEB_ROOM_CONCURRENCY.md) | [English](WEB_ROOM_CONCURRENCY.md) |
| [Export and import sessions](SESSION_PORTABILITY.md) | [English](SESSION_PORTABILITY.md) |
| [Memory evaluation gates](MEMORY_EVALUATION.md) | [English](MEMORY_EVALUATION.md) |
| [Memory V2 acceptance contract](MEMORY_V2_ACCEPTANCE.md) | [English](MEMORY_V2_ACCEPTANCE.md) |

## Automation and agents

| Document | Language |
| --- | --- |
| [`:auto` multi-round execution](README_AUTO.md) | [English](README_AUTO.md) / [日本語](README_AUTO.ja.md) |
| [Always-confirm settings per tool (`absconfirm`)](auto-pilot-absconfirm.md) | [日本語](auto-pilot-absconfirm.md) |
| [Timers and scheduled tasks](SET_TIMER.md) | [English](SET_TIMER.md) / [日本語](SET_TIMER.ja.md) |
| [Object-oriented skills guide](OBJECT_SKILLS_GUIDE.md) | [日本語](OBJECT_SKILLS_GUIDE.md) |
| [Testing sub-agent permission levels](sub-agent-permissions-test.md) | [日本語](sub-agent-permissions-test.md) |
| [Multi-agent and remote runtime](MULTI_AGENT_RUNTIME.md) | [English](MULTI_AGENT_RUNTIME.md) |
| [DAG-based tool scheduler](DAG_SCHEDULER.md) | [English](DAG_SCHEDULER.md) |
| [Single-leader lease for shared runtimes](DISTRIBUTED_COORDINATION.md) | [English](DISTRIBUTED_COORDINATION.md) |

## A2A and MCP

| Document | Language |
| --- | --- |
| [MCP OAuth and proxy guide](MCP_OAUTH_PROXY_GUIDE.md) | [English](MCP_OAUTH_PROXY_GUIDE.md) / [日本語](MCP_OAUTH_PROXY_GUIDE.ja.md) |
| [Find A2A servers on the LAN](A2A_UPNP_DISCOVERY_GUIDE.md) | [日本語](A2A_UPNP_DISCOVERY_GUIDE.md) |
| [A2A UPnP discovery specification](A2A_UPNP_DISCOVERY_EXTENSION.md) | [English](A2A_UPNP_DISCOVERY_EXTENSION.md) / [日本語](A2A_UPNP_DISCOVERY_EXTENSION.ja.md) |
| [Run the A2A compatibility kit](A2A_TCK.md) | [English](A2A_TCK.md) |
| [A2A task recovery after a restart](RESTART_RECOVERY.md) | [English](RESTART_RECOVERY.md) |

## Security and administration

| Document | Language |
| --- | --- |
| [Enterprise policy engine](ENTERPRISE_POLICY.md) | [English](ENTERPRISE_POLICY.md) |
| [Editing `enterprise-policy.yaml`](ENTERPRISE_POLICY_HOWTO.ja.md) | [日本語](ENTERPRISE_POLICY_HOWTO.ja.md) |
| [Active Directory / Windows authentication](ACTIVE_DIRECTORY.ja.md) | [日本語](ACTIVE_DIRECTORY.ja.md) |
| [MXC sandbox platform notes](SANDBOX_MXC.md) | [English](SANDBOX_MXC.md) |
| [MXC defaults for remote Web and A2A](REMOTE_MXC_DEFAULT.md) | [English](REMOTE_MXC_DEFAULT.md) |
| [Pair UAG with UAG Admin by file](UAG_ADMIN_FILE_PAIRING.md) | [日本語](UAG_ADMIN_FILE_PAIRING.md) |
| [Session metadata API for UAG Admin](UAG_ADMIN_HISTORY_INTEGRATION.md) | [English](UAG_ADMIN_HISTORY_INTEGRATION.md) |
| [Process self-registration for UAG Admin](UAG_PROCESS_REGISTRY.md) | [日本語](UAG_PROCESS_REGISTRY.md) |

## Tools and integrations

| Document | Language |
| --- | --- |
| [Messaging tools](COMMUNICATION.md) | [English](COMMUNICATION.md) |
| [BLE mesh messaging (bitchat)](BITCHAT.md) | [English](BITCHAT.md) |
| [IoT, LAN, and BLE devices](IOT_USECASE.md) | [English](IOT_USECASE.md) |
| [Network Toolkit](network-toolkit.md) | [日本語](network-toolkit.md) |
| [Repository analysis tools](REPOSITORY_TOOLS.md) | [English](REPOSITORY_TOOLS.md) / [日本語](REPOSITORY_TOOLS.ja.md) |
| [Static analysis of Excel macro workbooks](XLSM_ANALYZE.md) | [English](XLSM_ANALYZE.md) / [日本語](XLSM_ANALYZE.ja.md) |
| [Path and URL aliases](PATH_URL_ALIASES.md) | [English](PATH_URL_ALIASES.md) / [日本語](PATH_URL_ALIASES.ja.md) |
| [Unit-aware calculations](QUANTITIES.md) | [English](QUANTITIES.md) / [日本語](QUANTITIES.ja.md) |
| [Straight-line distance](GEODESIC_DISTANCE.md) | [English](GEODESIC_DISTANCE.md) / [日本語](GEODESIC_DISTANCE.ja.md) |
| [Public transit route search](PUBLIC_TRANSIT_ROUTE.md) | [English](PUBLIC_TRANSIT_ROUTE.md) / [日本語](PUBLIC_TRANSIT_ROUTE.ja.md) |
| [Checking UCP against a real Shopify store](UCP_SHOPIFY_CHECK.md) | [日本語](UCP_SHOPIFY_CHECK.md) |

## Extending and developing UAG

| Document | Language |
| --- | --- |
| [Create your own tools](../TOOL_CREATOR_GUIDE.md) | [English](../TOOL_CREATOR_GUIDE.md) / [日本語](TOOL_CREATOR_GUIDE.ja.md) |
| [Plugin development](../src/uagent/docs/DEVELOP_PLUGIN.md) | [日本語](../src/uagent/docs/DEVELOP_PLUGIN.md) |
| [Developer guide](../src/uagent/docs/DEVELOP.md) | [English](../src/uagent/docs/DEVELOP.md) / [日本語](../src/uagent/docs/DEVELOP.ja.md) |
| [Add a built-in tool](../src/uagent/docs/DEVELOP_TOOL.md) | [English](../src/uagent/docs/DEVELOP_TOOL.md) |
| [Internationalization](../src/uagent/docs/DEVELOP_I18N.md) | [English](../src/uagent/docs/DEVELOP_I18N.md) |
| [Skills installation specification](../src/uagent/docs/DEVELOP_SKILLS_INSTALL.md) | [English](../src/uagent/docs/DEVELOP_SKILLS_INSTALL.md) |
| [Observability](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) | [English](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |
| [How tools are sent to the model](../src/uagent/docs/TOOL_FLOW.md) | [English](../src/uagent/docs/TOOL_FLOW.md) |
| [pybitchat developer notes](../src/uagent/docs/BITCHAT_DEVELOP.md) | [日本語](../src/uagent/docs/BITCHAT_DEVELOP.md) |
| [WebSocket server](../src/uagent/docs/WS_SERVER.md) | [日本語](../src/uagent/docs/WS_SERVER.md) |
| [Architecture and operational invariants](ARCHITECTURE.md) | [English](ARCHITECTURE.md) |
| [Provider runtime registry](REGISTRY_ROLLOUT.md) | [English](REGISTRY_ROLLOUT.md) |
| [Tool translation method](TOOL_TRANSLATION_METHODOLOGY.md) | [English](TOOL_TRANSLATION_METHODOLOGY.md) |

## Design documents

| Document | Language |
| --- | --- |
| [Agent runtime](design/AGENT_RUNTIME_DESIGN.md) | [日本語](design/AGENT_RUNTIME_DESIGN.md) |
| [New architecture](design/NEW_ARCHITECTURE.md) | [日本語](design/NEW_ARCHITECTURE.md) |
| [Context management](design/UAG_CONTEXT_MANAGEMENT_DESIGN.md) | [日本語](design/UAG_CONTEXT_MANAGEMENT_DESIGN.md) |
| [Structured compaction](design/UAG_STRUCTURED_COMPACTION_DESIGN.md) | [日本語](design/UAG_STRUCTURED_COMPACTION_DESIGN.md) |
| [Structured compaction: implementation record](design/UAG_STRUCTURED_COMPACTION_IMPLEMENTATION.md) | [日本語](design/UAG_STRUCTURED_COMPACTION_IMPLEMENTATION.md) |
| [Structured compaction: memory fidelity](design/UAG_STRUCTURED_COMPACTION_MEMORY_FIDELITY_DESIGN.md) | [日本語](design/UAG_STRUCTURED_COMPACTION_MEMORY_FIDELITY_DESIGN.md) |
| [Memory V3 architecture](design/UAG_MEMORY_ARCHITECTURE_V3.md) | [日本語](design/UAG_MEMORY_ARCHITECTURE_V3.md) |
| [Memory V3 security hardening](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) | [English](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) |
| [Per-tool context store](design/TOOL_CONTEXT_STORE.md) | [日本語](design/TOOL_CONTEXT_STORE.md) |
| [Object-oriented skills](design/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md) | [日本語](design/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md) |
| [Object-oriented skills: rationale](design/UAG_OBJECT_ORIENTED_SKILLS_RATIONALE.md) | [日本語](design/UAG_OBJECT_ORIENTED_SKILLS_RATIONALE.md) |
| [Sub-agent tool](design/subagent.md) | [日本語](design/subagent.md) |
| [Decision Provider](design/DECISION_PROVIDER_DESIGN.md) | [English](design/DECISION_PROVIDER_DESIGN.md) |
| [Decision Provider as the auto-pilot reviewer](design/AUTO_PILOT_DECISION_PROVIDER_DESIGN.md) | [English](design/AUTO_PILOT_DECISION_PROVIDER_DESIGN.md) |
| [Computer Use](design/COMPUTER_USE_DESIGN.md) | [日本語](design/COMPUTER_USE_DESIGN.md) |
| [AG-UI session management](design/AGUI_SESSION_MANAGEMENT_DESIGN.md) | [English](design/AGUI_SESSION_MANAGEMENT_DESIGN.md) |
| [Messaging between local UAG processes](design/LOCAL_UAG_MESSAGING_DESIGN.ja.md) | [日本語](design/LOCAL_UAG_MESSAGING_DESIGN.ja.md) |
| [Scheduler instance isolation](design/SCHEDULER_INSTANCE_ISOLATION_DESIGN.ja.md) | [日本語](design/SCHEDULER_INSTANCE_ISOLATION_DESIGN.ja.md) |
| [Nostr remote CLI (draft, experimental)](design/NOSTR_REMOTE_CLI_DESIGN.ja.md) | [日本語](design/NOSTR_REMOTE_CLI_DESIGN.ja.md) |
| [Session-resident sandbox](design/UAG_SANDBOX_SESSION_DESIGN.md) | [日本語](design/UAG_SANDBOX_SESSION_DESIGN.md) |
| [Enterprise platform (design only)](design/UAG_ENTERPRISE_PLATFORM_DESIGN.md) | [English](design/UAG_ENTERPRISE_PLATFORM_DESIGN.md) |
| [Project membership write for UAG Admin](design/UAG_ADMIN_MEMBERSHIP_WRITE_CONTRACT.md) | [English](design/UAG_ADMIN_MEMBERSHIP_WRITE_CONTRACT.md) |
| [OpenTelemetry integration](design/UAG_OPENTELEMETRY_DESIGN.md) | [English](design/UAG_OPENTELEMETRY_DESIGN.md) |
| [OpenTelemetry with multi-user Web and OIDC](design/UAG_OPENTELEMETRY_WEB_IDENTITY.md) | [English](design/UAG_OPENTELEMETRY_WEB_IDENTITY.md) |
| [OpenTelemetry Phase 4 scope](design/UAG_OPENTELEMETRY_PHASE4_SCOPE.md) | [English](design/UAG_OPENTELEMETRY_PHASE4_SCOPE.md) |
| [OpenTelemetry Phase 4 contract](design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md) | [English](design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md) |
| [Splitting out UAG Web](design/UAG_WEB_MIGRATION.ja.md) | [日本語](design/UAG_WEB_MIGRATION.ja.md) |
| [Universal Commerce Protocol integration](design/UCP_INTEGRATION.md) | [日本語](design/UCP_INTEGRATION.md) |
| [RSS/Atom feed parser](design/feed_parser_design.md) | [日本語](design/feed_parser_design.md) |

## Work in progress and history

| Document | Language |
| --- | --- |
| [Implementation plans](plans/README.md) | [日本語](plans/README.md) |
| [Structured compaction live test (not yet run)](plans/UAG_STRUCTURED_COMPACTION_LIVE_TEST.md) | [日本語](plans/UAG_STRUCTURED_COMPACTION_LIVE_TEST.md) |
| [Refactoring candidates](plans/uag-refactoring-proposals.md) | [日本語](plans/uag-refactoring-proposals.md) |
| [Designs not implemented yet](unimplemented/README.md) | [日本語](unimplemented/README.md) |
| [Past designs](archive/README.md) | [日本語](archive/README.md) |
| [A2A task store retention (implemented)](archive/A2A_TASK_STORE_RETENTION_DESIGN.md) | [English](archive/A2A_TASK_STORE_RETENTION_DESIGN.md) |
| [Skill invocation as a user message (implemented)](archive/SKILL_INVOCATION_MESSAGE_DESIGN.md) | [English](archive/SKILL_INVOCATION_MESSAGE_DESIGN.md) |
| [xAI server compaction (implemented)](archive/XAI_SERVER_COMPACTION_DESIGN.md) | [English](archive/XAI_SERVER_COMPACTION_DESIGN.md) |
| [Reliable long-term memory saving (implemented)](archive/UAG_MEMORY_SAVING_DESIGN.md) | [日本語](archive/UAG_MEMORY_SAVING_DESIGN.md) |

## Translations

README translations are listed in [README translations](README.translations.md).
`USAGE`, `CONTEXT_COMPRESSION`, and `TOOL_CREATOR_GUIDE` are also translated; add the
language code to the file name, for example [USAGE.fr.md](USAGE.fr.md).
