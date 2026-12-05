# check: 見張り対象の1回分の確認

SKILL.md の「確認手順（1回分）」を、登録済みの全 PR（入力で repo と number が
指定された場合はその1件だけ）に行う。

- head が前回と変わっていたら、以前の CI / Codex の結果は無効として扱い、
  新しい head で取り直す。
- CI は現在の head のチェック rollup で判定する（green / red / pending）。
  ランナーなしのキャンセルは失敗に数えない。
- Codex は codex-review-state ブロック、receipt、最新の完了済みレビュー、
  インラインコメント、未解決スレッドで判定する（clean / findings /
  pending / failed）。途中のコメントや CI だけで判断しない。
- レビュー試行が利用制限で失敗していたら `@codex review` を投稿し直し、
  codex_status は pending として記録する。
- CI が全部緑で Codex がクリーンなら watch_status を merge_ready にする。
  マージ済み・クローズ済みなら watch_status を merged / closed にする。
- 前回との差分（head の移動、状態の変化、新しい指摘）を changed で返す。
- 状態の更新は watched_prs 全体の置き換えとして返す（浅いパッチ）。
