# handle_findings: Codex の指摘への対応

SKILL.md の「Codex の指摘への対応」を、指定された PR について行う。

1. 現在の head に対する未解決の指摘（インラインコメントと未解決スレッド）を集める。
2. 指摘ごとにコードで確かめる。事実と違うものは直さず、理由を needs_user
   ではなく結果の根拠として残す（対応しない指摘は verified_fixes に入れない）。
3. 確かめた指摘は直す。一つの不具合を直したら同種の経路も洗い直す。
   変更は対象テストと Black / Ruff で確かめてから commit し、push する。
4. push 後、`@codex review` を投稿して再レビューを依頼し、状態の
   prs の該当エントリの codex_status を pending に戻す。
5. 設計判断が要る指摘は直さず needs_user に入れて返す。
6. マージはしない。Ready への変更もしない（ユーザーの指示がある場合を除く）。
