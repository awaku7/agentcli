# Sub-Agent ツール 設計ドキュメント

## 目的

このドキュメントは `run_sub_agent` ツールの設計と実装状況を記録する。

## 現在の実装状況（2026-10-04）

`run_sub_agent` は現在、単なる tool-use loop ではなく **Goal-driven autonomous loop**
として動作する。

実装済み:

- planner / reviewer / summarizer / patch_designer / error_analyst / translator / general
- provider/model/reasoning のサブエージェント単位上書き
- native tool calling / compatibility tool calling
- `PermissionLevel` の fail-closed enforcement: `none` はツール実行なし、`read_only` は許可されたローカル読取ツールのみ
- `propose_only` は読取ツールと `create_file` 提案のみ。提案は結果として返し、ファイルを作成・上書きしない
- native / compatibility の両経路で同じ実行時権限検査を適用し、実際の引数に応じた side-effect policy も再検査
- `max_tool_turns`: 1 Agent Round 内の LLM/tool turn 上限（既定 3）
- `max_agent_rounds`: initial round を含む自律 work round 上限（既定 3）
- 各 Agent Round 後の Goal Completion Judge
- bounded な prior assistant results + 実 Tool result evidence を完了判定へ供給
- CONTINUE feedback を次 Agent Round の prompt へ反映
- JSON retry、provider retry、timeout
- result cache、duplicate guard
- `store_key` / `load_keys` による shared context
- token/cost tracking と永続ログ
- 外部 JSON role 定義
- 循環 Sub-Agent call guard
- `run_sub_agent_chain` による順次オーケストレーション
- chain step 単位の `review` gate（approve / retry）と reviewer feedback による worker 再実行
- `parallel_group` による独立stepの並列実行（連続する同名groupをbarrier単位で実行）

終了判定の優先順位は Auto-pilot と同じ考え方を使う:

```text
completion_regex（指定時）
    ↓
completion_sentinel（有効時・この経路を排他的に使用）
    ↓
Decision Provider
    ├─ TypeSafe/OpenRouter (Jev): atomic boolean
    ├─ OpenAI Decisions: atomic predicate questions
    └─ Laya: reversed-choice consistency
    ↓ provider失敗/非対応
LLM reviewer fallback
```

Decision Provider が run 中に失敗した場合、その provider はその Sub-Agent run の残りでは
無効化し、LLM reviewer を使用する。これは Auto-pilot の run-local circuit breaker と同じ方針。

`max_rounds`、`sentinel_invalid` など COMPLETE ではない終了理由は成功結果として返さず、
`status: "blocked"` と `reason`、`partial_result` を返す。
これにより `run_sub_agent_chain(stop_on_error=true)` も未完了ステップで確実に停止する。

共通基盤:

```text
src/uagent/runtime/agent_loop.py
    judge -> continue -> complete と round-limit 制御

src/uagent/decision/goal_completion.py
    Decision Provider の typed Goal Completion contract

src/uagent/runtime/sub_agent_autonomy.py
    Sub-Agent の regex / sentinel / Decision Provider / LLM fallback policy
```

実行構造:

```text
Sub-Agent work round
    ├─ LLM
    ├─ Tool loop (最大 max_tool_turns)
    └─ final result
          ↓
Goal Completion Judge
    ├─ COMPLETE → return
    └─ CONTINUE + feedback
          ↓
次の Agent Round
          ↓
最大 max_agent_rounds
```

chain の review gate:

```text
worker
  ↓
reviewer
  ├─ approve → 次のchain step
  └─ retry + feedback
        ↓
      worker再実行
        ↓
      reviewer再評価
        ↓
      最大 review.max_retries
```

reviewer 自身も通常の `run_sub_agent` として実行されるため、Goal Completion Judge、
`max_tool_turns`、`max_agent_rounds` を使用する。retry 上限まで承認されなかった場合は
そのchain stepを `blocked` とし、`stop_on_error=true` ならchainを停止する。

review付きstepで `store_key` が指定されている場合、worker候補はreview中はshared storeへ
公開しない。reviewerが `approve` した最終候補だけをcommitするため、rejectされた候補が
後続stepから参照されることはない。

reviewerにはworkerと同じ `current_file` / `load_keys` を渡し、元資料や共有contextと照合できるようにする。
review round番号をreview taskへ含め、同一候補が再提出された場合でもduplicate guardに誤検出されないようにする。
review対象が上限サイズを超える場合は無表示で切り捨てたり分割reviewしたりせず、そのstepを明示的に `blocked` とする。
長大成果物の分割・要約・全体整合性reviewは別設計で扱う。

chain の parallel group:

```text
step A (parallel_group=research) ┐
step B (parallel_group=research) ├─ concurrently
step C (parallel_group=research) ┘
                                ↓ barrier
step D                          → sequential continuation
```

`parallel_group` は連続する同名stepだけを1つの並列batchとして扱う。結果の並びは入力順を維持する。
group内のworker/reviewerは通常の `run_sub_agent` を使い、ContextVarを明示伝搬して実行する。
循環call chainもContextVar化しているため、同じagent roleを使う兄弟stepを循環呼び出しと誤判定しない。

group内の `store_key` はworker実行中には公開せず、barrier到達後にcommitする。
同一group内で兄弟の `store_key` を `load_keys` から参照する依存は拒否し、duplicate `store_key` も拒否する。
`stop_on_error=true` では開始済み兄弟は完了まで回収するが、1つでも `error` / `blocked` があればgroupの
shared-store publicationを行わずchainを停止する。`stop_on_error=false` では成功memberだけを入力順でpublishして継続する。
現在のworker上限はgroupあたり8。

現行の権限境界では、Sub-Agent は一般の tool runner を直接呼び出さず、共通 dispatcher を経由する。
未知の permission level、許可リスト外のツール、権限ポリシーを判定できない操作は拒否する。
`read_only` の許可リストはローカルのファイル読取・解析に限定し、環境変数・共有メモリ・任意ネットワークアクセス等は含めない。

検証状況: permission gate の単体テストおよびリポジトリ全体の pytest を実行する。
対話型プロバイダを使った実環境の CLI / Web / GUI 手動 smoke test は別途必要。

旧バージョンの設計と実装計画は[履歴](../archive/SUBAGENT_DESIGN_HISTORY.md)に移した。

### 現在の残作業

- 実際のプロバイダ設定を使う CLI / Web / GUI の対話型 smoke test と、ホスト固有の確認ダイアログ経路の手動確認。
- これ以外の設計項目は、必要性が再確認されるまで新規実装タスクとして扱わない。

## 関連ドキュメント

- `src/uagent/tools/sub_agent_tool.py`: 実装コード
- `tests/test_sub_agent_*.py`: 単体テスト
- `src/uagent/docs/DEVELOP_TOOL.md`: ツールプラグインの作成方法
- `src/uagent/docs/DEVELOP_I18N.md`: 国際化対応ガイド
- [Sub-Agent Job Runtime V1 設計（実装済み・履歴）](../archive/sub-agent-job-runtime-v1.md): background Job runtime、host ownership、CLI/Web/GUI/A2A integration の実装時設計
- [Sub-Agent 権限レベルのテスト手順](../sub-agent-permissions-test.md): 実行時権限の自動テストと任意の実機検証
