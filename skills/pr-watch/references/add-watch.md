# add_watch: 見張りの登録

1. `gh pr view <番号> --repo <リポジトリ>` で PR の現在の head コミットと
   ブランチ名を取る。
2. 状態に新しいエントリを追加する。初期値は ci_status / codex_status とも
   `unknown`、watch_status は `watching`、last_checked_at は null。
3. すでに同じ（repo, number）が登録済みなら、head と branch を最新に
   更新する（重複登録しない）。
