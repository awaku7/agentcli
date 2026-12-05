# Tests (pytest)

このディレクトリには `src/uagent/tools` 配下のツール群に対する pytest ベースのテストを配置します。

## 実行方法

```bash
python -m pytest -q
```

詳細ログが必要な場合:

```bash
python -m pytest -vv
```

特定ファイルだけ:

```bash
python -m pytest -q tests/test_replace_in_file_tool.py
```

## 実行範囲と所要時間

- 修正中は、変更箇所に対応する最小のテストだけを実行します。毎回・編集ごとに全テストを起動しないでください。
- ローカルで全テストを実行するのは、ユーザーが明示的に依頼し、実行を承認した場合だけです。通常の全テストはCIに任せ、省略した場合はその旨を報告します。
- 通常の文書変更だけならMarkdown整形と `git diff --check` を確認します。
- CIは `docs/**/*.md`、ルートの `README*.md`、`AGENTS.md`、このREADMEだけの変更ではPython検証を省略します。その他の変更や差分取得失敗時は検証を実行します。prompt / skill / fixtureのMarkdownは省略対象ではありません。
- mainへのpushではPython 3.12の全テスト、PRでは変更範囲に対応するテスト（未対応変更は全テストへフォールバック）を実行します。夜間・手動実行ではPython 3.11〜3.15の全テストを実行します。
- 全テストの遅い30件はCIログで確認します。ローカルでの全テスト実行と所要時間計測は、ユーザーが明示的に依頼・承認した場合に限ります（setup / teardownを含む）。

```bash
python -m pytest -q . --durations=30
```

所要時間を根拠に待機や初期化を改善し、認証・権限取消などの回帰テストは維持します。

## 方針

- **pytest を採用**（最も一般的でモダン）
- ツールは副作用（ファイル操作・ネットワーク・コマンド実行等）が多いため、原則として以下を徹底します。
  - 一時ディレクトリ（`tmp_path`）を使い、リポジトリ配下を汚さない
  - 外部通信やOS依存機能は **モック** もしくは **条件付きスキップ**
  - 危険操作（削除・実行・上書きなど）は **dry-run / preview** を優先して検証
- テストは **AAA（Arrange-Act-Assert）** を意識し、可読性と失敗時の診断性を優先

## 依存

pytest は別途インストールしてください（例）:

```bash
python -m pip install -U pytest
```
