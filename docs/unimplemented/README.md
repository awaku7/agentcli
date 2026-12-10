# 未実装の設計書

このディレクトリは、設計はあるが、まだ実装されていない（実施されていない）設計書の保管場所です。現行の機能仕様と混同しないでください。実装に着手したら、その設計書は `docs/` へ戻します。

- [Brain Memory 設計書](BRAIN_MEMORY_DESIGN.md) — コード側に実装の痕跡なし。現行のメモリは V2/V3 のストア方式で実装されている。
- [Object-Oriented Skills 設計](UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md) — 文書自体に「実装未着手」と明記された提案。設計根拠は [Object-Oriented Skills 設計根拠](UAG_OBJECT_ORIENTED_SKILLS_RATIONALE.md) を参照。
- [Workspace File Coordination 設計](UAG_WORKSPACE_FILE_COORDINATION_DESIGN.md) — presence によるファイル書き込み競合の調整案。コード側に実装の痕跡なし。
- [ツール結果のアンカー差し込み設計](UAG_TOOL_RESULT_ANCHOR_INSERTION_DESIGN.md) — ツール結果行の差し込みを、文字数ブックマークから呼び出し行の Segment を目印にする方式へ移す設計メモ。実装未着手。
- [A2A タスクストアの保存期間と掃除の設計](A2A_TASK_STORE_RETENTION_DESIGN.md) — SQLite を既定にしたタスクストアの古いデータを消す方法（#648）。判断 R1〜R8 は決定済み（2026-12-10、すべて推奨案）。
