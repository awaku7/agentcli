# verify: 成功判定

SKILL.md の「成功判定（検証）」を行う。

- `git status` が clean（想定通り）
- `git push` が成功している
- `dist/` に新しい `.whl` が生成されている
- 配布結果を確認できる（GitLab: 配布スクリプトの成功出力。GitHub: `gh release view` に期待するタグ先と `.whl` asset が表示される）

すべて満たせば `all_ok: true` とし、状態の status を `finished` にする。
1つでも満たさなければ、満たさなかった項目を checks に残し、status は
変えない（再開可能な状態で止める）。
