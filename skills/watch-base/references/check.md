# check: 見張り対象の1回分の確認

登録済みの全 item について次を行う。具体的な調べ方は対象ごとに違うため、
この土台では進め方だけを定める（実際の確認手順は、このメソッドを
差し替えた子スキルが持つ）。

1. item の `key` と `label` から対象を特定し、利用できる手段で対象の
   現在の状態を調べる。
2. 前回の `last_status` / `last_summary` と比べる。変わっていれば
   `changed` を true にし、`status` に現在の状態を表す短い文字列、
   `summary` に変化の内容を一行で入れる。変わっていなければ
   `changed` は false とし、`status` / `summary` は現在の状態を入れる。
3. 結果は全 item 分を results に入れて返す。状態の更新は items 全体の
   置き換えとして返し（浅いパッチ）、各 item の `last_status` /
   `last_summary` は今回の値に更新する。
