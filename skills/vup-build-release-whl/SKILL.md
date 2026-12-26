---
name: vup-build-release-whl
description: pyproject.toml の [project].version を patch +1 し、commit + push（origin/main）、wheel build の後、GitHub CLI (gh) または GitLab 配布スクリプトで最新 .whl を公開し、tag/release に紐付ける。
license: Apache-2.0
metadata:
  uag-object-spec: "uag-object.json"
---

## ※ vup-and-release-whl（runbook）を「自動実行スキル」として機械的に再現できるよう、入出力と確認手順を固定した版。

# 目的

- version up（patch +1）→ commit → push → build → GitHub/GitLab へ upload + tag + release（+ link/asset）を一括で実行する。

# 入力（このスキルがユーザーに確認すること）

任意（必要に応じてユーザーへ確認）:

- リリース対象タグ（例: `v0.3.27`）
  - 既定: `v<pyproject.tomlのversion>`
- Release description
  - 既定: 差分から生成（GitLab: `--generate-description`、GitHub: `gh release create --generate-notes`）
- CHANGELOG の自動更新をスキップするか
  - 既定: スキップしない（自動で更新する）
  - ユーザーが「CHANGELOG は飛ばして」「CHANGELOG は更新しない」のように頼んだ場合だけスキップする。頼まれていなければ、スキップするかを改めて質問しない。

# 前提（環境）

## 共通

このスキルでは `http_request` ツールを使用しない。GitHub の配布操作は GitHub CLI (`gh`) で行い、GitLab の配布操作は `upload_whl_http.py` で行う。

必要ツール:

- git
- python
- `python -m build`
- `python -m ruff`
- `python -m black`
- `mdformat`（Markdown ファイルの必須再整形）
- GitHub配布の場合は `gh`（GitHub CLI）

## GitLab へ配布する場合

必須環境変数:

- `GITLAB_HOST`
- `GITLAB_PROJECT_ID`
- `GITLAB_TOKEN`

任意:

- `GITLAB_GENERIC_PACKAGE_NAME`（既定 `uag`）
- `GITLAB_GENERIC_VERSION`（通常不要。wheel名から自動抽出）

## GitHub へ配布する場合

認証要件:

- `gh auth status` が成功し、対象リポジトリに Release と contents を書き込める認証であること。
- 認証は `GH_TOKEN` / `GITHUB_TOKEN` 環境変数、または `gh auth login` で保存した認証を使用できる。`GITHUB_TOKEN` の設定は必須ではない。
- `gh` は環境変数のトークンを保存済み認証より優先する。環境変数トークンが無効で保存済み認証を使う場合は、値を表示せず、そのコマンド環境から `GH_TOKEN` / `GITHUB_TOKEN` を外して `gh auth status` を再確認する。

リポジトリ名は `git remote get-url origin` から自動取得する。
`GITHUB_REPO` は使用しない。`gh repo view --json nameWithOwner` の結果が `origin` のリポジトリと一致することを確認する。

# 危険操作（必ず事前に確認する）

このスキルはリモートへ変更を加えます。実行前に必ず次をユーザーへ提示し、
**「実行して」** と返答された場合のみ続行する。

確認文（固定）:

- 最新のコミット履歴に基づき、`CHANGELOG.md`（英語版）および `CHANGELOG.ja.md`（日本語版）の変更履歴を自動で更新/新規作成します
  - スキップする場合は、この行の代わりに「CHANGELOG の自動更新をスキップします（`CHANGELOG.md` / `CHANGELOG.ja.md` は変更しません）」と提示する
- `pyproject.toml` の version を更新するか確認します
- *ユーザーが希望する場合のみ* patch +1 と合わせて変更履歴（CHANGELOG）ファイルを commit します（スキップする場合、CHANGELOG は commit に含めません）
- `origin/main` に push します
- wheel をビルドします（`python -m build`）
- 配布先（GitHub/GitLab）へ最新 whl をアップロードします
- tag `vX.Y.Z` を `HEAD` に作成します
- Release `vX.Y.Z` を作成/存在確認し、成果物を紐付けます
  - GitLab: Release asset link を追加（同名リンクがあれば上書き）
  - GitHub: GitHub CLI (`gh`) で Release asset（whl）をアップロード（同名assetがあれば置き換え）

# 実行フロー（固定）

## 0) 作業ツリー確認

- `git status` と `git diff` を確認し、変更の内容と対象を把握する。
- clean なら次へ進む。
- dirty の場合、今回のリリースに含めることをユーザーが明示的に承認した変更だけを対象にできる。ユーザーがそれらを先にコミットして続行するよう指示した場合は、差分をレビューし、`git add -- <承認済みの相対パス...>` で承認範囲内の変更のみをステージして、英語のコミットメッセージで専用のコミットにする。その後 `git status` が clean であることを確認してから次へ進む。
- 無関係・未追跡・内容が曖昧な変更は含めず、上書き・破棄・退避もしない。承認範囲を特定できない場合は停止してユーザーに確認する。

## 0-A) 配布先の自動判定

git remote origin の URL から配布先を自動判定する（「入力」欄から削除し、確認不要にした）。

判定ルール:

1. `git remote get-url origin` の出力に `github.com` が含まれる → **GitHub**
1. 上記以外で `gitlab` が含まれる → **GitLab**
1. どちらでもない → エラー（スキル中断）

必要に応じて、判定後に該当する認証が使えることを確認する（GitHub は `gh auth status` と対象リポジトリ、GitLab は必須環境変数）。認証・設定漏れはこの時点でエラーにする。

## 0-B) Ruff/Black による自動修正

- バージョン更新・CHANGELOG作成より前に、全 Python コードを自動修正する。
- `python -m ruff check src tests --fix`
- `python -m black src tests`
- 自動修正後に、次のコマンドで問題がないことを確認する。
  - `python -m ruff check src tests`
  - `python -m black --check src tests`
- フォーマッタが変更したファイルも、今回のリリースコミットに含める。

## 0-C) CHANGELOGの自動作成/更新

- スキップを頼まれた場合は、この手順を行わず、`CHANGELOG.md` / `CHANGELOG.ja.md` を作成・変更しない。新しい版の項目がなくても失敗とせず、最後の報告でスキップしたことを伝える。
- 最新のコミット履歴（`git log`）および今回の追加機能（差分）に基づき、`CHANGELOG.md`（英語）および `CHANGELOG.ja.md`（日本語）の双方に変更内容（バージョンアップに含む全変更点）を自動で作成または追記する。

## 0-D) Markdown ファイルの必須再整形

- この実行で変更または作成した Markdown ファイル（CHANGELOG、SKILL、その他を含む）は、コミット前に必ず `mdformat_check` ツールを `fix=true` で実行して再整形する。
- 再整形後、同じ対象を `fix=false` で再検査し、すべて成功することを確認する。`git diff --check` も実行する。
- 再整形後の差分を確認し、意図しない変更があれば内容をレビューする。mdformat が失敗または利用できない場合は、失敗を無視してコミット／pushせず停止する。

## 1) patch version +1

- `pyproject.toml` の `[project].version` を `X.Y.Z` → `X.Y.(Z+1)` に更新。
- 差分確認: `git diff -- pyproject.toml`

## 2) commit

- `git add -- pyproject.toml CHANGELOG.md CHANGELOG.ja.md src tests`（Ruff/Blackの修正を含む）。この実行でスキルファイルも変更した場合は、そのファイルも追加する。
- `git commit -m "Bump version to X.Y.Z and update CHANGELOG"`
- CHANGELOG の自動更新をスキップした場合は、`git add -- pyproject.toml src tests` とし、`git commit -m "Bump version to X.Y.Z"` とする。

## 3) push

- `git push origin main`

## 4) build

- `python -m pip install -U build`
- `python -m build`

## 5A) tag/release/upload（GitLab）

- tag名: `vX.Y.Z`
- ref: `HEAD`（実体は `git rev-parse HEAD` の commit SHA）

実行コマンド（テンプレ・固定）:

```bash
python upload_whl_http.py --latest dist \
  --tag vX.Y.Z \
  --create-tag --tag-ref <COMMIT_SHA> \
  --ensure-release --release-ref <COMMIT_SHA> \
  --generate-description \
  --overwrite-link
```

## 5B) tag/release/upload（GitHub）

- tag名: `vX.Y.Z`
- target: `HEAD`（実体は `git rev-parse HEAD` の commit SHA）
- `gh auth status` が成功し、`gh repo view --json nameWithOwner` が `origin` のリポジトリを示すことを確認する。
- リモートタグの有無は `git ls-remote --exit-code origin refs/tags/vX.Y.Z` で調べる。既存タグがある場合は `gh api repos/{owner}/{repo}/commits/vX.Y.Z --jq .sha` で解決先を確認する。既存タグが `<COMMIT_SHA>` と異なる場合は中断し、タグを移動・上書きしない。
- `gh release view vX.Y.Z --json tagName,targetCommitish,assets` で Release の有無を確認する。認証・通信エラーを「Releaseがない」と扱わない。
- Release がなくタグもない場合は `gh release create` で指定した commit SHA にタグを作成する。タグが既にあり、その解決先が `<COMMIT_SHA>` と一致する場合は `--verify-tag` を付けて Release を作る。Release が既にある場合もタグの解決先が一致することを確認する。
- 同名 wheel asset が既にある場合は `gh release upload --clobber` で置き換える。既存 Release のタグ先が異なる場合は中断する。

新しいタグと Release を同時に作成する場合のコマンド:

```bash
gh release create vX.Y.Z dist/<LATEST_WHEEL>.whl \
  --target <COMMIT_SHA> \
  --generate-notes
```

既存タグ（解決先が `<COMMIT_SHA>` と一致）に Release を作成する場合:

```bash
gh release create vX.Y.Z dist/<LATEST_WHEEL>.whl \
  --verify-tag \
  --generate-notes
```

既存 Release に wheel を追加・置換する場合:

```bash
gh release upload vX.Y.Z dist/<LATEST_WHEEL>.whl --clobber
```

- `--generate-notes` は GitHub の差分から本文を生成する。ユーザーが Release description を指定した場合は、新規作成時に `--notes-file <FILE>`、既存 Release 更新時に `gh release edit vX.Y.Z --notes-file <FILE>` を使う（`--generate-notes` と併用しない）。
- `gh release view vX.Y.Z --json tagName,targetCommitish,assets` で作成結果と wheel asset を検証する。

# 成功判定（検証）

- `git status` が clean（想定通り）
- `git push` が成功
- `dist/` に新しい `.whl` が生成されている
- 配布結果を確認する（GitLab: 配布スクリプトの成功出力。GitHub: `gh release view` に期待するタグ先と `.whl` asset が表示される）

# 失敗時のよくある原因

- GitLab: 401 Unauthorized / invalid_token: `GITLAB_TOKEN` の期限切れ。新しい token を発行して環境変数を更新。
- GitHub: `gh auth status` が失敗する場合はログイン状態・権限を確認する。無効な `GH_TOKEN` / `GITHUB_TOKEN` が保存済み `gh` 認証を上書きしていないか確認する。必要な権限は Release 作成と contents 書き込み（fine-grained token では contents: write）。
- push 失敗: 権限、ブランチ保護、ネットワーク。
- build 失敗: build依存関係不足、pyproject設定。
