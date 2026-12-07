# add_watch: 見張りの登録

1. 対象を items に追加する。`key` は対象を一意に表す文字列、
   `label` は人間向けの名前。
2. 対象の現在の状態を調べられる場合は調べ、`last_status` と
   `last_summary` に基準として記録する。初回の `check` で、登録前から
   あった状態まで「新しい変化」として報告しないためである。
   調べられない場合は `last_status` を `unknown`、`last_summary` を
   空文字列にする。
3. すでに同じ `key` が登録済みなら、重複登録はしない。`label` と基準を
   最新に更新し、`added` は false を返す。新規登録なら `added` は true。
4. 状態の更新は items 全体の置き換えとして返す（浅いパッチ）。
