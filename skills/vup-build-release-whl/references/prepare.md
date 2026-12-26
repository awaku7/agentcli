# prepare: 作業ツリー確認・配布先判定・整形・CHANGELOG・危険操作の確認

SKILL.md の実行フロー 0)〜0-C) と「危険操作（必ず事前に確認する）」を行う。

1. `git status` が clean であることを確認する。clean でなければ中断する。
1. 配布先を自動判定する: `git remote get-url origin` の出力に `github.com` が
   含まれれば GitHub、`gitlab` が含まれれば GitLab、どちらでもなければエラーで中断。
   判定後、配布先の認証を確認する（GitHub: `gh auth status` と `gh repo view`
   で対象リポジトリを確認。`GH_TOKEN` / `GITHUB_TOKEN` または保存済み `gh auth`
   認証を利用できる。GitLab: `GITLAB_HOST` / `GITLAB_PROJECT_ID` /
   `GITLAB_TOKEN`）。設定漏れ・認証不備はこの時点でエラーにする。
   このスキルでは `http_request` ツールを使用しない。GitHub は `gh` CLI、
   GitLab は `upload_whl_http.py` で配布する。
1. Ruff/Black による自動修正: `python -m ruff check src tests --fix`、
   `python -m black src tests` を実行し、その後 `python -m ruff check src tests` と
   `python -m black --check src tests` で問題がないことを確認する。
   フォーマッタが変更したファイルも今回のリリースコミットに含める。
1. 最新のコミット履歴（`git log`）と今回の差分に基づき、`CHANGELOG.md`（英語）と
   `CHANGELOG.ja.md`（日本語）の双方に変更内容を作成または追記する。
   入力の `skip_changelog` が `true` の場合はこの手順を行わず、両ファイルを
   作成・変更しない。
1. CHANGELOG の自動更新をスキップしたかを、状態の `changelog_skipped` に
   `true` / `false` で必ず記録する（bump が参照する）。
1. 現在の `pyproject.toml` の `[project].version` を読み、patch +1 した新
   バージョンとタグ（既定: `v<新バージョン>`。入力でタグが指定された場合は
   それを使う）を決める。
1. 危険操作の確認: SKILL.md の確認文（固定。スキップする場合は
   CHANGELOG の行をスキップ用の文に替える）をユーザーへ提示し、「実行して」と
   返答された場合のみ `confirmed: true` を返す。返答がなければここで止める。
