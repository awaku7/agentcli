# bump: patch version +1 とリリースコミット

SKILL.md の実行フロー 1)〜2) を行う。前提: prepare が完了し、ユーザーの
「実行して」の確認が取れていること。

1. `pyproject.toml` の `[project].version` を `X.Y.Z` → `X.Y.(Z+1)` に更新する。
2. 差分を確認する: `git diff -- pyproject.toml`
3. コミットする:
   - `git add -- pyproject.toml CHANGELOG.md CHANGELOG.ja.md src tests`
     （Ruff/Black の修正を含む）
   - `git commit -m "Bump version to X.Y.Z and update CHANGELOG"`
   - 状態の `changelog_skipped` が `true` の場合は、CHANGELOG を含めない:
     `git add -- pyproject.toml src tests`、
     `git commit -m "Bump version to X.Y.Z"`
4. `git rev-parse HEAD` でコミットの SHA を取得し、結果に含める。
