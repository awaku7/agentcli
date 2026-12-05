# prepare: 作業ツリー確認・配布先判定・整形・CHANGELOG・危険操作の確認

SKILL.md の実行フロー 0)〜0-C) と「危険操作（必ず事前に確認する）」を行う。

1. `git status` が clean であることを確認する。clean でなければ中断する。
2. 配布先を自動判定する: `git remote get-url origin` の出力に `github.com` が
   含まれれば GitHub、`gitlab` が含まれれば GitLab、どちらでもなければエラーで中断。
   判定後、該当する必須環境変数がすべて設定されているか確認する
   （GitHub: `GITHUB_TOKEN`。GitLab: `GITLAB_HOST` / `GITLAB_PROJECT_ID` /
   `GITLAB_TOKEN`）。設定漏れはこの時点でエラーにする。
   このスキルでは `http_request` ツールを使用しない。外部API操作は配布
   スクリプト経由で行う。
3. Ruff/Black による自動修正: `python -m ruff check src tests --fix`、
   `python -m black src tests` を実行し、その後 `python -m ruff check src tests` と
   `python -m black --check src tests` で問題がないことを確認する。
   フォーマッタが変更したファイルも今回のリリースコミットに含める。
4. 最新のコミット履歴（`git log`）と今回の差分に基づき、`CHANGELOG.md`（英語）と
   `CHANGELOG.ja.md`（日本語）の双方に変更内容を作成または追記する。
5. 現在の `pyproject.toml` の `[project].version` を読み、patch +1 した新
   バージョンとタグ（既定: `v<新バージョン>`。入力でタグが指定された場合は
   それを使う）を決める。
6. 危険操作の確認: SKILL.md の確認文（固定）をユーザーへ提示し、「実行して」と
   返答された場合のみ `confirmed: true` を返す。返答がなければここで止める。
