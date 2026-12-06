# check: 見張り対象の1回分の確認（release-watch による差し替え）

親 `watch-base` の `check` の入出力の形のまま、確認の中身をリリース
専用にしたもの。登録済みの全 item について次を行う。

`github:` の item がある場合だけ `gh` が要る。そろっていなければ、
pr-watch の check の手順の「前提をそろえる」と同じ進め方で、入れて
ログインまで済ませてから始める（`pypi:` だけなら何も要らない）。

1. item の `key` の形で、現在の最新版の調べ方を変える。
   - `pypi:<パッケージ名>`: PyPI の JSON API
     （`https://pypi.org/pypi/<パッケージ名>/json`）を取り、`info.version`
     を最新版とする。公開日時はその版のファイルの `upload_time_iso_8601`
     （無ければ null）、URL は
     `https://pypi.org/project/<パッケージ名>/<版>/` とする。
   - `github:<owner>/<repo>`: `gh release view --repo <owner>/<repo>`
     で最新のリリースを取り、タグ名（`tagName`）を版、`publishedAt` を
     公開日時、`url` を URL とする。
2. 状態の `releases` にある前回の記録と比べる。
   - 記録が無ければ、今回の最新版を基準として記録し、`changed` は
     false、`status` は `up_to_date` とする。
   - 記録と違う版が出ていれば `changed` を true にし、`status` は
     `released`、`summary` に「<label> の新しい版 <版> が出た」と書く。
   - 同じ版なら `changed` は false、`status` は `up_to_date`。
3. 結果は親の汎用形 `{results: [{key, changed, status, summary}]}` で
   返す。状態の更新は items と releases の全体の置き換えとして返す
   （浅いパッチ）。items 側は `last_status` / `last_summary` を今回の
   値に更新し、releases 側は対象ごとの最新版の記録に更新する。
