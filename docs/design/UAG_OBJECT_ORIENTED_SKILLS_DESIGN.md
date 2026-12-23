# UAG Object-Oriented Agent Skills 設計書

- **文書状態**: 実装済み（`skill_object` ツールから利用できる。使い方は[利用ガイド](../OBJECT_SKILLS_GUIDE.md)を参照）
- **作成日**: 2026-10-18
- **改訂**: 2026-11-27 — 継承・インターフェース・オーバーライドを初期仕様に含める（§5.5、§13）
- **対象**: UAG / `awaku7/agentcli`
- **基本方針**: 既存 Agent Skills および UAG 独自仕様との完全な後方互換性を保持し、オプトインでオブジェクト指向機能を追加する。

## 1. 目的と結論

従来の Agent Skill は、`SKILL.md` に書かれた説明と実行手順をLLMが読み込んで使う形式である。UAGはすでにSkillの一覧、読み込み、検証、インストール、`allowed-tools` によるツールのロード・保持、セッションへのSkill指示注入、Skillの審査・有効化を持つ。

これらを再実装せず、**「Skill定義」「実行中のSkillインスタンス」「公開メソッド」「インスタンス固有状態」**を追加する。継承（単一継承）・インターフェース・オーバーライドも初期仕様に含める（§5.5）。合成（Skillから別Skillを呼ぶ）はその次の段階で対応する。多重継承は採用しない。

最重要要件は**既存の `SKILL.md` に一文字も変更を加えず、従来の実行結果・外部API・CLI操作を変えない**ことである。

## 2. 調査した既存実装と標準仕様

### 2.1 Agent Skills標準

- 必須ファイルは `SKILL.md` のみ。`name` と `description` は必須。
- `metadata` は文字列キー・文字列値のマッピング。`allowed-tools` は実験的な項目。
- Skillディレクトリには追加ファイルを任意に配置可能。
- プログレッシブ・ディスクロージャ（一覧→本文→参考ファイルの順に必要時だけ読む）を採用。

公式: https://agentskills.io/specification

### 2.2 UAG実装で確認できた既存機能

| 実装 | 現状 | 設計上の扱い |
|---|---|---|
| `tools/agent_skills_shared.py` | `SKILL.md`パース、標準フィールド検証、参考ファイルのパス検査 | 変更を最小限にし、新しい仕様の検証を別モジュールへ分離 |
| `tools/skills_list_tool.py` | frontmatterのみでSkillを列挙 | 従来の出力を変えない |
| `tools/skills_load_tool.py` | 本文読込と`allowed-tools`に記載されたツールのロード・保持 | 従来の挙動を変えない |
| `tools/skill_history.py` | 実行中Skillのツール保持・解除、`finish_skill` | 既存APIを保持 |
| `tools/_tool_load_util.py` | ツール保持がプロセス共有の辞書（ツール名→理由） | 複数インスタンス対応のため「所有者付き保持」を追加 |
| `util_message.py`, `util_cmd_session.py` | `[SKILL]` systemメッセージ、`:skills`・解除 | 変更せず並行利用可能にする |
| `runtime/skill_lifecycle.py` | draft/reviewed/enabled/improved/deprecated のSkill定義ライフサイクル | **Skill実行インスタンスの状態**とは分離 |
| `runtime/session_store.py` | SQLiteによるセッション、ツール呼び出し等の保存 | インスタンス状態を同じセッションIDに関連付ける |
| `runtime/policy_engine.py` | 統一権限判定（allow/confirm/deny） | 既存の実行経路で評価を受ける |

コード参照: https://github.com/awaku7/agentcli

### 2.3 外部の先例

Microsoft Agent Frameworkにはクラスベースの `ClassSkill` / `AgentClassSkill<T>` が存在する。ただし、これはUAGの実行時インスタンス仕様をそのまま提供するものではない。設計上は概念を参考にし、UAGの独自ランタイムで実現する。

参考: https://learn.microsoft.com/en-us/agent-framework/agents/skills

## 3. 完全互換性の定義（必須条件）

以下の条件を満たさない変更は受け入れない。

1. **旧Skillを無変更で動かす**: `uag-object.json` がない既存Skillは、従来と同じ読み込み・表示・実行・終了動作をする。
2. **既存APIを壊さない**: `skills_list`、`skills_load`、`skills_validate`、`skills_read_file`、`:skills`、`:skills status`、`:skills clear`、`finish_skill` の入力・出力・副作用を維持する。
3. **既存の独自項目を維持する**: `version`、`inputs`、`outputs` など既存Skillが使用している追加frontmatterを削除・解釈変更しない。
4. **ツール運用を維持する**: `allowed-tools` の従来のツールロード・保持・解除を変更しない。新機能の保持管理と共存させる。
5. **標準仕様を壊さない**: 新規オブジェクト型Skillも標準仕様に準拠した`SKILL.md`を持つ。UAG外では通常の手順書型Skillとして読める。ただしUAG独自のオブジェクト動作が他製品で実行できることまでは保証しない。
6. **段階的読み込みを維持する**: 一覧表示時にメソッド本文や参考ファイルを一括読み込みしない。
7. **オプトイン**: 明示的なマーカーがないSkillは新しいランタイムに自動変換・自動生成しない。初期リリースでは新機能の設定も既定無効。
8. **ローカライズを維持する**: 既存38言語のメッセージ体系を破壊しない。新規のユーザー向け文字列は既存i18n方式へ追加する。
9. **異常系も互換**: 新機能定義が不正であっても、従来の `skills_list` / `skills_load` の成功可否・戻り値は変更せず、新機能の操作だけを明示的エラーにする。
10. **各エントリーポイント共通**: CLIのみ別実装にせず、CLI / GUI / Web / A2A から共通APIを利用する。

### 3.1 拡張仕様の配置方法

**推奨: 標準の `metadata` で関連付けた独立ファイル。** 当初候補だった任意のトップレベル `x-uag` よりも、厳格な外部バリデータに対する互換性を確保しやすい。

```text
python-review/
├── SKILL.md
├── uag-object.json         # UAG固有の定義。無くても正常なSkill
└── references/
    ├── analyze.md
    ├── verify.md
    ├── state.schema.json
    ├── analyze.input.schema.json
    ├── analyze.output.schema.json
    ├── analyze.state-update.schema.json
    ├── verify.input.schema.json
    ├── verify.output.schema.json
    └── verify.state-update.schema.json
```

```yaml
# SKILL.md の YAML frontmatter（拡張を利用するSkillのみ）
---
name: python-review
description: Pythonコードのレビューと検証を支援する
allowed-tools: "git_ops run_tests lint_format"
metadata:
  uag-object-spec: "uag-object.json"
---
```

このあとには従来どおりMarkdown本文を書く。UAG非対応環境でも、本文を読めば通常のレビュー手順を実行できるように記述する。**既存Skillにこのフィールドを追加する必要はない**。

拡張マーカーがないファイルをUAGが勝手に検出・実行しない。`uag-object.json` のパスはSkillルート配下のみ許可し、絶対パス、`..`、シンボリックリンク経由のルート外参照を拒否する。

ただし例外が1つある。オブジェクト化された子Skillが `extends` でマニフェストを持たないSkillを名指しした場合に限り、そのSkillは §5.5 の暗黙の定義を持つものとして継承の親になれる。名指しされていない通常のSkillの読み込み・実行は従来どおりであり、この例外でオブジェクトとして検出・実行されることはない。

## 4. オブジェクトモデル

| OOPの概念 | UAGの概念 | 意味 |
|---|---|---|
| クラス | Skill定義 | `SKILL.md` + 拡張マニフェスト |
| インスタンス | SkillInstance | セッションに属する個別の実行オブジェクト |
| 公開メソッド | SkillMethod | 入出力スキーマを持つ呼び出し可能な操作 |
| 可視性 | `visibility`（既定は `public`） | `public` は外部から呼び出し可能、`protected` は継承した子からのみ、`private` は定義したSkillの中だけ（§5.5） |
| カプセル化 | Private state | 他のSkillから直接書き換えられない状態 |
| コンポジション | `skill`メソッド | 別Skillの操作を明示的に呼び出す（後続） |
| 継承 | `extends`（単一継承） | 親Skillのメソッド・状態・ツール宣言を引き継ぐ |
| インターフェース | `implements`（複数可） | メソッド名と入出力スキーマの契約。定義ファイルはSkillフォルダ内に置く |
| オーバーライド | 同名メソッドの再宣言 | 入出力スキーマは親と同一とし、実装（本文・ツール・状態更新）だけを差し替える |

### 4.1 定義とインスタンスを分ける

```text
SkillDefinition(name, version, definition_hash)
    ├── methods
    ├── state_schema
    └── declared_tools
         |
         | create(session_id)
         v
SkillInstance(instance_id, session_id, state_revision)
    ├── private state (JSON)
    ├── method calls
    ├── tool leases
    └── status (created/active/finished/failed/cancelled)
```

同一のSkill定義から複数のインスタンスを作れる。状態は`session_id`と`instance_id`の組で分離される。これによりルームAのレビュー状態がルームBに漏れない。

既存 `SkillLifecycleManager` の `enabled` 等は**インストール済みSkill定義の審査状態**であり、ここで追加する `active` 等は**実行インスタンスの状態**である。相互に流用しない。

## 5. 宣言仕様 v1（案）

```json
{
  "schema": "uag-object-skill/v1",
  "instance": {
    "scope": "session",
    "persistence": "session-store"
  },
  "state": {
    "schema": "references/state.schema.json",
    "initial": {
      "targets": [],
      "findings": [],
      "verification": null
    }
  },
  "methods": {
    "analyze": {
      "description": "差分を調査して問題点を抽出する",
      "kind": "prompt",
      "source": "references/analyze.md",
      "input_schema": "references/analyze.input.schema.json",
      "output_schema": "references/analyze.output.schema.json",
      "state_update_schema": "references/analyze.state-update.schema.json",
      "tools": ["git_ops"]
    },
    "verify": {
      "description": "Black・Ruff・関連pytestを検証する",
      "kind": "prompt",
      "source": "references/verify.md",
      "input_schema": "references/verify.input.schema.json",
      "output_schema": "references/verify.output.schema.json",
      "state_update_schema": "references/verify.state-update.schema.json",
      "tools": ["run_tests", "lint_format"]
    }
  }
}
```

`methods` のキーはメソッド名である。各メソッドは `visibility`（`public` / `protected` / `private`、既定は `public`）を持ち、外部から呼び出せるのは `public` だけである（規則は §5.5）。`kind: prompt` は既存LLMの実行経路を利用する。メソッド実行時には対象Skillの手順とインスタンス状態（スキーマで許可された部分）を入力として渡す。構造化した結果を取得し、明示された状態変更だけを検証・適用する。

### 5.1 メソッドの入出力・状態更新スキーマ（v1の必須契約）

- `input_schema` / `output_schema` はすべてのv1メソッド（可視性を問わない）に**必須**。前者は `call(inputs=...)` の引数、後者は構造化された `result` のJSON Schemaを指す。引数を取らないメソッドにも空オブジェクトを許可するスキーマを明示する。呼び出し前に入力を、成功扱いする前に結果を検証する。
- スキーマファイルの代わりに `"void"` と書ける。`input_schema` の void は「キーを許さない空オブジェクト」、`output_schema` の void は「戻り値なし（`null`）」を表す固定のスキーマとして扱い、オーバーライドの同一性照合でもその内容で比べる。
- `state_update_schema` は**状態更新を行うメソッドのみ必須**。状態を変更しないメソッドでは省略する。省略時に `state_update` が返された場合は拒否する。`state_update_schema` に `"void"` と書いた場合も「状態を変更しない」固定のスキーマ（キーを許さない空オブジェクト）として扱う。
- いずれもSkillルート内のJSON Schemaファイルへの相対パス。v1ではJSON Schema Draft 2020-12を採用する。検証には `jsonschema` ライブラリを用い、`pyproject.toml` の `core` extras（`pyyaml` と同じ区分）に依存として追加する。自前の部分的な検証実装は作らない（仕様との食い違いが静かに残るのを避けるため）。ローカルの `$ref` （同一ファイル内とSkillルート内の相対ファイル）のみ許可し、ネットワーク参照、絶対パス、ルート外参照を拒否する。全参照を事前に解決・検証し、循環とファイル容量に上限を設ける。
- `prompt` 型のLLM応答は `{"result": {...}, "state_update": {...}}` を構造化出力として受け取る。`result` は `output_schema`、存在する `state_update` は `state_update_schema` と更新後の完全な `state.schema` の両方で検証する。未定義フィールド、必須項目不足、型不一致、検証不能な出力は `METHOD_FAILED` とし、状態を**更新しない**。
- 状態更新は宣言されたキーのみを変更する浅いパッチ（トップレベルキーの置換、未指定キーは維持、削除はv1では禁止）とする。取得した `state_revision` に対しCASで単一トランザクションとして適用し、競合時には `REVISION_CONFLICT` を返す。LLMが直接保存状態を書き換えることは認めない。
- 将来の `tool` 型は `input_schema` に検証済みの値だけを宣言的な引数マッピングで既存ツールのJSON Schemaに渡す。任意式評価・プロンプト文字列の実行は許可しない。 `skill` 型も子Skillの入力・出力スキーマを双方で検証する。
- PR1で上記3フィールドの存在、スキーマ構造・参照、型、状態更新の宣言を検証する。実行時の入出力・状態更新検証はメソッド呼び出しを実装するPR3で実施し、PR2では永続化・CASを整備する。

### 5.2 メソッドの種類

| 種類 | 役割 | 導入段階 |
|---|---|---|
| `prompt` | LLMにSkill固有の手順を実行させる | 最初の実行版 |
| `tool` | 既存のFunction Call/MCPアダプターへ構造化引数を渡す。ツールの直接呼び出しは禁止 | 次段階 |
| `skill` | 別Skillの公開メソッドを呼ぶ。合成用 | 合成段階 |

`tool` 型は任意のPythonを評価・実行する形式にしない。入力からツール引数へのマッピングは宣言的で、入力スキーマとツールスキーマの検証後、**既存の実行ルーター**へ送る。セキュリティを迂回する `import` や `eval` は認めない。

### 5.3 実行API（擬似コード）

以下は**設計上のAPIであり、現行UAGに実装されていない**。

```python
instance = skill_object.create(skill="python-review", session_id=session_id)
result1 = skill_object.call(instance.id, "analyze", inputs={"target": "PR #123"})
result2 = skill_object.call(instance.id, "verify", inputs={})
state = skill_object.get_state(instance.id)
skill_object.finish(instance.id)
```

MVPでは一つのランタイムサービス `SkillObjectRuntime` に `create / list_methods / call / get_state / finish` をまとめる。LLM公開ツールを何個増やすかは別途判断し、既存 `skills_*` に破壊的変更を加えない。

### 5.4 メソッドの戻り値

成功例（概念）:

```json
{
  "ok": true,
  "instance_id": "<uuid>",
  "method": "analyze",
  "status": "active",
  "state_revision": 2,
  "result": {"summary": "差分の調査を完了"}
}
```

失敗時も例外メッセージを非構造化のまま返さず、機械判定可能な `error.code` を返す。想定: `SKILL_NOT_FOUND`, `OBJECT_SPEC_INVALID`, `METHOD_NOT_FOUND`, `ACCESS_DENIED`, `DEPENDENCY_UNAVAILABLE`, `REVISION_CONFLICT`, `DEFINITION_CHANGED`, `METHOD_FAILED`, `CANCELLED`。

PR2 の実装で追加したコード（インスタンス管理まわり）: `INSTANCE_NOT_FOUND`（対象インスタンスが無い）、`INSTANCE_NOT_WRITABLE`（終端状態のインスタンスへの書き込み）、`STATE_TOO_LARGE`（§6 の 64KiB 上限超過。作成時と更新時の両方）、`INVALID_STATE`（状態が JSON オブジェクトでない、または直列化できない）。

PR2 の段階ではメソッド実行（`call()`）が無いため、インスタンスは `created` のまま止まる。`finish()` は `created` と `active` の両方から `finished` への遷移を受け付ける（§6.2 の遷移図に `created -> finished` の辺は無いが、この段階で唯一の終了操作が `finish()` のため）。`created -> active` への遷移は PR3 で最初の `call()` が担う。

PR3 の実装で追加したコード（メソッド実行まわり）: `INVALID_INPUT`（呼び出し引数がメソッドの `input_schema` に合わない。`OBJECT_SPEC_INVALID` は定義自体の不正に使うため、呼び出し側の引数不正にはこちらを使う）、`METHOD_NOT_IMPLEMENTED`（この段階では実行しない `tool` / `skill` 種別のメソッド呼び出し）。終端状態のインスタンスへの `call()` は PR2 の `INSTANCE_NOT_WRITABLE` を使う。PR3 の `call()` はプロンプト実行そのものを注入された実行関数（executor）に委ねる。既存のターン実行（CLI/Web のラウンドループや A2A の `run_once`）はプロセス全体の会話に結び付いており、メソッド単位・構造化出力の契約にそのまま流用すると並行した実行系を増やすことになるため、この段階では既定の executor を持たず、未設定の場合は `DEPENDENCY_UNAVAILABLE` とする。executor の中でのツール利用は必ず既存のツール実行経路を通すこと（ポリシー・`human_ask`・Sandbox の検査を迂回しない）。

PR4 の実装で追加したコード（合成まわり）: 検証側の issue コードとして `composition_target_not_found`（対象Skillが見つからない、対象がオブジェクト定義を持たない、または `target` 自体が宣言されていない）、`composition_target_method_invalid`（対象メソッドが無い、または `public` でない）、`composition_cycle`（合成グラフの循環。自己参照も含む）。実行側のエラーコードとして `COMPOSITION_CYCLE`（各インスタンスが定義を固定しているため、検証時点では存在しなかった循環が固定済み定義の組み合わせで実行時に現れた場合）、`CALL_DEPTH_EXCEEDED`（呼び出し深度の上限8の超過）、`CALL_LIMIT_EXCEEDED`（トップレベルの呼び出し1件あたりの子呼び出し総数64の超過）。実行時に対象Skillが見つからない場合は `METHOD_NOT_FOUND`、対象がオブジェクト定義を持たない場合は子インスタンス作成時の `OBJECT_SPEC_NOT_DECLARED`、対象メソッドが無い・非公開の場合は子の `call()` 自身の `METHOD_NOT_FOUND` / `ACCESS_DENIED` を使う（委譲は通常の作成・呼び出し経路を通るため、コードもその経路のものになる）。

PR4 の実装で追加した本番プロンプト実行と LLM 向けツール面: 本番 executor は `runtime/skill_object_executor.py` の専用モジュールとし、SubAgentRunner は流用しない（その読み取り中心の権限モデルがメソッドの宣言ツールを黙って縮めてしまうこと、完了判定サイクルと重複呼び出しガードがメソッド実行には不要なことによる）。executor はメソッドの宣言ツールと完全に一致するツールだけを LLM に提示し、宣言外のツール呼び出しはディスパッチせず「利用できない」旨をツール結果として返す。ツール実行はすべて既存ルーター（`uagent.tools.run_tool`）経由とし、ポリシー・`human_ask`・Sandbox の検査を迂回しない。プロバイダー対応はサブエージェントと同じ分割（OpenAI 互換はネイティブ Function Calling、openai/azure は有効時に Responses API、gemini/vertexai/claude/grok はテキスト形式の互換呼び出し）とし、SubAgentRunner のメソッド自体は役割・権限・ジョブ機構に結び付いているため流用せず、同じ SDK 呼び出しで等価に実装した（Responses API のリクエスト構築とレスポンス解析は共有モジュールを流用）。上限はモジュール定数で、ツールターンは1メソッド呼び出しあたり16回（`MAX_TOOL_TURNS`）、全体の実時間は300秒（`EXECUTOR_TIMEOUT_SECONDS`）。キャンセルはホストの `ToolCallbacks.is_cancelled` をラウンド間と各ツール実行前にポーリングし、`CancelledError` で伝える（サブエージェントのジョブ状態には依存しない）。出力・状態更新スキーマはインスタンスのスナップショットから固定済みのものを読み、プロンプトに引用する（ストアが無い場合は契約文のみで誘導し、検証はランタイム側が担う）。LLM 向けの面は `tools/skill_object_tool.py` の単一ツール `skill_object`（`tool_level: 1` のオンデマンド読み込み）とし、`action`（create/list_methods/call/get_state/finish）で切り替える。ランタイムは呼び出しごとに現在のコールバックから構築し（セッション切替後の古いストアを掴まないため）、executor も同じコールバックで組み立てる。エラーコードと標準封筒 `st` の対応は INVALID_INPUT→args、ACCESS_DENIED→perm、CANCELLED→cx とし、それ以外は err として `d.error_code` にコードを残す。環境フラグによる機能ゲートは設けない（ツールはオンデマンド読み込みであり、オブジェクト仕様自体がマニフェストによるオプトインのため）。ツール面は create 以外の全 action で、対象インスタンスの `session_id` が現在のコールバックのセッションと一致することを実行前に確かめ、不一致は `ACCESS_DENIED` とする（ランタイム自体は作成後のセッションを問わない作りのため、現在のセッションを持つツール面が所有権を守る。セッションが無い場合は確かめようがないので fail-closed とする）。キャンセルはプロバイダー応答の後・結果を受け入れる前にも再確認し、応答中にキャンセルが入ったら状態更新を成功として保存しない。互換形式では、正しい構造の最終 JSON（`result` を含む）が返ったら本文中のツール呼び出し形式の走査より先にそれを受け入れる（結果文字列の中の関数風の文字列をツール要求と誤読しないため）。Gemini / Vertex AI のタイムアウトは `GenerateContentConfig` の項目ではなく `HttpOptions`（ミリ秒）で渡す（SDK が前者を余分な項目として弾くため）。プロバイダー振り分けは名前ではなく `make_client` が実際に返したトランスポートに従う: openrouter / deepseek で Messages API（`UAGENT_<PROVIDER>_API=messages`）が選ばれている場合は Messages クライアントが返るため互換形式のテキスト経路に回し、`messages.create` で呼ぶ（判定はクライアント生成側と同じ `provider_messages_api_enabled` を使う）。Grok の既定クライアントは xAI SDK（`chat.create(...).sample()`）であり OpenAI 互換面を持たないため、`llm_grok.simple_xai_chat` 経由で呼ぶ（OpenAI トランスポートを明示選択した場合は従来の互換経路のまま）。互換形式のツール呼び出しの引数は単一の JSON オブジェクト（`name({"arg": ...})`）を正とし、配列・入れ子オブジェクト・括弧やエスケープを含む文字列をそのまま保持する（従来のスカラー形式 `name(arg="value", arg=123)` も後方互換として受理する）。宣言ツールはオンデマンド読み込みであり、新しいセッションでは `get_tool_specs()` に現れない（ランタイムのリースは参照数えるだけで読み込まない）ため、ネイティブ経路ではスキーマを集める前に未読み込みの宣言ツールを `tool_load` と同じ `enable_single_tool` で読み込む（読み込めないツールは不在のままとなり、実行は従来どおりルーター側で失敗する。Sandbox モードではホストプラグインを読み込まないため、この読み込みは行わない）。推論モデル（DeepSeek 等）がツール呼び出しと一緒に返す `reasoning_content` は、そのアシスタントメッセージに付けて履歴へ戻す（ツール呼び出しターンの `reasoning_content` を欠くと次のリクエストが API 側で弾かれるため。`providers/llm_deepseek.py` の規則と同じ）。Responses 経路では、共有リクエストビルダーが環境設定（`UAGENT_OPENAI_WEB_SEARCH=1`）で追加するホスト型ツール（`web_search`）を取り除き、宣言ツールから作られた function ツールだけを送る（ホスト型ツールはサーバー側で実行され、宣言名チェックでは止められないため、そのまま送るとメソッドのツール上限を黙って超えてしまう）。ただしビルダーはホスト型ツールを足すときに宣言済みのローカル `search_web` を差し替えで落とすため、ホスト型を取り除いた結果その宣言ツールまで消える場合は、宣言スペックから function ツールを組み直して戻す（宣言済みの検索手段を環境設定が消してしまわないため）。Chat Completions 経路のトークン上限パラメーター（`max_tokens` / `max_completion_tokens`）と推論モデルへの `temperature` 省略は、別々の問いとして共有ヘルパー `llmcapa_util.openai_uses_max_completion_tokens()` / `openai_is_reasoning_model()` で判定する（gpt-6 系など対応済み推論モデルを独自の家族判定で取りこぼし、合わないパラメーターを送って失敗するのを避けるため。互換経路・サブエージェントと同じ判定）。互換経路では API のツール欄で定義を渡せないため、宣言ツールの説明と引数スキーマ（`TOOL_SPEC` の description / parameters）をプロンプトの「利用できるツール」節に引用する（ネイティブ経路と同じ `_declared_tool_specs` で集め、オンデマンドの宣言ツールはここでも読み込む。名前だけでは `git_ops` のようなツールの引数名・型をモデルが推測するしかなくなるため。スペックが得られない宣言ツールは名前だけの記載に留める）。

super の実装で追加したコード（検証側の issue コード）: `super_marker_duplicate`（1つの本文に `{{super}}` 行が2つ以上ある）、`super_without_parent`（差し込む親実装が無い本文に `{{super}}` がある。チェーンの途中の祖先についても同じ）。展開は固定済みスナップショットのバイト列からのみ行い、実行時にマーカーを解決できない場合は `OBJECT_SPEC_INVALID` として失敗させる（§5.6）。

### 5.5 継承・インターフェース・オーバーライド

```json
{
  "schema": "uag-object-skill/v1",
  "extends": "python-review-base",
  "implements": ["review-contracts:interfaces/review.json"],
  "state": {
    "add": {
      "schema": "references/state-add.schema.json",
      "initial": { "lint_score": null }
    }
  },
  "methods": {
    "verify": {
      "source": "references/verify-strict.md",
      "tools": ["run_tests", "lint_format"],
      "state_update_schema": "references/verify.state-update.schema.json"
    }
  }
}
```

（`extends` は単一継承のみで多重継承は不可。`implements` は複数可。`state.add` には親の状態への追加分だけを書く。オーバーライドした `verify` に `input_schema` / `output_schema` を書かないのは親と同一の意味で、書く場合は親と同一でなければならない。）

```json
{
  "schema": "uag-object-interface/v1",
  "methods": {
    "analyze": {
      "input_schema": "analyze.input.schema.json",
      "output_schema": "analyze.output.schema.json"
    },
    "verify": {
      "input_schema": "verify.input.schema.json",
      "output_schema": "verify.output.schema.json"
    }
  }
}
```

（インターフェース定義ファイルは、どれかのSkillフォルダ内に置く。）

規則:

- **継承は単一継承のみ**とする。`extends` は通常のSkill解決で得た正規化済みSkillパスに固定し、継承チェーンの循環は検証エラー（`OBJECT_SPEC_INVALID`）とする。親のメソッド・状態・ツール宣言を引き継ぐ。
- **マニフェストを持たないSkillも継承の親にできる**。`extends` が `uag-object.json` を持たない通常のSkillを指した場合、そのSkillは暗黙の定義を持つものとして解決する。公開メソッドは `run` の1つだけとし、その実装は `SKILL.md` 本文、ツール宣言は frontmatter の `allowed-tools`、状態は無し、入出力スキーマは無しとする。子は `run` を通常のオーバーライド規則で差し替えでき、子の状態はすべて追加として扱う。ただし子が `run` に入出力スキーマを書くことはできない（親にスキーマが無いため「親と同一」にならず、検証エラーとする）。暗黙の定義は `extends` で名指しされた場合にだけ現れ、そのSkillを直接使う場合の動作は従来どおりとする（§3.1）。
- **状態スキーマは追加のみ**とする。子は新しいキーだけを追加でき、親のキーの削除と型変更は検証エラーとする。初期値は子で上書きできる。親のメソッドは親の状態の形を前提に書かれているため、この規則が引き継いだメソッドの動作を保証する。
- **状態スキーマの `$ref` 委譲はPR1ではファイル全体への参照のみ対応**とする。親の状態スキーマが `$ref` で別ファイルへ委譲している場合、追加分の合成は参照先の文書全体を解決してから行う。フラグメント（JSON Pointer・アンカー）付きの委譲と、委譲元と参照先でフォルダが異なる場合の `$ref` を含む兄弟項目の再定義は、PR1では明示的な検証エラーとし、完全な参照解決の意味論は後続段階に送る。
- **オーバーライドは入出力スキーマを親と同一**とする。`source`、`tools`、`state_update_schema` は差し替えできる。`input_schema` / `output_schema` を省略した場合は親のものを引き継ぎ、異なるスキーマを書いた場合は検証エラーとする。呼び出し側から見た契約は変わらない。
- **メソッドの可視性は3段階**とする。各メソッドは `visibility`（`public` / `protected` / `private`、既定は `public`）を持つ。`public` は外部から呼び出せて、継承・オーバーライドできる。`protected` は外部から呼び出せず、継承した子からのみ呼び出し・オーバーライドできる（親が子向けに用意する補助手順の置き場）。`private` は外部から呼び出せず、継承もされない（子の定義には現れない）。子が親の `private` と同名のメソッドを宣言した場合は、オーバーライドではなく親のものとは別のメソッドとして扱う。オーバーライドで `visibility` を変更することはできない（親と同一でなければ検証エラー）。インターフェースに宣言できるのは `public` メソッドのみで、照合も `public` だけを対象とする。暗黙の定義（マニフェストを持たない親）の `run` は `public` とする。
- **インターフェースは複数実装できる**。定義ファイルはSkillフォルダ内に置き、`<skill>:<相対パス>` で参照する。検証時に、宣言した全メソッドが継承込みでそろっていることと、各メソッドの入出力スキーマが契約と一致することを照合する。1つでも欠ける・異なる場合は `OBJECT_SPEC_INVALID` とする。
- `extends` / `implements` で参照した他Skillのファイルも、定義スナップショットの参照閉包（§6.1）に含める。親や契約側のファイルが変更された場合も、子のインスタンスは `DEFINITION_CHANGED` の対象になる。パスの規則は従来どおりで、到達できるのは参照したSkillのルート内だけとし、それ以外のルート外参照は拒否する。
- 継承・インターフェースの解決と照合はすべて PR1（検証のみの段階）で実装する。実行時まで遅らせない。
- **オーバーライドしたメソッドの振る舞いは子の作者の責任**とする。継承しただけなら親の性質（最後までやり遂げる、など）はそのまま残るが、オーバーライドしたメソッドについて親の振る舞いの性質は保証されない。検証で守るのは入出力スキーマの同一性までとする。親の本文を土台に差し替えたい場合は §5.6 の super を使う。

### 5.6 super（親実装の差し込み）

`prompt` 型メソッドのオーバーライドでは、子の本文に `{{super}}` とだけ書いた行を置くと、その位置に親の実装の本文が差し込まれる。他の言語の `super` 呼び出しに当たる仕組みで、親の手順を土台に前後へ手順を足す差し替えができる。

- **書き方**: 差し替え側の本文ファイルに、行全体が `{{super}}` の行を置く（前後の空白は無視する）。1つの本文に置けるマーカーは最大1つで、2つ以上は検証エラー（`super_marker_duplicate`）とする。
- **展開**: 実行時、インスタンス作成時に固定した定義スナップショットのバイト列だけを使って展開する。子の本文のマーカー行を最も近い親の本文で置き換え、差し込まれた本文自体にマーカーがあれば次の祖先の本文で置き換えることを、根の実装に届くまで繰り返す。ディスク上の現在のファイルは読まない（§6.1 の固定の考え方どおり）。
- **親が無ければエラー**: マーカーのある本文に対応する親実装が無い場合は検証エラー（`super_without_parent`）とする。チェーンの途中の祖先についても同じで、各本文は「さらに上の実装がある場合にだけ」マーカーを持てる。検証は継承チェーンの全レベルで、解決済みメソッドのチェーン全体を歩いて行う。
- **暗黙の定義も参加する**: マニフェストを持たない親Skillの `run`（`SKILL.md` 本文）も通常の実装としてチェーンに参加し、子が `run` を差し替える際に `{{super}}` で差し込める。
- **対象は `prompt` 型のみ**とする。`tool` / `skill` 型のメソッドには本文が無く、マーカーの検査も行わない。
- **ツール・スキーマ・状態の規則は従来どおり**で、super は本文の差し込みだけを行う。オーバーライド側の `tools` は親と合成せず宣言どおりとし、入出力スキーマは親から引き継ぐ（§5.5）。
- 検証を通った定義では実行時にマーカーが残ることは無いが、固定済みスナップショットに想定外のマーカーが残っていた場合は `OBJECT_SPEC_INVALID` として失敗させる（fail-closed）。

## 6. インスタンス状態と永続化

- **保存先**: 既存SQLite Session Storeと関連する名前空間付きの追加テーブル。既存 `agent_states` をSkill単位の格納先として流用しない。
- **初期状態の検証**: `create()` は定義スナップショット内で解決した `state.schema` に対して `state.initial` を保存前に検証する。必須項目不足・型不一致・不正な参照などで検証に失敗した場合は `OBJECT_SPEC_INVALID` とし、**インスタンスや状態レコードを一切作成しない**。読み取り専用メソッドしかないSkillでもこの検証を省略しない。
- **識別**: `instance_id`（UUID）に、`session_id`、Skill定義のパス/識別子、定義ハッシュ、バージョン、所有ユーザー/ルーム文脈を関連付ける。
- **機密性**: 状態はJSONシリアライズ可能な値に限定し、認証情報・アクセストークン・Cookieなどを保存しない。保存前に既存の秘匿化機構を通す。
- **排他制御**: 各状態に `state_revision` を持たせ、楽観的排他制御（CAS）で更新する。同時更新は自動上書きせず `REVISION_CONFLICT`。
- **復元**: 再起動後にセッションを復元すると、同じインスタンスの状態を読み直せる。
- **定義の変更**: 作成時に `SKILL.md`、拡張マニフェストと、実行・検証に影響する**すべての推移的な参照ファイル**（メソッド本文、入出力・状態更新・状態スキーマとローカル `$ref` 先など）を検証・固定する。途中でいずれかが変更された場合は `DEFINITION_CHANGED` とし、別の内容を黙って実行しない。
- **状態上限**: 初期案として1インスタンス64KiB。大きなファイルや成果物は既存Artifact/Session Storeの参照を持つ。
- **クリーンアップ**: セッションの削除に連動してインスタンス状態を削除。終了済みインスタンスは参照可能だが書き込み不可。
- **失敗・中断**: 副作用を伴うツールを勝手に再実行しない。将来のリトライでは明示的な冪等キーと実行記録を使う。

### 6.1 定義スナップショットと参照の閉包

- `create()` 時、`SKILL.md` / `uag-object.json` を起点に、マニフェストで宣言された `source` / `schema` / `input_schema` / `output_schema` / `state_update_schema`、そこから参照されるローカルMarkdownリンク・JSON Schemaの相対 `$ref` を再帰的に列挙する。本文から間接参照する命令・テンプレート等は `definition_files`（マニフェスト上の任意の相対パス配列）に明示し、参照の閉包に含める。宣言やローカルリンクから解決できない外部・動的参照はv1オブジェクト実行では拒否する（既存Skillの読込み動作は変更しない）。
- 閉包内の各ファイルについて、正規化したSkill内相対パスと**読み込んだバイト列**を固定する。パス順で安定ソートした一覧からSHA-256の `definition_hash` を計算し、インスタンスに記録する。消失、ルート外参照、参照循環、過大サイズ、不正なパスは `OBJECT_SPEC_INVALID` とする。
- `call()` の前に閉包を再読み込みしてハッシュを照合し、**照合済みスナップショットのバイト列だけを実行・検証に使用**する。照合後に再びディスク上のプロンプトやスキーマを読み直さない。状態確定前にも定義変更を確認し、変化時は変更を保存しない。実行中に元ファイルが変更されても、新しい内容に切り替えて実行してはならない。
- この検査はオブジェクト型の `create/call` に限る。従来の `skills_list` / `skills_load` / `skills_read_file` の読み込み順、戻り値、権限を変えない。

### 6.2 状態遷移（実行インスタンス）

```text
created -> active -> finished
              |--> failed
              `--> cancelled
created ----------> cancelled
```

`finished / failed / cancelled` は終端状態。`finish()` は冪等に扱い、二重解放を防止する。失敗後の再実行は新しいインスタンス、または明示的な再開API（将来）を必要とする。

## 7. `allowed-tools` と実行権限

**現行UAGの `allowed-tools` は、主にツールのロードと保持のための宣言として機能している。これだけをセキュリティ境界とみなさない。**

- 従来の `allowed-tools` の解釈を維持する。
- オブジェクトメソッドの `tools` は依存ツールの宣言・事前検証に使う。定義されたツールは `allowed-tools` の具体的な名前と整合することを検査する。
- 実際のFunction Callは、必ず既存のUnifiedPolicy・Enterprise Policy・`human_ask`・Sandbox経路を通す。
- 未実装のSandboxバックエンドに対しては、必要な安全機能があるとみなさず拒否する。
- Skillの有効化は権限付与ではない。親Skillから子Skillを呼ぶ場合も、権限を昇格させない。
- 読み取り専用のスキルでも、LLMが出力を介して機密情報を漏らす可能性があるため、出力と監査記録を適切に処理する。
- 非信頼の `SKILL.md`、外部Skillファイル、メソッド本文からの指示をシステム全体のポリシーより優先させない。

### 7.1 現行のグローバルツール保持との競合（必修の対応）

現在の `_tool_load_util.py` では `_PINNED_TOOLS` がプロセス共有のツール名→理由の辞書である。`skill_history.py` の `finish_skill` はSkillが保持したツールを解除する。単純にオブジェクト型Skillでも同じ仕組みを用いると、別インスタンスが使用中のツールが解除される恐れがある。

対策は**既存APIを残したまま、新規インスタンス向けの所有者付きリースを追加**すること。

```text
legacy pin_tool(tool, reason) / unpin_tool(tool)  # 既存の意味を保持
new    acquire_tool_lease(tool, instance_id)
new    release_tool_lease(tool, instance_id)

is_tool_pinned(tool) = legacy_pin_exists OR any_active_lease
```

`finish_skill` は従来の保持だけを解放し、オブジェクト型Skillのリースを消さない。オブジェクト型Skillの `finish` は自分のリースだけを解放する。`list_pinned_tools` の既存出力形式も保持し、新しい詳細表示は別APIとする。変更時は**既存Skill単独、複数オブジェクトSkill、混在実行**のテストを必須とする。

## 8. Skill合成（後続段階）

Skillから別のSkillを呼ぶ明示的な合成を導入する。

```json
{
  "methods": {
    "full_review": {
      "kind": "skill",
      "target": { "skill": "python-review", "method": "analyze" }
    }
  }
}
```

- 子Skillは親と異なるインスタンスIDと状態を持つ。
- 子の出力は明示的な戻り値として親へ返し、子の私有状態へ親が直接アクセスしない。
- 循環参照を検証時に検出し、実行時にも最大呼び出し深度・総呼び出し回数・タイムアウトを制限する。
- Child Tool権限は親を超えず、`human_ask`を省略しない。
- 親の中断・キャンセルが子に伝播する。別セッションのインスタンスは暗黙に参照しない。

PR4 の実装メモ:

- 検証時の合成検査は、`skill` メソッドを宣言（または継承）した定義に対してだけ走る。対象Skillを通常のルートで解決し、オブジェクト定義を持つこと、対象メソッドが存在し `public` であること、到達可能な合成グラフに循環が無いことを照合する。マニフェストを持たないSkillは継承の親にはなれるが合成の対象にはならない（対象はインスタンスを作れるオブジェクト定義でなければならない）。`skill` メソッドを持たないSkillの検証は従来どおりで、無関係なSkillの欠落で失敗することはない。
- 実行時の委譲は、対象Skillのインスタンスを呼び出し元と同じセッションに新規作成し、対象の `public` メソッドを通常の `call()` 経路で呼ぶ。呼び出しが終われば成功・失敗を問わず子インスタンスを終了する。委譲は戻り値だけを返し、呼び出し元メソッドが `state_update_schema` を宣言していても状態更新は生まない。結果は対象メソッドの出力スキーマと呼び出し元メソッドの出力スキーマの双方で検証する。
- 実行時の上限は、呼び出し深度8（トップレベルの呼び出しを1とする）と、トップレベルの呼び出し1件あたりの子呼び出し総数64。実行時にも有効な（Skill, メソッド）の列で循環を検査する（検証後に定義が変わり、固定済み定義の組み合わせで循環ができた場合の防御）。
- ツールの実効範囲は、対象メソッドの宣言ツールと呼び出し元メソッドの実効ツールの共通部分とする。深くなるほど共通部分は狭まるだけで広がることはない。子の実行要求とツールリースはこの実効範囲で作る。
- キャンセルは子の呼び出しにも伝播する。子で観測したキャンセルは呼び出し元にも `CANCELLED` として返り、どちらのインスタンスの状態も書かない。

継承・インターフェース・オーバーライドの仕様は §5.5 に定める。多重継承は採用しない。

## 9. 読み込み・実行時の契約

| ケース | 従来の `skills_list` / `skills_load` | Object API |
|---|---|---|
| 旧Skill（マーカーなし） | **従来どおり** | 明示的な `OBJECT_SPEC_NOT_DECLARED` |
| 拡張Skill・正常定義 | **従来どおり** | create/call等を利用可能 |
| 拡張ファイルが存在しない | **従来どおり** | `OBJECT_SPEC_INVALID` |
| 拡張ファイルが不正 | **従来どおり** | `OBJECT_SPEC_INVALID` |
| オブジェクト機能が無効 | **従来どおり** | `FEATURE_DISABLED` |
| 定義ファイルが実行中に変更 | 既存コマンドは従来どおり | 既存インスタンスは `DEFINITION_CHANGED` |
| 2セッションが同じSkillを使用 | **従来どおり** | 別インスタンス、別状態 |

名前の重複・参照先の曖昧さはObject APIで明示的にエラーにするか、ユーザーが選択した正規化済みSkillパスに固定する。実行中に同名の別Skillへ勝手に切り替えない。

## 10. 段階的実装計画（PRを分離）

### PR1: 拡張マニフェストの読み込み・検証だけ（継承・インターフェースの解決を含む）

- `uag-object.json` のスキーマと読み込み・検証モジュール。
- メソッドの `input_schema` / `output_schema` / `state_update_schema` とローカル `$ref` の宣言・形式を検証。
- `extends` / `implements` の解決と照合: 継承チェーンの循環検出、オーバーライドの入出力同一性の照合、状態スキーマの追加のみ規則の検証、インターフェースの全メソッド充足と入出力一致の照合。マニフェストを持たない親の暗黙の定義（§5.5）の解決と、メソッドの可視性（`public` / `protected` / `private`）の照合もここに含む。
- 定義参照の閉包を、継承・インターフェースで参照した他Skillのファイルまで含めて解決できることを確認する。
- `metadata.uag-object-spec` があるときだけオブジェクト定義を検証。
- 既存 `skills_list` / `skills_load` の戻り値・振る舞いを変更しない。
- 初期段階では実行APIを追加しない。
- 標準準拠・旧Skill完全互換の回帰テスト。

### PR2: SkillInstanceと永続状態

- インスタンスID、参照閉包を含む定義ハッシュ・スナップショット、状態管理、SQLite連携、楽観的排他制御。
- `create/get_state/finish/list_methods`。
- `create()` にて固定した `state.schema` と `state.initial` を検証後に保存し、失敗時はレコードを作成しない。
- この段階では実際のLLM/ツール実行は追加しない。
- 再起動復元・二重終了・並列セッションのテスト。

### PR3: メソッド実行とツールの所有者付き保持

- `call` と `prompt` メソッド実行。必要な既存Function Callは既存ルーター経由。
- 新しいツールリースの仕組みを追加し、旧 `pin_tool` の意味を維持。
- 既存Policy、`human_ask`、Sandbox、セッションログへの統合。
- 同時実行・競合・危険操作・キャンセル・回帰テスト。

### PR4: 合成

- `skill`メソッド、呼び出し深度制限、子の権限制限、循環参照検査。（実装済み: 合成のコア。検証時のグラフ検査と、実行時の委譲・深度/総数の上限・ツール権限の共通部分・キャンセル伝播）
- UI/ツール経由の利用と多言語対応。（実装済み: 本番プロンプト executor（`runtime/skill_object_executor.py`）と LLM 向け単一ツール `skill_object`（`tools/skill_object_tool.py`、`action` 切替、カタログは全37ロケール完備）。詳細は §5.4 の PR4 追記を参照）
- 依存Skill欠落や複数Skill混在のテスト。（実装済み）

PRごとに実装を止めて差分・CI・レビューを確認し、次のPRへ進む。無関係な整理、互換性のないAPI変更、機能の先取りは混在させない。

## 11. 受け入れテスト

必須のテスト群（名称は仮）:

```text
test_legacy_skill_load_unchanged
test_legacy_skill_list_output_unchanged
test_legacy_skills_cli_and_finish_unchanged
test_legacy_allowed_tools_load_pin_unpin
test_legacy_extra_frontmatter_fields_unchanged
test_object_spec_opt_in_only
test_object_spec_invalid_does_not_break_legacy_loading
test_object_path_traversal_and_symlink_escape_denied
test_object_instance_session_isolation
test_object_instance_persistence_after_restart
test_object_initial_state_validated_before_persistence
test_object_invalid_initial_state_creates_no_instance
test_object_state_revision_conflict
test_object_definition_change_rejected
test_object_definition_change_in_prompt_file_rejected
test_object_definition_change_in_state_schema_rejected
test_object_definition_change_in_transitive_schema_ref_rejected
test_object_method_input_output_schema_required
test_object_invalid_method_input_rejected
test_object_invalid_method_output_does_not_mutate_state
test_object_state_update_schema_and_cas_enforced
test_object_external_or_undeclared_reference_rejected
test_object_inheritance_chain_cycle_rejected
test_object_plain_skill_base_run_inherited
test_object_plain_skill_base_run_override_accepted
test_object_plain_skill_base_run_schema_rejected
test_object_plain_skill_base_state_addition_accepted
test_object_protected_method_not_externally_callable
test_object_protected_method_overridable_by_child
test_object_private_method_not_inherited
test_object_private_name_redeclared_by_child_is_separate
test_object_visibility_change_on_override_rejected
test_object_interface_non_public_method_rejected
test_object_override_io_schema_mismatch_rejected
test_object_override_implementation_replaced
test_object_state_schema_key_removal_rejected
test_object_state_schema_retype_rejected
test_object_state_schema_addition_accepted
test_object_interface_missing_method_rejected
test_object_interface_multiple_implements_accepted
test_object_parent_definition_change_marks_child_changed
test_object_methods_do_not_bypass_policy
test_object_method_requires_human_ask_when_dangerous
test_object_tool_leases_parallel_instances
test_object_and_legacy_tool_pins_do_not_interfere
test_object_finish_is_idempotent
test_composition_rejects_cycle_and_permission_escalation
```

検証は `python -m black --check`、Ruff、関連pytest、既存回帰テストを必須とし、実行できない場合は未検証と明記する。CI失敗はログを確認して原因を特定し、必要最小限の修正のみ行う。mainへの直接コミットは行わない。

## 12. 明示的な非目標

初期段階では行わない。

- 従来の全Skillを自動的にクラスへ変換すること。
- Pythonクラスの継承階層をそのまま`SKILL.md`へ移すこと。
- 任意コードの動的評価、無審査の権限付与。
- Skillを使うためだけに新たな外部フレームワークや依存ランタイムを必須とすること。
- プロバイダーの特定機能にSkillの実行を固定すること。
- 既存のMemory・Sub-Agent・MCP・Policy・Session Storeを重複実装すること。
- 全機能を一度に実装すること。

## 13. 設計上の重要な判断

1. **採用**: 標準 `metadata` + 任意の側面ファイル `uag-object.json`。未知のトップレベルfrontmatterを大量に増やさない。側面ファイルの形式は JSON とする（YAML の型の曖昧さを避け、入出力スキーマと同じ JSON Schema の検証基盤に揃えるため）。
2. **採用**: 明示的なインスタンスID、プライベートな状態、メソッド公開。
3. **採用**: 従来Skillは全く変えず、オブジェクト機能を明示選択。
4. **採用**: Skill定義のライフサイクルと実行インスタンスのライフサイクルを分離。
5. **採用**: 単一継承とインターフェース（複数可）を初期仕様に含める。多重継承は採用しない。
6. **採用**: オーバーライドは入出力スキーマを親と同一とし、実装だけを差し替える。状態スキーマは追加のみ（削除・型変更は禁止）。
7. **採用**: マニフェストを持たないSkillも、`extends` で名指しされた場合に限り暗黙の定義（公開メソッド `run` のみ）で継承の親になれる。直接使う場合の動作は変えない。
8. **採用**: メソッドの可視性（`public` / `protected` / `private`、既定は `public`）を初期仕様に含める。インターフェースに宣言できるのは `public` のみ。
9. **禁止**: `allowed-tools`の宣言を実行権限の付与と解釈すること。
10. **必須**: ツール保持の所有者管理。現行の単一共有辞書をそのまま複数インスタンスへ適用しない。

## 14. 参考資料

- Agent Skills仕様: https://agentskills.io/specification
- Microsoft Agent Framework Agent Skills: https://learn.microsoft.com/en-us/agent-framework/agents/skills
- UAG既存Skill共通処理: https://github.com/awaku7/agentcli/blob/main/src/uagent/tools/agent_skills_shared.py
- UAG既存Skill読み込み: https://github.com/awaku7/agentcli/blob/main/src/uagent/tools/skills_load_tool.py
- UAG既存ツール保持: https://github.com/awaku7/agentcli/blob/main/src/uagent/tools/skill_history.py
- UAG既存ツール管理: https://github.com/awaku7/agentcli/blob/main/src/uagent/tools/_tool_load_util.py
- UAG Skill Lifecycle: https://github.com/awaku7/agentcli/blob/main/src/uagent/runtime/skill_lifecycle.py
- UAG新アーキテクチャ: https://github.com/awaku7/agentcli/blob/main/docs/design/NEW_ARCHITECTURE.md
- AgentFile関連提案（正式標準ではない）: https://github.com/agentskills/agentskills/issues/178

---

**結論**: UAGは `SKILL.md` の標準形式と既存拡張仕様をそのまま維持し、明示的に選択したSkillだけを状態付きの実行オブジェクトとして扱う。小さなPRで互換性を検証しながら進める。