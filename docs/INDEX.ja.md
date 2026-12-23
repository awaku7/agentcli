# ドキュメントの目次

[English](INDEX.md)

利用者向けの説明と仕様を先に、設計文書と作業記録を最後に並べています。
「言語」の列から、用意されている版を開けます。

## はじめに

| 文書 | 言語 |
| --- | --- |
| [Windowsでの導入と最初の起動](QUICKSTART.md) | [English](QUICKSTART.md) |
| [画面の種類、起動オプション、コマンド](USAGE.ja.md) | [English](USAGE.md) / [日本語](USAGE.ja.md) |
| [環境変数、プロバイダー、Agent Skillsの設定](ENVIRONMENT.ja.md) | [English](ENVIRONMENT.md) / [日本語](ENVIRONMENT.ja.md) |
| [CLIのキー操作](KEYBOARD.ja.md) | [English](KEYBOARD.md) / [日本語](KEYBOARD.ja.md) |
| [現在の応答を止める（Stop / F12）](INTERRUPT.md) | [日本語](INTERRUPT.md) |
| [VS Code拡張](VSCODE.md) | [日本語](VSCODE.md) |

## プロバイダーとモデル

| 文書 | 言語 |
| --- | --- |
| [Amazon Bedrockの設定](BEDROCK.ja.md) | [English](BEDROCK.md) / [日本語](BEDROCK.ja.md) |
| [Microsoft Foundry Local](FOUNDRY_LOCAL.ja.md) | [English](FOUNDRY_LOCAL.md) / [日本語](FOUNDRY_LOCAL.ja.md) |
| [vLLMプロバイダー](VLLM.ja.md) | [English](VLLM.md) / [日本語](VLLM.ja.md) |
| [llama.cppのAPIオプション](LLAMA_CPP_OPTIONS.ja.md) | [日本語](LLAMA_CPP_OPTIONS.ja.md) |
| [小型モデル向けの設定](SLM_TIPS.md) | [English](SLM_TIPS.md) |
| [Computer Useの実装と組み込み](COMPUTER_USE_IMPLEMENTATION.md) | [日本語](COMPUTER_USE_IMPLEMENTATION.md) |
| [Computer Useのプロバイダー別対応状況](COMPUTER_USE_PROVIDER_SUPPORT.md) | [日本語](COMPUTER_USE_PROVIDER_SUPPORT.md) |

## コンテキスト、記憶、セッション

| 文書 | 言語 |
| --- | --- |
| [コンテキストの圧縮](CONTEXT_COMPRESSION.ja.md) | [English](CONTEXT_COMPRESSION.md) / [日本語](CONTEXT_COMPRESSION.ja.md) |
| [記憶とプロフィール](MEMORY.ja.md) | [English](MEMORY.md) / [日本語](MEMORY.ja.md) |
| [Web認証と記憶](WEB_IDENTITY_MEMORY.ja.md) | [English](WEB_IDENTITY_MEMORY.md) / [日本語](WEB_IDENTITY_MEMORY.ja.md) |
| [Webルームの同時実行](WEB_ROOM_CONCURRENCY.md) | [English](WEB_ROOM_CONCURRENCY.md) |
| [セッションの書き出しと取り込み](SESSION_PORTABILITY.md) | [English](SESSION_PORTABILITY.md) |
| [記憶の評価ゲート](MEMORY_EVALUATION.md) | [English](MEMORY_EVALUATION.md) |
| [Memory V2の受け入れ条件](MEMORY_V2_ACCEPTANCE.md) | [English](MEMORY_V2_ACCEPTANCE.md) |

## 自動化とエージェント

| 文書 | 言語 |
| --- | --- |
| [`:auto`による自動マルチラウンド実行](README_AUTO.ja.md) | [English](README_AUTO.md) / [日本語](README_AUTO.ja.md) |
| [ツール別に必ず確認する設定（`absconfirm`）](auto-pilot-absconfirm.md) | [日本語](auto-pilot-absconfirm.md) |
| [タイマーと予約実行](SET_TIMER.ja.md) | [English](SET_TIMER.md) / [日本語](SET_TIMER.ja.md) |
| [オブジェクト指向スキルの使い方](OBJECT_SKILLS_GUIDE.md) | [日本語](OBJECT_SKILLS_GUIDE.md) |
| [サブエージェントの権限レベルのテスト手順](sub-agent-permissions-test.md) | [日本語](sub-agent-permissions-test.md) |
| [マルチエージェントとリモート実行](MULTI_AGENT_RUNTIME.md) | [English](MULTI_AGENT_RUNTIME.md) |
| [DAG方式のツールスケジューラー](DAG_SCHEDULER.md) | [English](DAG_SCHEDULER.md) |
| [共有環境でのリーダー選出](DISTRIBUTED_COORDINATION.md) | [English](DISTRIBUTED_COORDINATION.md) |

## A2AとMCP

| 文書 | 言語 |
| --- | --- |
| [MCPのOAuthとプロキシ](MCP_OAUTH_PROXY_GUIDE.ja.md) | [English](MCP_OAUTH_PROXY_GUIDE.md) / [日本語](MCP_OAUTH_PROXY_GUIDE.ja.md) |
| [LAN内のA2Aサーバーを見つける手順](A2A_UPNP_DISCOVERY_GUIDE.md) | [日本語](A2A_UPNP_DISCOVERY_GUIDE.md) |
| [A2A UPnP発見機能の仕様](A2A_UPNP_DISCOVERY_EXTENSION.ja.md) | [English](A2A_UPNP_DISCOVERY_EXTENSION.md) / [日本語](A2A_UPNP_DISCOVERY_EXTENSION.ja.md) |
| [A2A互換性テストの実行](A2A_TCK.md) | [English](A2A_TCK.md) |
| [再起動後のA2Aタスクの復旧](RESTART_RECOVERY.md) | [English](RESTART_RECOVERY.md) |

## セキュリティと管理

| 文書 | 言語 |
| --- | --- |
| [企業向けポリシーエンジン](ENTERPRISE_POLICY.md) | [English](ENTERPRISE_POLICY.md) |
| [`enterprise-policy.yaml`の編集方法](ENTERPRISE_POLICY_HOWTO.ja.md) | [日本語](ENTERPRISE_POLICY_HOWTO.ja.md) |
| [Active Directory / Windows認証の導入](ACTIVE_DIRECTORY.ja.md) | [日本語](ACTIVE_DIRECTORY.ja.md) |
| [MXCサンドボックスのOS別の注意点](SANDBOX_MXC.md) | [English](SANDBOX_MXC.md) |
| [リモートWeb / A2AでのMXCの既定値](REMOTE_MXC_DEFAULT.md) | [English](REMOTE_MXC_DEFAULT.md) |
| [JSONファイルでUAG Adminと連携](UAG_ADMIN_FILE_PAIRING.md) | [日本語](UAG_ADMIN_FILE_PAIRING.md) |
| [UAG Admin向けセッション情報API](UAG_ADMIN_HISTORY_INTEGRATION.md) | [English](UAG_ADMIN_HISTORY_INTEGRATION.md) |
| [UAG Admin監視用のプロセス自己登録](UAG_PROCESS_REGISTRY.md) | [日本語](UAG_PROCESS_REGISTRY.md) |

## ツールと連携

| 文書 | 言語 |
| --- | --- |
| [メッセージ送信ツール](COMMUNICATION.md) | [English](COMMUNICATION.md) |
| [BLEメッシュ通信（bitchat）](BITCHAT.md) | [English](BITCHAT.md) |
| [IoT、LAN、BLE機器の操作](IOT_USECASE.md) | [English](IOT_USECASE.md) |
| [ネットワークツール群](network-toolkit.md) | [日本語](network-toolkit.md) |
| [リポジトリ解析ツール](REPOSITORY_TOOLS.ja.md) | [English](REPOSITORY_TOOLS.md) / [日本語](REPOSITORY_TOOLS.ja.md) |
| [Excelマクロブックの静的解析](XLSM_ANALYZE.ja.md) | [English](XLSM_ANALYZE.md) / [日本語](XLSM_ANALYZE.ja.md) |
| [パスとURLの別名](PATH_URL_ALIASES.ja.md) | [English](PATH_URL_ALIASES.md) / [日本語](PATH_URL_ALIASES.ja.md) |
| [単位付き計算](QUANTITIES.ja.md) | [English](QUANTITIES.md) / [日本語](QUANTITIES.ja.md) |
| [直線距離の計算](GEODESIC_DISTANCE.ja.md) | [English](GEODESIC_DISTANCE.md) / [日本語](GEODESIC_DISTANCE.ja.md) |
| [公共交通機関の経路探索](PUBLIC_TRANSIT_ROUTE.ja.md) | [English](PUBLIC_TRANSIT_ROUTE.md) / [日本語](PUBLIC_TRANSIT_ROUTE.ja.md) |
| [実在のShopify店舗でのUCP確認手順](UCP_SHOPIFY_CHECK.md) | [日本語](UCP_SHOPIFY_CHECK.md) |

## 拡張と開発

| 文書 | 言語 |
| --- | --- |
| [ツールの自作](TOOL_CREATOR_GUIDE.ja.md) | [English](../TOOL_CREATOR_GUIDE.md) / [日本語](TOOL_CREATOR_GUIDE.ja.md) |
| [プラグイン開発](../src/uagent/docs/DEVELOP_PLUGIN.md) | [日本語](../src/uagent/docs/DEVELOP_PLUGIN.md) |
| [開発者ガイド](../src/uagent/docs/DEVELOP.ja.md) | [English](../src/uagent/docs/DEVELOP.md) / [日本語](../src/uagent/docs/DEVELOP.ja.md) |
| [組み込みツールの追加](../src/uagent/docs/DEVELOP_TOOL.md) | [English](../src/uagent/docs/DEVELOP_TOOL.md) |
| [国際化](../src/uagent/docs/DEVELOP_I18N.md) | [English](../src/uagent/docs/DEVELOP_I18N.md) |
| [スキル導入の仕様](../src/uagent/docs/DEVELOP_SKILLS_INSTALL.md) | [English](../src/uagent/docs/DEVELOP_SKILLS_INSTALL.md) |
| [オブザーバビリティ](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) | [English](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |
| [モデルへのツールの渡し方](../src/uagent/docs/TOOL_FLOW.md) | [English](../src/uagent/docs/TOOL_FLOW.md) |
| [pybitchatの開発者向けメモ](../src/uagent/docs/BITCHAT_DEVELOP.md) | [日本語](../src/uagent/docs/BITCHAT_DEVELOP.md) |
| [WebSocketサーバー](../src/uagent/docs/WS_SERVER.md) | [日本語](../src/uagent/docs/WS_SERVER.md) |
| [アーキテクチャと運用上の不変条件](ARCHITECTURE.md) | [English](ARCHITECTURE.md) |
| [プロバイダーのランタイムレジストリ](REGISTRY_ROLLOUT.md) | [English](REGISTRY_ROLLOUT.md) |
| [ツール翻訳の方法](TOOL_TRANSLATION_METHODOLOGY.md) | [English](TOOL_TRANSLATION_METHODOLOGY.md) |

## 設計文書

| 文書 | 言語 |
| --- | --- |
| [エージェントランタイム](design/AGENT_RUNTIME_DESIGN.md) | [日本語](design/AGENT_RUNTIME_DESIGN.md) |
| [新アーキテクチャ](design/NEW_ARCHITECTURE.md) | [日本語](design/NEW_ARCHITECTURE.md) |
| [コンテキスト管理](design/UAG_CONTEXT_MANAGEMENT_DESIGN.md) | [日本語](design/UAG_CONTEXT_MANAGEMENT_DESIGN.md) |
| [構造化圧縮](design/UAG_STRUCTURED_COMPACTION_DESIGN.md) | [日本語](design/UAG_STRUCTURED_COMPACTION_DESIGN.md) |
| [構造化圧縮の実装記録](design/UAG_STRUCTURED_COMPACTION_IMPLEMENTATION.md) | [日本語](design/UAG_STRUCTURED_COMPACTION_IMPLEMENTATION.md) |
| [構造化圧縮の記憶の質](design/UAG_STRUCTURED_COMPACTION_MEMORY_FIDELITY_DESIGN.md) | [日本語](design/UAG_STRUCTURED_COMPACTION_MEMORY_FIDELITY_DESIGN.md) |
| [Memory V3のアーキテクチャ](design/UAG_MEMORY_ARCHITECTURE_V3.md) | [日本語](design/UAG_MEMORY_ARCHITECTURE_V3.md) |
| [Memory V3のセキュリティ強化](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) | [English](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) |
| [ツール単位のコンテキストストア](design/TOOL_CONTEXT_STORE.md) | [日本語](design/TOOL_CONTEXT_STORE.md) |
| [オブジェクト指向スキル](design/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md) | [日本語](design/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md) |
| [オブジェクト指向スキルの設計根拠](design/UAG_OBJECT_ORIENTED_SKILLS_RATIONALE.md) | [日本語](design/UAG_OBJECT_ORIENTED_SKILLS_RATIONALE.md) |
| [サブエージェントツール](design/subagent.md) | [日本語](design/subagent.md) |
| [Decision Provider](design/DECISION_PROVIDER_DESIGN.md) | [English](design/DECISION_PROVIDER_DESIGN.md) |
| [auto-pilotの判定へのDecision Providerの利用](design/AUTO_PILOT_DECISION_PROVIDER_DESIGN.md) | [English](design/AUTO_PILOT_DECISION_PROVIDER_DESIGN.md) |
| [Computer Use](design/COMPUTER_USE_DESIGN.md) | [日本語](design/COMPUTER_USE_DESIGN.md) |
| [AG-UIのセッション管理](design/AGUI_SESSION_MANAGEMENT_DESIGN.md) | [English](design/AGUI_SESSION_MANAGEMENT_DESIGN.md) |
| [同じ利用者のUAGプロセス間の連絡](design/LOCAL_UAG_MESSAGING_DESIGN.ja.md) | [日本語](design/LOCAL_UAG_MESSAGING_DESIGN.ja.md) |
| [スケジューラーのインスタンス分離](design/SCHEDULER_INSTANCE_ISOLATION_DESIGN.ja.md) | [日本語](design/SCHEDULER_INSTANCE_ISOLATION_DESIGN.ja.md) |
| [NostrリモートCLI（草案・実験中）](design/NOSTR_REMOTE_CLI_DESIGN.ja.md) | [日本語](design/NOSTR_REMOTE_CLI_DESIGN.ja.md) |
| [セッション常駐型サンドボックス](design/UAG_SANDBOX_SESSION_DESIGN.md) | [日本語](design/UAG_SANDBOX_SESSION_DESIGN.md) |
| [企業向けプラットフォーム（設計のみ）](design/UAG_ENTERPRISE_PLATFORM_DESIGN.md) | [English](design/UAG_ENTERPRISE_PLATFORM_DESIGN.md) |
| [UAG Adminからのメンバー変更](design/UAG_ADMIN_MEMBERSHIP_WRITE_CONTRACT.md) | [English](design/UAG_ADMIN_MEMBERSHIP_WRITE_CONTRACT.md) |
| [OpenTelemetry連携](design/UAG_OPENTELEMETRY_DESIGN.md) | [English](design/UAG_OPENTELEMETRY_DESIGN.md) |
| [複数利用者のWebとOIDCでのOpenTelemetry](design/UAG_OPENTELEMETRY_WEB_IDENTITY.md) | [English](design/UAG_OPENTELEMETRY_WEB_IDENTITY.md) |
| [OpenTelemetry Phase 4の範囲](design/UAG_OPENTELEMETRY_PHASE4_SCOPE.md) | [English](design/UAG_OPENTELEMETRY_PHASE4_SCOPE.md) |
| [OpenTelemetry Phase 4の規定](design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md) | [English](design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md) |
| [UAG Webの独立化](design/UAG_WEB_MIGRATION.ja.md) | [日本語](design/UAG_WEB_MIGRATION.ja.md) |
| [Universal Commerce Protocolの統合](design/UCP_INTEGRATION.md) | [日本語](design/UCP_INTEGRATION.md) |
| [RSS/Atomフィードパーサー](design/feed_parser_design.md) | [日本語](design/feed_parser_design.md) |

## 作業中のものと履歴

| 文書 | 言語 |
| --- | --- |
| [実装計画](plans/README.md) | [日本語](plans/README.md) |
| [構造化圧縮の実LLM検証手順（未実施）](plans/UAG_STRUCTURED_COMPACTION_LIVE_TEST.md) | [日本語](plans/UAG_STRUCTURED_COMPACTION_LIVE_TEST.md) |
| [リファクタリング候補](plans/uag-refactoring-proposals.md) | [日本語](plans/uag-refactoring-proposals.md) |
| [未実装の設計](unimplemented/README.md) | [日本語](unimplemented/README.md) |
| [過去の設計](archive/README.md) | [日本語](archive/README.md) |
| [A2Aタスク保存期間（実装済み）](archive/A2A_TASK_STORE_RETENTION_DESIGN.md) | [English](archive/A2A_TASK_STORE_RETENTION_DESIGN.md) |
| [利用者メッセージとしてのスキル実行（実装済み）](archive/SKILL_INVOCATION_MESSAGE_DESIGN.md) | [English](archive/SKILL_INVOCATION_MESSAGE_DESIGN.md) |
| [xAIのサーバー側圧縮（実装済み）](archive/XAI_SERVER_COMPACTION_DESIGN.md) | [English](archive/XAI_SERVER_COMPACTION_DESIGN.md) |
| [長期記憶の確実な保存（実装済み）](archive/UAG_MEMORY_SAVING_DESIGN.md) | [日本語](archive/UAG_MEMORY_SAVING_DESIGN.md) |

## 翻訳

READMEの翻訳は[翻訳の一覧](README.translations.md)にあります。
`USAGE`、`CONTEXT_COMPRESSION`、`TOOL_CREATOR_GUIDE`にも翻訳があります。
[USAGE.fr.md](USAGE.fr.md)のように、ファイル名に言語コードを付けたものです。
