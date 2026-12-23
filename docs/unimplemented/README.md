# 未実装の設計書

このディレクトリは、設計はあるが、まだ実装されていない（実施されていない）設計書の保管場所です。現行の機能仕様と混同しないでください。実装に着手したら、その設計書は `docs/design/` へ移します。

- [Brain Memory 設計書](BRAIN_MEMORY_DESIGN.md) — コード側に実装の痕跡なし。現行のメモリは V2/V3 のストア方式で実装されている。
- [Workspace File Coordination 設計](UAG_WORKSPACE_FILE_COORDINATION_DESIGN.md) — presence によるファイル書き込み競合の調整案。コード側に実装の痕跡なし。
- [ツール結果のアンカー差し込み設計](UAG_TOOL_RESULT_ANCHOR_INSERTION_DESIGN.md) — ツール結果行の差し込みを、文字数ブックマークから呼び出し行の Segment を目印にする方式へ移す設計メモ。実装未着手。
