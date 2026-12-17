# publish: tag / release / upload

SKILL.md の実行フロー 5A) / 5B) を行う。タグ名は `vX.Y.Z`、対象は `HEAD`
（実体は `git rev-parse HEAD` の commit SHA）。

GitLab の場合（固定テンプレ）:

```bash
python upload_whl_http.py --latest dist \
  --tag vX.Y.Z \
  --create-tag --tag-ref <COMMIT_SHA> \
  --ensure-release --release-ref <COMMIT_SHA> \
  --generate-description \
  --overwrite-link
```

GitHub の場合は `gh auth status` が成功し、`gh repo view --json nameWithOwner` が
`origin` のリポジトリと一致することを先に確認する。無効な `GH_TOKEN` /
`GITHUB_TOKEN` が保存済みの `gh auth` 認証を上書きしていないかにも注意する。

まず以下でタグと Release の有無を確認する:

```bash
git ls-remote --exit-code origin refs/tags/vX.Y.Z
gh release view vX.Y.Z --json tagName,targetCommitish,assets
```

既存タグがある場合は `gh api repos/{owner}/{repo}/commits/vX.Y.Z --jq .sha` で
解決先を調べ、`<COMMIT_SHA>` と異なる場合は中断する。認証・通信エラーを
「タグ/Releaseがない」と扱わない。

新しいタグと Release を同時に作成する場合:

```bash
gh release create vX.Y.Z dist/<LATEST_WHEEL>.whl \
  --target <COMMIT_SHA> \
  --generate-notes
```

タグが既にあり、その解決先が `<COMMIT_SHA>` と一致していて Release がない場合:

```bash
gh release create vX.Y.Z dist/<LATEST_WHEEL>.whl \
  --verify-tag \
  --generate-notes
```

Release が既にあり、タグ先が `<COMMIT_SHA>` と一致する場合は wheel asset を
追加・置換する:

```bash
gh release upload vX.Y.Z dist/<LATEST_WHEEL>.whl --clobber
```

- ユーザー指定の Release description は新規 Release なら `--notes-file <FILE>`、
  既存 Release なら `gh release edit vX.Y.Z --notes-file <FILE>` で設定する。
- 最後に `gh release view vX.Y.Z --json tagName,targetCommitish,assets` で
  タグ先と wheel asset を検証する。
- GitHub で 401/403 が発生したら `gh auth status` を確認する。環境変数の無効な
  トークンが保存済み認証より優先されていないか確認し、トークン値は出力しない。
- GitLab の操作と成功判定は上記の `upload_whl_http.py` のテンプレートに従う。
