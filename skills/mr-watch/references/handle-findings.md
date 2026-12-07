# handle_findings: 未解決ディスカッションの指摘への対応（mr-watch による差し替え）

親 `pr-watch` の `handle_findings` の入出力の形のまま、指摘の読み取りと
返信を GitLab のディスカッションに差し替えたもの。指定された MR に
ついて行う。結果の形（verified_fixes / needs_user / pushed /
review_rerequested）も親と同じで、GitLab には再レビュー依頼に当たる
操作が無いため review_rerequested は false とする。

前提: `glab` が使えてログイン済みであること。そろっていなければ、
登録（親 `watch-base` の `add_watch`）の手順の「前提をそろえる」と
同じ進め方でそろえてから始める。

1. 未解決の指摘を集める。`glab api --paginate
   projects/<URLエンコードしたプロジェクト>/merge_requests/<iid>/discussions`
   を取り、解決可能なのに未解決（`resolved` が false）の
   ディスカッションのノートを指摘として扱う。この API は既定では
   20件ごとのページ分けで返るため、`--paginate` で全ページを取り、
   全ページを通して集める（1ページ目だけでは、21件目以降の指摘が
   対応の対象から漏れる）。
2. 指摘ごとにコードで確かめる。事実と違うものは直さず、理由を
   needs_user ではなく結果の根拠として残す（対応しない指摘は
   verified_fixes に入れない）。
3. 確かめた指摘は直す。一つの不具合を直したら同種の経路も洗い直す。
   変更は対象テストと Black / Ruff で確かめてから commit し、push する。
4. push 後、対応したディスカッションに返信する。`glab api
   projects/<プロジェクト>/merge_requests/<iid>/discussions/<ディスカッションID>/notes`
   へ、直した内容と根拠を書いたノートを POST する。状態の mrs の
   該当エントリの open_discussions は、返信後の未解決件数に更新する。
5. 設計判断が要る指摘は直さず needs_user に入れて返す。
6. マージはしない（ユーザーの指示がある場合を除く）。
