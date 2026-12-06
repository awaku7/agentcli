# check: 見張り対象の1回分の確認（mr-watch による差し替え）

親 `pr-watch`（その親は `watch-base`）の `check` の入出力の形のまま、
確認の中身を GitLab の Merge Request（MR）専用にしたもの。
登録済みの全 MR に行う。

## 前提をそろえる（本題の前に1回）

`glab`（GitLab のコマンド）が使える状態か確かめ、そろっていなければ
そろえてから本題に入る。

- `glab --version` が失敗したら、その PC の方法で入れる
  （Windows は winget、Mac は `brew install glab`、Linux は配布元の
  手順など）。
- `glab auth status` でログインしていなければ、`glab auth login` を
  始める。途中で聞かれる項目（ホスト、プロトコルなど）は
  `human_ask` でユーザーに確かめながら進める。コマンド側の対話入力が
  この実行の経路で渡せない場合は、ユーザーに端末で一度だけ実行して
  もらうコマンドを示し、終わったことを確認してから続ける。
- トークン自体は `glab` が OS の資格情報置き場に持つ。ここでは
  扱わない。
- 入れられない・ログインできない場合は、本題に入らず、その旨を
  結果の summary に書いて返す。

## 確認の中身

- 対象は items の `key`（`<group>/<project>!<iid>` の形、GitLab の
  MR 参照）からプロジェクトと iid を取り出して特定する。
- 現在の状態は `glab` で取る。
  - `glab mr view <iid> -R <group>/<project>` で MR の head の SHA
    （`sha`）を取る。
  - パイプラインの状態は `glab api
    projects/<URLエンコードしたプロジェクト>/merge_requests/<iid>`
    の `head_pipeline.status` で取る。`glab ci status` は対象を
    今いるブランチで決めてしまう（`-R` はリポジトリの指定でしか
    ない）ので、見張り対象の MR と別のブランチの状態を取り違える
    おそれがあり、使わない。
  - 未解決ディスカッションの件数は `glab api
    projects/<URLエンコードしたプロジェクト>/merge_requests/<iid>/discussions`
    を取り、解決可能なのに未解決（`resolved` が false）の
    ディスカッションを数える。
- head が前回と変わっていたら、以前のパイプラインやディスカッション
  の確認結果は無効として扱い、新しい head で取り直す。
- 結果は親の汎用形 `{results: [{key, changed, status, summary}]}` で
  返す。`status` は `pipeline=<状態> discussions=<件数>` の形の短い
  文字列とする。`summary` は前回との差分（head の移動、パイプライン
  の状態変化、新しい未解決ディスカッション）を一行で書く。差分が
  無ければ `changed` は false。
- 状態の更新は items と mrs の全体の置き換えとして返す（浅いパッチ）。
  items 側は key / label（MR のタイトル）/ last_status（上記の
  status）/ last_summary（上記の summary）を記録し、mrs 側は
  project / iid / head / pipeline_status / open_discussions の
  構造化した記録を持つ。mrs に対応エントリが無ければ作る。
  親から引き継いだ `prs` はこのスキルでは使わない（更新しない）。
