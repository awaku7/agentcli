# check: 見張り対象の1回分の確認（pr-watch による差し替え）

親 `watch-base` の `check` の入出力の形のまま、確認の中身を PR 専用に
したもの。SKILL.md の「確認手順（1回分）」を、登録済みの全 PR に行う。

## 前提をそろえる（本題の前に1回）

`gh`（GitHub のコマンド）が使える状態か確かめ、そろっていなければ
そろえてから本題に入る。

- `gh --version` が失敗したら、その PC の方法で入れる
  （Windows: `winget install --id GitHub.cli`、Mac: `brew install gh`、
  Linux: 配布元の手順や apt など）。
- `gh auth status` でログインしていなければ、ログインが要る。
  `gh auth login --web` はブラウザでの承認が終わるまでコマンドが
  終わらず、この実行の経路では途中の出力（ワンタイムコードや URL）を
  受け取れない。なので、ユーザーに端末で一度だけ
  `gh auth login --web` を実行してもらう。`human_ask` でそのコマンドを
  示し、終わったことを確認してから `gh auth status` で確かめ直す。
- トークン自体は `gh` が OS の資格情報置き場に持つ。ここでは扱わない。
- 入れられない・ログインできない場合は、本題に入らず、その旨を
  結果の summary に書いて返す。

## 確認の中身

- 対象は items の `key`（`<owner>/<repo>#<番号>` の形）から repo と
  number を取り出して特定する。
- head が前回と変わっていたら、以前の CI / Codex の結果は無効として
  扱い、新しい head で取り直す。
- CI は現在の head のチェック rollup で判定する（green / red /
  pending）。ランナーなしのキャンセルは失敗に数えない。
- Codex は codex-review-state ブロック、receipt、最新の完了済み
  レビュー、インラインコメント、未解決スレッドで判定する（clean /
  findings / pending / failed）。途中のコメントや CI だけで判断しない。
- レビュー試行が利用制限で失敗していたら `@codex review` を投稿し直し、
  codex_status は pending として記録する。
- 結果は親の汎用形 `{results: [{key, changed, status, summary}]}` で
  返す。`status` は短い状態文字列とし、CI が全部緑で Codex がクリーン
  なら `merge_ready`、マージ済み・クローズ済みなら `merged` / `closed`、
  それ以外は `ci=<状態> codex=<状態>` の形にする。`summary` は前回との
  差分（head の移動、状態の変化、新しい指摘）を一行で書く。差分が
  無ければ `changed` は false。
- 状態の更新は items と prs の全体の置き換えとして返す（浅いパッチ）。
  items 側は key / label（PR のタイトル）/ last_status（上記の status）/
  last_summary（上記の summary）を記録し、prs 側は repo / number /
  head / ci_status / codex_status の構造化した記録を持つ。prs に対応
  エントリが無ければ作る。
