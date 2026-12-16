# 未実装の設計書

このディレクトリは、設計はあるが、まだ実装されていない（実施されていない）設計書の保管場所です。現行の機能仕様と混同しないでください。実装に着手したら、その設計書は `docs/` へ戻します。

- [Brain Memory 設計書](BRAIN_MEMORY_DESIGN.md) — コード側に実装の痕跡なし。現行のメモリは V2/V3 のストア方式で実装されている。
- [Object-Oriented Skills 設計](UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md) — 文書自体に「実装未着手」と明記された提案。設計根拠は [Object-Oriented Skills 設計根拠](UAG_OBJECT_ORIENTED_SKILLS_RATIONALE.md) を参照。
- [Workspace File Coordination 設計](UAG_WORKSPACE_FILE_COORDINATION_DESIGN.md) — presence によるファイル書き込み競合の調整案。コード側に実装の痕跡なし。
- [ツール結果のアンカー差し込み設計](UAG_TOOL_RESULT_ANCHOR_INSERTION_DESIGN.md) — ツール結果行の差し込みを、文字数ブックマークから呼び出し行の Segment を目印にする方式へ移す設計メモ。実装未着手。
- [構造化圧縮の記憶の質を上げる設計](UAG_STRUCTURED_COMPACTION_MEMORY_FIDELITY_DESIGN.md) — 圧縮で落ちやすい留保・理由・断られた案などを、履歴に残しつつ判断側では最新だけ見せる形で圧縮レコードに取り込む設計メモ。実装未着手。
- [長期記憶の保存を確実にする 設計メモ](UAG_MEMORY_SAVING_DESIGN.md) — 保存されにくさの解消を、区切りで拾う・範囲で弾かない・保存したら見せる、の3点に絞った設計メモ。層分けと期限は採らない。実装未着手。
