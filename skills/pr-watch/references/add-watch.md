# add_watch: 見張りの登録（pr-watch による差し替え）

親 `watch-base` の登録手順を土台に、GitHub の PR 用の前提を足したもの。

## 前提をそろえる

使うコマンドは `gh`。

- `gh --version` が失敗したら、その PC の方法で入れる
  （Windows: `winget install --id GitHub.cli`、Mac: `brew install gh`、
  Linux: 配布元の手順や apt など）。
- `gh auth status` でログインしていなければ、ユーザーに端末で一度だけ
  `gh auth login --web` を実行してもらう。`human_ask` でそのコマンドを
  示し、終わったことを確認してから `gh auth status` で確かめ直す
  （この実行の経路では、ログインの途中の出力を受け取れないため）。
- トークン自体は `gh` が OS の資格情報置き場に持つ。ここでは
  扱わないし、状態にも入れない。
- そろえられなければ、登録せず、その旨を返す。

## 登録

前提がそろったら、親の手順どおりに登録する。

{{super}}
