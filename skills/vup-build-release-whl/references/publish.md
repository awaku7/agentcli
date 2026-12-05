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

GitHub の場合（固定テンプレ）:

```bash
python upload_whl_github.py --latest dist \
  --tag vX.Y.Z \
  --create-tag --target <COMMIT_SHA> \
  --create-release
```

- GitHub の Release 本文は既定で「直前タグとの差分」から生成される。
  入力で release_description が指定された場合は `--release-body` を使う。
- スクリプトの出力が成功を示すこと（HTTP 201 / asset upload 成功など）を
  確認する。401/403 はトークンの期限切れ・権限不足を疑う。
