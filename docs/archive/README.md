# 実装済み・過去の設計記録

このディレクトリは、現行の機能仕様や未完了の実装計画ではなく、過去の設計判断・完了判定を参照するための保管場所です。記載された当時の実装状況を現在の状態と混同しないでください。

- [Sub-Agent Job Runtime V1 設計](sub-agent-job-runtime-v1.md) — V1 実装済みの設計履歴。現在の説明は [Sub-Agent](../design/subagent.md) を参照。
- [UAG Memory Architecture V2](UAG_MEMORY_ARCHITECTURE_V2.md) — 2026年9月のV2設計・再レビュー記録。現行の認証・共有境界は [Memory V3](../design/UAG_MEMORY_ARCHITECTURE_V3.md) を参照。
- [Memory V2 Completion Decision](MEMORY_V2_COMPLETION.md) — V2の既定有効化・評価結果・完了判定。現行の運用仕様は [Memory](../MEMORY.md)、評価ゲートは [Memory Evaluation](../MEMORY_EVALUATION.md) を参照。
- [改善優先順位と期待効果（2026-08-19）](IMPROVEMENT_PRIORITY.md) — 20項目の当時の完了判定と残る拡張候補の履歴。現行の残作業は [実装ロードマップ](../plans/IMPLEMENTATION_ROADMAP.md) を参照。
- [Session Portability 旧設計案](SESSION_PORTABILITY_DESIGN.md) — 2026-09-24の実装前設計。平文 `.uags` は採用されておらず、現在の暗号化 `.uag` 仕様は [Session Portability v1](../SESSION_PORTABILITY.md) を参照。
- [Context Runtime 旧実装計画](UAG_CONTEXT_RUNTIME_TODO.md) — 旧TODOの主要機能の実装記録。現行設計§32の拡張要件との差分照合は [実装ロードマップ](../plans/IMPLEMENTATION_ROADMAP.md) で管理し、現在の要件は [Context Management Design](../design/UAG_CONTEXT_MANAGEMENT_DESIGN.md) を参照。
- [A2A タスク保存期間の設計](A2A_TASK_STORE_RETENTION_DESIGN.md) — #655 で実装済み。現行の動作は [Restart Recovery](../RESTART_RECOVERY.md) を参照。
- [スキル実行を利用者メッセージとして扱う設計](SKILL_INVOCATION_MESSAGE_DESIGN.md) — #665 で実装済み。現行の動作は [DEVELOP](../../src/uagent/docs/DEVELOP.md) を参照。
- [xAI サーバー側圧縮の設計](XAI_SERVER_COMPACTION_DESIGN.md) — #661 で実装済み。現行の動作は [DEVELOP](../../src/uagent/docs/DEVELOP.md) を参照。
- [長期記憶の保存を確実にする設計](UAG_MEMORY_SAVING_DESIGN.md) — 3段階とも実装済み。現行の動作は [Memory](../MEMORY.ja.md) を参照。
- [ラウンドループのレビューと修正記録](UAG_ROUND_LOOP_REVIEW_20261124.md) — RL-01〜06 は完了。
- [巨大ファイル分割の方針](UAG_SPEED_FIRST_SPLIT_PLAN_20261125.md) — P0〜P2 は完了。
- [割り込みの計測と修正の記録](UAG_INTERRUPT_REVIEW_20261125.md) — INT-01〜05 は完了。現行の動作は [Interrupt](../INTERRUPT.md) を参照。
- [vLLM の推論トークン上限の計画](VLLM_REASONING_BUDGET.md) — #292・#293 で実装済み。現行の設定は [vLLM](../VLLM.ja.md) を参照。
- [Memory / Session 検索の改善計画](UAG_MEMORY_RETRIEVAL_HARDENING_20261026.md) — #282 で実装済み。残る測定は [実装ロードマップ](../plans/IMPLEMENTATION_ROADMAP.md) を参照。
- [Network Toolkit 統合前の設計資料](NETWORK_TOOLKIT_PRE_MERGE.md) — 現行の仕様は [Network Toolkit](../network-toolkit.md) を参照。
- [`:auto` の旧提案と設計記録](AUTO_REVIEW_HISTORY.md) — 現行の実装は [AUTO_REVIEW](../../src/uagent/docs/AUTO_REVIEW.md) を参照。
- [Sub-Agent の旧設計と実装計画](SUBAGENT_DESIGN_HISTORY.md) — 現行の仕様は [Sub-Agent](../design/subagent.md) を参照。
- [pybitchat の監査と Android 調査の記録](BITCHAT_AUDIT.md) — 残課題は [BITCHAT_DEVELOP](../../src/uagent/docs/BITCHAT_DEVELOP.md) を参照。
- [macOS 対応の実装と検証の記録](UAG_MACOS_PORT_PROGRESS.md) — #276 で完了。
- [macOS Seatbelt の検証記録](UAG_MACOS_SEATBELT_PROGRESS.md) — #277・#278 で実装済み。現行の動作は [MXC Sandbox Platform Notes](../SANDBOX_MXC.md) を参照。
- [macOS Seatbelt の受け入れ手順](UAG_MACOS_SEATBELT_POSTMERGE_VALIDATION.md) — 自動検証は #279 で完了。手動確認は [実装ロードマップ](../plans/IMPLEMENTATION_ROADMAP.md) で管理。
- [Tool Result の投影の検証レポート](UAG_CONTEXT_RESULT_PROJECTION_VERIFICATION.md)と[修正指示書](UAG_CONTEXT_RESULT_PROJECTION_FIX_INSTRUCTIONS.md) — #247・#249 で修正済み。現行の設計は [Context Management Design](../design/UAG_CONTEXT_MANAGEMENT_DESIGN.md) を参照。
