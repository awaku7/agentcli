---
name: release-watch
description: パッケージやリポジトリに新しい版（リリース）が出たかを見張り、出たときだけ知らせる。見張りの土台である watch-base を継承し、確認手順だけをリリース用に差し替えたもの。
license: Apache-2.0
metadata:
  uag-object-spec: "uag-object.json"
---

# 目的

パッケージやリポジトリの新しい版が出たかを見張る。見張りの骨格
（登録・前回との比較・変化だけの報告）は親スキル `watch-base` から
引き継ぎ、このスキルでは「現在の版をどう調べるか」だけを差し替える。

# 対象の表し方

見張り対象は `add_watch`（親から継承）で登録する。`key` は調べ方を
含めた次の形にする。

- `pypi:<パッケージ名>` — PyPI のパッケージ
- `github:<owner>/<repo>` — GitHub リポジトリのリリース

`label` は人間向けの名前（例: `llmcapa`）。

# 確認手順（1回分）

対象ごとに現在の最新版を調べ、前回記録した版と比べる。

- PyPI は JSON API（`https://pypi.org/pypi/<パッケージ名>/json`）の
  `info.version` が最新版。
- GitHub は `gh release view --repo <owner>/<repo>` の最新リリースが
  対象。版はタグ名とする。

新しい版が出ていれば変化として返し、状態に記録する。出ていなければ
変化なし。初めて確認する対象は、その時点の最新版を基準として記録し、
変化とはしない。

# 状態

親の `items`（見張り対象の一覧）に加えて、このスキルでは `releases`
に対象ごとの最新版の記録（key、版、公開日時、URL）を持つ。
