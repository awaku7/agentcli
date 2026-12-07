# add_watch: 見張りの登録（mr-watch による差し替え）

親 `pr-watch` の登録手順は GitHub 用（`gh` の前提を含む）ため土台には
使わず、GitLab の MR 用に書き直したもの。登録の進め方自体は一番上の
親 `watch-base` と同じ。

1. 前提をそろえる。使うコマンドは `glab`。
   - 入っていなければ、その PC の方法で入れる（Windows は winget、
     Mac は `brew install glab`、Linux は配布元の手順など）。
   - `glab auth status` でログインしていなければ、ログインまで
     済ませる。途中で聞かれる項目（ホスト、プロトコルなど）は
     `human_ask` でユーザーに確かめながら進める。コマンド側の対話
     入力がこの実行の経路で渡せない場合は、ユーザーに端末で一度だけ
     実行してもらう。
   - トークン自体は `glab` が OS の資格情報置き場に持つ。ここでは
     扱わないし、状態にも入れない。
   - そろえられなければ、登録せず、その旨を返す。
2. 対象を items に追加する。`key` は `<group>/<project>!<iid>` の形、
   `label` は人間向けの名前。
3. `glab` で対象の現在の状態（head の SHA、パイプラインの状態）を
   調べ、`last_status` と `last_summary` に基準として記録する。
   調べられない場合は `last_status` を `unknown`、`last_summary` を
   空文字列にする。
4. すでに同じ `key` が登録済みなら、重複登録はしない。`label` と基準を
   最新に更新し、`added` は false を返す。新規登録なら `added` は true。
5. 状態の更新は items 全体の置き換えとして返す（浅いパッチ）。
