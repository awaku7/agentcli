# build: wheel ビルド

SKILL.md の実行フロー 4) を行う。

- `python -m pip install -U build`
- `python -m build`

`dist/` に生成された最新の `.whl` のファイル名を結果に含める。
ビルド失敗時は依存関係不足や pyproject 設定を切り分け、原因を結果に含める。
