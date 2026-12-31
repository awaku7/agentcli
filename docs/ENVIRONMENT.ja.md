# 環境変数と設定

## Remote Web / A2A サンドボックスの既定

Remote Web は MXC ProcessContainer が既定です（`UAGENT_SANDBOX_MODE=auto`）。信頼できるローカル専用 Web と CLI/GUI はサンドボックス off の既定を保ちます。A2A の MXC はオプトインです。`UAGENT_SANDBOX_MODE` 未指定（または `--sandbox off`）では、A2A サーバーは MXC なしで起動し、ツールはホストで実行されます。A2A のツールを MXC バックエンドで実行するには `UAGENT_SANDBOX_MODE=auto` または `mxc` を設定するか、A2A サーバーに `--sandbox auto|mxc` を渡します。オプトインした起動では、インストール済みのバックエンドを初期化し、依存関係のインストールは対話的に求めず、バックエンドが使えない場合は fail-closed で起動に失敗します。ツールなしの A2A 起動には `UAGENT_USE_TOOL=off`（A2A サーバーでは `--no-use-tool`）を使います。

```env
# Remote ingress が要求する最小の分離レベル。既定: container。
# vm を設定すると将来の VM バックエンドを要求します。現在の ProcessContainer は fail-closed になります。
UAGENT_REMOTE_SANDBOX_MIN_ISOLATION=container
```

既定の ProcessContainer は VM 分離ではなく、それ自体で Enterprise E0 の受け入れ完了を意味しません。詳しくは [Remote Web / A2A MXC default policy](REMOTE_MXC_DEFAULT.md) と [MXC Sandbox platform notes](SANDBOX_MXC.md) を参照してください。

`uag` は環境変数を使用して、LLMプロバイダの認証情報やエージェントの動作を制御します。これらの変数は通常、カレントディレクトリの `.env` ファイルに保存されます。

## ローカルUAGメッセージ（自然文で利用）

対話CLI/GUIと認証済みWebのprivate roomは既定で自動参加します。同じOSユーザー・同じ `UAGENT_STATE_DIR` のpeer一覧や状況照会は、LLMへ自然文で依頼してください。`local_messaging(action=list, purpose="...")` は現在のworkdirと短い作業目的をendpointの状態情報として登録・一覧表示します。受信した問い合わせ本文は会話へ取り込まず、公開済みの作業目的だけを送信元へ返信します。返信はUI通知として表示され、実行中のLLM処理を中断しません。作業目的は会話全体から自動収集せず、最大500文字の要約を `purpose` に渡します。省略時は `UAGENT_WORK_PURPOSE` または空欄です。

参加したくない場合は次を設定し、UAGプロセスを再起動します。

```env
UAGENT_LOCAL_MESSAGING=off
```

Web endpointはprincipal・private room・projectごとに分離され、公開roomには作られません。A2Aは既定では参加せず、管理者が `UAGENT_LOCAL_MESSAGING_A2A=on` を設定した場合だけ参加します。A2Aの受信は自動ではなく、認証済みtaskが `local_messaging(action=inbox)` を明示的に呼び出した場合に限ります。

## Session Store / 統合Policy

Session StoreはSQLiteベースのセッション履歴です。現在は既定で有効です。無効にする場合は `UAGENT_SESSION_STORE=0` を指定します。Artifact 本体は `<state-dir>/artifacts/`（通常は `~/.uag/artifacts/`）に保存されるため、別の workdir から保存済みセッションを開いても参照できます。

```env
UAGENT_SESSION_STORE=1
UAGENT_SESSION_BACKEND=sqlite
# 未設定時: ユーザー状態ディレクトリ/sessions/sessions.sqlite3
UAGENT_SESSION_STORE_PATH=
UAGENT_MEMORY_BACKEND=sqlite
# 未設定時: ユーザー状態ディレクトリのmemory.sqlite3
UAGENT_MEMORY_DB=
# 指定する場合、ファイルが必要。未設定時: ユーザー状態ディレクトリの
# enterprise-policy.yaml（なければルールなし）
UAGENT_POLICY_FILE=~/.uag/enterprise-policy.yaml
UAGENT_POLICY_LEVEL=read_only
# CLI終了時のLLMセッション要約。1で有効（デフォルト: 0）。有効にすると終了が要約を待つ。
# 無効でも、セッション一覧には特徴的な単語が出る。
UAGENT_SUMMARY_ON_EXIT=0
# 特徴的な単語と活用形の検索に使う単語の索引。0で無効化。
UAGENT_SESSION_TERMS=1
# 要約時のプロフィール抽出。1で有効。
UAGENT_PROFILE_ON_EXIT=0
```

### 時刻と経過時間

```env
# 各発言の時刻と、前のターンが終わってからの経過時間をLLMに伝える（既定: 0）
UAGENT_TIME_CONTEXT=0
```

有効にすると、LLMに送る内容の中で、各ユーザーメッセージの前に次の1行が付きます。画面、検索、
記憶、エクスポートには出ません。

```text
[time] 2026-12-30 09:15 +09:00 (Wed); 14h 32m since the previous turn ended
```

経過時間は5分以上のときに付きます。A2Aやペアリングした端末など、遠隔の相手の発言ではUTCで書き、
このPCのタイムゾーンを伝えません。Webでは、発言した人のブラウザーのタイムゾーンで書きます。時刻は発言したときに決まり、後から変わらないので、
プロンプトキャッシュを妨げません。有効にする前の発言には付きません。無効に戻すと、記録済みの時刻も
送りません。

### Memory projection / 評価（デフォルトON）

turn単位のprojectionは既定で有効です。strict scopeは既定で無効で、projectは
記録を除外せず、並び順だけを決めます。評価の方法は
[`MEMORY_EVALUATION.md`](MEMORY_EVALUATION.md)を参照してください。

```env
# 読み取り専用shadow retrieval診断（デフォルト: 0）
UAGENT_MEMORY_SHADOW_RETRIEVAL=0
# turn単位のMemory projection（デフォルト: 1）
UAGENT_MEMORY_PROJECTION=1
# project境界を検証できないrecordを除外（デフォルト: 0）
UAGENT_MEMORY_STRICT_SCOPE=0
# owner/projectの明示override（省略可）
# owner未設定時は現在のOSログインIDを使用
UAGENT_MEMORY_OWNER=
UAGENT_MEMORY_PROJECT=
# 新しいターンが前の区間の統合を先に走らせる無活動の間隔（分、既定: 10）
UAGENT_MEMORY_IDLE_GAP_MIN=10
# projection上限
UAGENT_MEMORY_PROJECTION_CHARS=4000
UAGENT_MEMORY_PROJECTION_MAX_CANDIDATES=20
UAGENT_MEMORY_GUIDANCE_CHARS=1200
```

`UAGENT_MEMORY_OWNER`は省略できます。未設定時は新規Memory保存で現在のOS
ログインIDをV2のlocal ownerとして使用します。Windowsでは利用可能なら
`USERDOMAIN\\username`を使用します。ownerのないlegacy recordは保存内容を
書き換えず、projection時に現在のlocal owner所有として扱います。

`UAGENT_MEMORY_PROJECT`が明示的なprojectの正規設定です。未設定時は保存と
projectionで同じ`UAGENT_WORKDIR`/カレントディレクトリ基準を使用します。
legacy recordのproject不明値は推測しませんが、projectは投影の並び順（今の
projectが先）を決める印であり、それだけで記録が除外されることはありません。
projectが違う・不明な記録を除外する以前の厳密な動きに戻す場合は
`UAGENT_MEMORY_STRICT_SCOPE=1`を、投影自体を止める場合は
`UAGENT_MEMORY_PROJECTION=0`を明示的に指定してください。

`UAGENT_SESSION_BACKEND` は次の値を指定できます。

- `jsonl`: 従来のJSONLのみ
- `dual`: JSONLとSQLiteの両方（既存環境からの移行時に使用）
- `sqlite`: SQLiteのみ。デフォルト。JSONLの新規保存を停止

SQLite-onlyでは `:logs`、`:load`、`:cont`、`:clean` もSQLiteセッションを対象にします。セッションの管理には次を使用できます。

```text
:sessions list
:sessions new
:sessions search <query>
:sessions summarize [session_id] [--force]
:sessions prune --keep <N> [--dry-run|--yes]
:sessions load <session_id>
:sessions import <jsonl_path-or-directory>
:sessions delete <session_id> --yes
:sessions vacuum
:sessions size
:sessions compact
:sessions pdf <session_id> [output.pdf] [--max N|all] [--full]
```

`:sessions pdf` は既定で読みやすい形式(Markdownを整形、システムプロンプトは省略、ツール結果は短縮)で最新500件を出力します。`--max N` で件数を指定、`--max all` で全件、`--full` で全メッセージを省略せずに出力します。

`:sessions size` は、会話の記録の大きさと内訳を表示します。0.8.49以前の古い形式の記録は、CLIを起動したときに1回だけ、進み具合を表示しながら小さい形に変換します。会話は消えません。Ctrl+Cで止めると、次の起動で続きから行います。ほかのUAGが動いているとファイルを縮められないので、その場合は、ほかを終了してから `:sessions compact` を実行してください。変換したあとは、0.8.49以前のUAGで開くとツールの結果の本文が表示されません。

既存JSONLを移行する場合は、SQLite-onlyへ切り替える前に `:sessions import` を実行してください。

通常は `UAGENT_POLICY_FILE` の企業YAMLだけを設定します。`UAGENT_POLICY_LEVEL` は開発時の簡易制限です。

## 画像生成のデバッグ設定

画像生成の内部診断ログは既定では出力されません。Meta Model APIの画像生成・画像編集経路を調査する場合だけ、明示的に有効化します。

```env
# 画像生成の診断ログ（既定: 0）
UAGENT_IMG_GENERATE_DEBUG=1
# 画像生成のレスポンスメタデータを保存（既定: 0）
UAGENT_IMG_GENERATE_SAVE_META=1
```

`UAGENT_IMG_GENERATE_DEBUG=1` を設定すると、MetaのResponses APIによる画像生成や `img2img` の継続経路（`response_id` の有無・利用結果）も記録されます。通常運用では `0` または未設定にしてください。

## ツール表示

3つのモードがあり、いずれもツール結果の生データは表示しない。CLI、Web、GUIの既定はモード`2`。

```env
# 既定: 2（実行前のローカライズ済みアクション表示）
UAGENT_SHOW_TOOL_RESULTS=2
```

| 値 | 挙動 |
|---|---|
| `0` または未知の値 | 実行前に従来の `[TOOL] <ts> name=<tool> args=<masked-json>` を出す。結果行は出さない。 |
| `1` | 従来のトレースに加え、実行後にマスク済みの `[TOOL-RESULT] ... summary=<派生>` を出す。 |
| `2`（既定） | 実行前にローカライズ済みのアクション行を出す。結果行は出さない。専用説明のないツールは操作・対象の簡易要約を使う。 |

モード`2`の例（`UAGENT_LANG=ja`）:

```
[TOOL] 2026-10-27 16:02:11 core.py を読み取ります
```

確認プロンプトとツール実行の前に表示される。Webでは同じマスク済み説明をルーム単位のツールメッセージとして会話画面に表示する（CLIのタイムスタンプは付けない）。LLMの会話履歴には追加しない。自由形式の本文は内容ではなくサイズを示し、秘密情報はマスクする。表示文は空白を平坦化し、400文字までに制限する。`human_ask` はすべてのモードでトレースを抑制する。

モード`1`の結果行は、ツール名、status、call ID、最大400文字のマスク済みsummary、利用可能な場合の`artifact_ref`を含む。

## Agent Skills

uag は、次の場所からスキル（`SKILL.md` のあるディレクトリ）を探します。上ほど
優先度が高く、同じ名前のスキルがあるときは先に見つかったものを使います。

1. `UAGENT_SKILLS_DIRS`: 追加のスキルディレクトリ。OS のパス区切り（Linux/macOS は
   `:`、Windows は `;`）で区切ります。
2. 現在のプロジェクト（信頼したときだけ。下記参照）: `./.agents/skills`、
   `./.uag/skills`、`./skills`、`./.claude/skills`、`./.cursor/skills`、
   `./.github/skills`、`./.uag/plugins/` と `./.claude/plugins/` の下にある
   プラグインの `skills` ディレクトリ。
3. ホームディレクトリ: `~/.agents/skills`、`~/.uag/skills`、`~/skills`、
   `~/.claude/skills`、`~/.uag/plugins/` と `~/.claude/plugins/` の下にある
   プラグインの `skills` ディレクトリ。

`.agents/skills` は、Agent Skills の標準に対応したクライアントで共通の場所です。

**プロジェクトの信頼.** リポジトリが知らないうちに指示を追加できないよう、
プロジェクトのスキルは、そのプロジェクトを信頼してから読み込みます。

~~~text
:skills trust      # 現在のプロジェクト（とその下のディレクトリ）を信頼する
:skills untrust    # 信頼を取り消す
:skills trusted    # 信頼済みのプロジェクトを一覧表示する
~~~

信頼済みのプロジェクトは、状態ディレクトリ（`~/.uag`、または `UAGENT_STATE_DIR`）の
`trusted_skill_projects.json` に記録します。ホームディレクトリは常に信頼済みです。
組み込みモード（`--embedded`）では、`:skills trust` なしで現在のプロジェクトを信頼済みとして扱います。
信頼していないプロジェクトにスキルがあるときは、一度だけ通知します。Web のルームでは、
これらのコマンドはルームの作業ディレクトリを対象にします。

**名前でのスキルの実行.** `:skills <名前> [依頼]` で、スキルを直接実行します（いつもの確認があります）。
プラグインのスキルは `<プラグイン>:<スキル>` です。`:<名前> [依頼]` も同じ働きの近道ですが、
その名前のコマンドがないときだけ使えます。コマンドが常に優先されるため、スキルが `:rm` などのコマンドの
動きを変えることはありません。コマンドと名前が重なるスキルは、`:skills` の一覧に実行方法の案内が出ます。
名前の後ろの文は、スキルを適用した後の依頼として送ります。
CLI のタブ補完（`:skills <Tab>`、`:<Tab>`）と Web のコマンド選択でも、これらの名前を選べます。

**スキルを実行できる人.** Claude Code の frontmatter の2項目に対応しています。

- `disable-model-invocation: true`: ユーザーだけが実行します（`:skills`）。モデルに渡す一覧に入らず、
  モデルは読み込めません。
- `user-invocable: false`: モデルだけが使います。`:skills` と近道には出ません。

**セッション開始時のスキル一覧.** セッションの開始時に、各スキルの名前・説明・場所を
モデルに伝えます。モデルは、合うスキルを自分で読み込めます（`skills_load`）。
読み込むのはそのときスキルの本文だけで、同梱ファイルは必要になったときに読みます。
モデルが読み込んだスキルは、`:skills` で選んだスキルと同じように扱います。有効な間は、履歴の縮約や
圧縮でも指示をそのまま残し、もう一度読み込んでも同じ指示を二重に送りません。
一覧を送るときは、組み込みモードでも `skills_load` と `skills_read_file` を自動で読み込みます。

- `UAGENT_SKILLS_CATALOG`: `0` にすると一覧を送りません（既定: 有効）。ツールが無効の
  とき（`--no-use-tool`、`UAGENT_USE_TOOL=0`、`:tools off`）と、サンドボックスモードでも
  送りません。
- `UAGENT_SKILL_INJECTION`: `:skills` で選んだスキルの追加方法。既定の `user` はその
  ターンのユーザーメッセージとして、`system` は system メッセージとして（以前の動き）
  追加します。

## セットアップウィザード

最も簡単に設定を行うには、以下のコマンドを実行して対話型セットアップウィザードを起動してください：

```bash
uag_setup
# または
python -m uagent.setup_cli
```

### 自動セットアップ

`uag` 起動時に必要な環境変数（プロバイダ設定など）が不足している場合、システムは**自動的にセットアップウィザードを起動**します。ウィザードが完了すると、設定内容が暗号化されて `.env.sec` に保存され、エージェントが利用可能になります。

______________________________________________________________________

### 1. プロバイダの選択

- `UAGENT_PROVIDER`（必須）: LLMプロバイダ名。
  サポート値: `azure`, `openai`, `pfn`, `bedrock`, `openrouter`, `perplexity`, `ollama`, `llama_cpp`, `vllm`, `muse_inference`, `gemini`, `vertexai`, `claude`, `grok`, `nvidia`, `deepseek`, `zai`, `alibaba`, `moonshot`, `mimo`, `lmstudio`, `minimax`, `hf`, `novita`, `sakana`, `sakura`, `together`, `inception`, `vercel`, `meta`, `foundry_local`, `sarashina`。
- `UAGENT_USE_TOOL`: `0`, `false`, `no`, `off` に設定すると、LLMへのツール送信を無効化します。

#### Azure OpenAI

`UAGENT_PROVIDER=azure` の場合に必要：

- `UAGENT_AZURE_BASE_URL`（必須）
- `UAGENT_AZURE_DEPNAME`（必須）: デプロイメント/モデル名
- `UAGENT_AZURE_API_KEY`（必須）
- `UAGENT_AZURE_API_VERSION`（必須、例: `2025-03-01-preview`）

#### OpenAI / PFN

`UAGENT_PROVIDER=openai` の場合に必要：

- `UAGENT_OPENAI_API_KEY`（必須）
- `UAGENT_OPENAI_BASE_URL`（省略可、既定: `https://api.openai.com/v1`）
- `UAGENT_OPENAI_DEPNAME`（省略可、既定: `gpt-6-luna`）

##### PFN（Preferred Networks / PLaMo）

PLaMoはOpenAI互換のChat Completions APIを提供します。専用の`pfn`プロバイダーとして利用できます。

```bat
set UAGENT_PROVIDER=pfn
set UAGENT_PFN_API_KEY=<PLaMo APIキー>
set UAGENT_PFN_BASE_URL=https://api.platform.preferredai.jp/v1
set UAGENT_PFN_DEPNAME=plamo-3.0-prime
set UAGENT_RESPONSES=0
```

`UAGENT_PFN_BASE_URL`は省略可能です。PLaMoのエンドポイントは`/v1/chat/completions`のみを使用するため、`UAGENT_RESPONSES=0`でResponses APIを無効にしてください。ツール呼び出しとストリーミングは、OpenAI互換のChat Completions経路で処理されます。

#### Bedrock

`UAGENT_PROVIDER=bedrock` の場合に使います。Bedrock には `UAGENT_BEDROCK_API` で選ぶ3つの経路があり、既定は AWS ネイティブの Converse API です。設定の手順、認証の詳しい話、困ったときの確認先は [Bedrock ガイド](BEDROCK.ja.md) を見てください。

- `UAGENT_BEDROCK_API`（省略可、既定: `converse`）: Converse API なら `converse`、InvokeModel の Messages 経路なら `messages`（別名: `anthropic`、`anthropic_messages`）、OpenAI 互換ゲートウェイ経路なら `gateway`（別名: `responses`、`openai`、`chat`、`chat_completions`）。知らない値は警告つきで `converse` になります。
- `UAGENT_BEDROCK_DEPNAME`（省略可、既定: `global.openai.gpt-6-luna`）: モデル ID。例: `us.anthropic.claude-sonnet-4-20250514`。
- `UAGENT_BEDROCK_API_KEY`（Converse 経路と Messages 経路では省略可、ゲートウェイ経路では必須）: Bedrock API キー。Bearer トークンとして送ります。AWS ネイティブの経路では AWS の資格情報の代わりに使われます。`AWS_BEARER_TOKEN_BEDROCK` を自分で設定する必要はありません。
- `UAGENT_BEDROCK_REGION`（Converse 経路と Messages 経路では、リージョンがどこかで決まる場合を除いて必須）: 無ければ `AWS_REGION`、`AWS_DEFAULT_REGION`、有効な AWS プロファイルのリージョンの順に見ます。API キーが無ければ、資格情報は AWS の標準の資格情報チェーンから取ります。
- `UAGENT_BEDROCK_PROFILE`（省略可）: Converse 経路と Messages 経路で使う AWS プロファイル。`AWS_PROFILE` より優先します。API キーがあるときは使いません。
- `UAGENT_BEDROCK_BASE_URL`（省略可、ゲートウェイ経路では必須）: エンドポイントの上書き。Converse 経路では bedrock-runtime のエンドポイントになります（VPC エンドポイントやプロキシ向け）。Messages 経路では使いません。

#### OpenRouter

`UAGENT_PROVIDER=openrouter` の場合に必要：

- `UAGENT_OPENROUTER_API_KEY`（必須）
- `UAGENT_OPENROUTER_DEPNAME`（省略可、既定: `openai/gpt-6-luna`）
- `UAGENT_OPENROUTER_BASE_URL`（省略可、既定: `https://openrouter.ai/api/v1`）
- `UAGENT_OPENROUTER_FALLBACK_MODELS`（省略可）: カンマ区切りのモデル。モデルが `openrouter/auto` のときだけ使います。
- `UAGENT_OPENROUTER_API`（省略可）: `messages` で Anthropic Messages API を使います。
- `UAGENT_OPENROUTER_MESSAGES_BASE_URL`（省略可、既定: `https://openrouter.ai/api`）: 上の経路のベース URL。

#### Perplexity Orchestrator API

`UAGENT_PROVIDER=perplexity` の場合に必要：

- `UAGENT_PERPLEXITY_API_KEY`（必須。`PERPLEXITY_API_KEY` も利用可）
- `UAGENT_PERPLEXITY_BASE_URL`（省略可、既定: `https://api.perplexity.ai/orchestrator/v1`）
- `UAGENT_PERPLEXITY_DEPNAME`（省略可、既定: `perplexity/kimi-k3`）

Orchestrator APIはOpenAI互換のChat CompletionsとResponsesに対応します。Responsesを使うには`UAGENT_RESPONSES=1`を設定してください。APIはステートレスのため、UAGは毎回会話履歴を送信し、`previous_response_id`や`store=true`は使用しません。Orchestrator APIは現在プライベートプレビュー中で、利用可能なPerplexity APIアカウントが必要です。旧`/router/v1`は公式に互換URLとして案内されています。

#### Inception Labs / Mercury

`UAGENT_PROVIDER=inception` の場合に必要：

- `UAGENT_INCEPTION_API_KEY` または `INCEPTION_API_KEY`（必須）
- `UAGENT_INCEPTION_BASE_URL`（省略可、既定: `https://api.inceptionlabs.ai/v1`）
- `UAGENT_INCEPTION_DEPNAME`（省略可、既定: `mercury-3`）
- `UAGENT_INCEPTION_TEMPERATURE`（省略可、`0.5..1.0`に補正）
- `UAGENT_INCEPTION_DIFFUSING`（省略可、既定値`1`で拡散表示を有効化）

InceptionはOpenAI互換のChat Completions APIを使用します。reasoningの有効値は`low`、`medium`、`high`で、ストリーミングに対応しています。

#### Ollama

`UAGENT_PROVIDER=ollama` の場合に必要：

- `UAGENT_OLLAMA_DEPNAME`（省略可、既定: `llama3.3`）
- `UAGENT_OLLAMA_BASE_URL`（省略可、既定: `http://localhost:11434/v1`）
- `UAGENT_OLLAMA_API_KEY`（省略可、既定: `dummy`）
- `UAGENT_OLLAMA_TIMEOUT_SEC`（省略可、既定: `60`）
- `UAGENT_OLLAMA_TEMPERATURE`（省略可、既定: `0.7`）: 未設定なら `UAGENT_TEMPERATURE`、それもなければ既定値を使います。
- `UAGENT_OLLAMA_TOP_P`（省略可、既定: `0.9`）: 未設定なら `UAGENT_TOP_P`、それもなければ既定値を使います。
- `UAGENT_OLLAMA_TOP_K`（省略可、既定: `40`）
- `UAGENT_OLLAMA_REPEAT_PENALTY`（省略可、既定: `1.1`）
- `UAGENT_OLLAMA_KEEP_ALIVE`（省略可、既定: `5m`）
- `UAGENT_OLLAMA_NUM_CTX`（省略可、既定: `8192`）
- `UAGENT_OLLAMA_NUM_PREDICT`（省略可）: 出力トークンの上限。次に `UAGENT_MAX_TOKENS` を見ます。

#### llama.cpp / llama-server

`UAGENT_PROVIDER=llama_cpp` の場合：

- `UAGENT_LLAMA_CPP_BASE_URL`（必須、既定: `http://localhost:8080/v1`）
- `UAGENT_LLAMA_CPP_DEPNAME`（省略可、既定: `local-model`）
- `UAGENT_LLAMA_CPP_API_KEY`（省略可、既定: `dummy`）
- `UAGENT_LLAMA_CPP_TIMEOUT_SEC`（省略可、既定: `120`）
- `UAGENT_LLAMA_CPP_TOP_K`（省略可）: サンプリング候補を上位 K 個に制限します。小さいほど保守的になり、未設定時は llama-server の既定値を使用します。
- `UAGENT_LLAMA_CPP_MIN_P`（省略可）: 最も確率の高いトークンに対する相対確率がこの値未満の候補を除外します。大きいほど候補が絞られ、未設定時は llama-server の既定値を使用します。
- `UAGENT_LLAMA_CPP_REPEAT_PENALTY`（省略可）: 既出トークンにペナルティをかけます。`1.0` は無効で、値を大きくすると反復を強く抑制します。未設定時は llama-server の既定値を使用します。
- `UAGENT_LLAMA_CPP_FORMAT`（省略可）: `json` または JSON Schema を指定すると、`response_format` による構造化出力を要求します。
- `UAGENT_LLAMA_CPP_GRAMMAR`（省略可）: llama-server の GBNF grammar を指定します。`FORMAT` と併用した場合はサーバー側の互換性に従います。

これらの値は llama-server の `extra_body` サンプリングパラメータとして送信されます。不正な値および 0 以下の値は送信されません。

llama.cpp 連携は現在 Chat Completions を使用します。互換プロキシ／サーバーを構成していない限り、`UAGENT_RESPONSES=0` を維持してください。

#### vLLM

`UAGENT_PROVIDER=vllm` の場合：

- `UAGENT_VLLM_DEPNAME`（必須）: vLLMの`/v1/models`が返すモデルID（または`--served-model-name`の値）と完全一致させます。
- `UAGENT_VLLM_BASE_URL`（省略可、既定: `http://localhost:8000/v1`）
- `UAGENT_VLLM_API_KEY`（省略可。`VLLM_API_KEY`も利用可。サーバーを`--api-key`付きで起動した場合に設定。未設定時は`dummy`を送信）
- `UAGENT_VLLM_TIMEOUT_SEC`（省略可、既定: `120`）
- `UAGENT_VLLM_PROPS_TIMEOUT_SEC`（省略可。`/v1/models`のコンテキスト情報取得タイムアウト、既定: `5`秒）
- `UAGENT_VLLM_TEMPERATURE`（省略可。未設定時は共通の`UAGENT_TEMPERATURE`を使用）

llmcapaが設定モデルの対応を確認した場合、UAGはvLLMのOpenAI互換Responses APIを使用し、それ以外はChat Completionsを使用します。`UAGENT_RESPONSES=0`でChat Completionsに固定できます。`previous_response_id`による継続は実際の会話の次ターンで試し、サーバーに拒否された場合は会話履歴全体を付けて再試行します。非対応という結果はUAGプロセス終了まで記憶します。vLLM側では`VLLM_ENABLE_RESPONSES_API_STORE=1`でResponses storeを有効化できますが、保存応答はメモリ上に保持されます。Visionはこのプロバイダーアダプターでは利用できません。構造化出力はllmcapaのモデル別情報で判定されます。ツール呼び出しにはモデル側の対応とvLLM側のtool-call parser設定が必要です。ツールを使う場合は`--enable-auto-tool-choice`と、モデルに合った`--tool-call-parser`を指定してください。起動例とセキュリティ上の注意は[vLLMプロバイダー設定ガイド](VLLM.ja.md)を参照してください。

#### muse-inference（Meta Muse Glimmer）

[muse-inference](https://github.com/meta-models/muse-inference) は、MetaのMuse Glimmerモデルを手元のマシン（Appleシリコン、またはNVIDIA／AMDのGPUを載せたLinux）で動かすエンジンです。先にサーバーを起動してください。UAGはサーバーの起動やモデルのダウンロードを行いません。

```sh
muse-inference pull glimmer_1_5
muse-inference serve
```

必須の設定は `UAGENT_PROVIDER=muse_inference` だけです（`muse-inference` とも書けます）。

- `UAGENT_MUSE_INFERENCE_BASE_URL`（省略可、既定: `http://127.0.0.1:8000/v1`）。未設定の場合は、`muse-inference serve <スクリプト>` が設定する `MUSE_INFERENCE_BASE_URL` を使います。
- `UAGENT_MUSE_INFERENCE_DEPNAME`（省略可、既定: `glimmer_1_5`）: `/v1/models` が返すIDと一致させます。Glimmer 1.0では `muse-glimmer-30B` です。
- `UAGENT_MUSE_INFERENCE_MAX_IMAGES`（省略可、既定: `0`）: 1回の要求で送れる画像の枚数です。MacとCUDAの既定のモデルは文字専用です。MacかCUDAで `text-vision` のモデルを使う場合は `8` まで、`.ptn` のモデル（ROCm）では `1` を設定します。上限を超えた古い画像は、短い注記に置き換えます。
- `UAGENT_MUSE_INFERENCE_TEMPERATURE`（省略可。未設定時は `UAGENT_TEMPERATURE`、それもなければサーバーの既定値）
- `UAGENT_MUSE_INFERENCE_TIMEOUT_SEC`（省略可、既定: `300`）
- `UAGENT_MUSE_INFERENCE_PROPS_TIMEOUT_SEC`（省略可、既定: `5`）: `/v1/models` からコンテキスト長を読むときのタイムアウトです。
- `UAGENT_MUSE_INFERENCE_API_KEY`（省略可）: キーを確認するプロキシを挟む場合だけ使います。サーバー自体に認証はありません。

UAGはChat Completionsを使います。サーバーにResponses APIとJSON出力モードはありません。Museは推論を止められないため、`UAGENT_REASONING=off` と `minimal` は `low` として送ります。`max` は `xhigh` として送り、Glimmer 1.0では `high` までに抑えます。

#### Google Gemini

`UAGENT_PROVIDER=gemini` の場合に必要：

- `UAGENT_GEMINI_API_KEY`（必須）
- `UAGENT_GEMINI_DEPNAME`（省略可、既定: `gemini-4-hydrogen`）
- `UAGENT_GEMINI_API_MODE`（省略可）: `generate_content`または`interactions`でAPIを明示指定します。未設定時は、llmcapaが該当モデル・プロバイダーのInteractions対応を確認できた場合のみInteractionsを選び、それ以外はGenerateContentを使います。

#### Google Vertex AI

`UAGENT_PROVIDER=vertexai` の場合：

- `UAGENT_VERTEXAI_DEPNAME`（必須）
- `UAGENT_VERTEXAI_API_KEY`（IAM／ADC を使う場合は省略可）
- `UAGENT_VERTEXAI_PROJECT`（`GOOGLE_CLOUD_PROJECT` または ADC から
  プロジェクトを取得できる場合は省略可）
- `UAGENT_VERTEXAI_LOCATION`（省略可。プロジェクト指定または IAM／ADC 認証では
  既定値 `global`）
- `UAGENT_GOOGLE_CREDENTIALS`（省略可）: Google Cloud サービスアカウント認証情報のパス。
  `GOOGLE_APPLICATION_CREDENTIALS` と gcloud ADC も利用できます。
- `UAGENT_GEMINI_API_MODE`（省略可）: `generate_content`または`interactions`でAPIを明示指定します。未設定時は、llmcapaが該当モデル・プロバイダーのInteractions対応を確認できた場合のみInteractionsを選び、それ以外はGenerateContentを使います。Vertex AI の Express モード（APIキーのみでプロジェクトなし）では、Interactions API にプロジェクトが必要なため、常にGenerateContentを使います。

APIキーがない場合、画像解析、画像生成・編集、文字起こし、埋め込みも、同じプロジェクト、ロケーション、
資格情報を使います。埋め込みには `UAGENT_VERTEXAI_PROJECT` か資格情報ファイルの設定が必要です
（`gcloud` のログインだけでは検出しません）。起動時の表示には、実際に使うプロジェクトとロケーションが出ます。
APIキーのみの場合、ロケーションは `(not used)` と表示します。

リージョンを明示指定していない場合、既定のVertex AIロケーションで404になると、
llmcapaがそのモデルに示す他のロケーションを使って再試行します。成功した代替ロケーションは、
プロセスの終了までモデルごとに記憶されます。ロケーションを明示設定すると自動切替は無効になります。
APIキーのみのExpressモードでは、ロケーションを設定していても使いません。

この設定はGemini／Vertex AIのメインのチャット・ツール呼び出し経路に適用されます。未設定時は、llmcapaの`interactions_api`情報を該当モデルとプロバイダーの組み合わせで確認し、対応が明示されている場合のみInteractionsを選択します。未登録・非対応のモデルは従来のGenerateContent APIを使います。`interactions`を明示指定した場合も、カタログ上で非対応と判定されたモデルは拒否します。Interactions APIはステートレス（`store=false`）で呼び出し、会話履歴はUAG側で保持します。Interactionsの応答は完了後にまとめてUAGの画面へ表示されます。GenerateContentモードでは従来のストリーミングとキャッシュ動作を維持します。ほかのGoogle関連ツールはそれぞれの既存API設定を引き続き使用します。

Interactions APIが`requires_continuation`を返した場合、返却された継続トークンで最大16回まで生成を再開します。このアダプターで添付ファイルとして扱えるのは画像と音声です。動画と文書の添付には対応していません。

#### Claude (Anthropic)

`UAGENT_PROVIDER=claude` の場合に必要：

- `UAGENT_CLAUDE_API_KEY`（必須）
- `UAGENT_CLAUDE_DEPNAME`（省略可、既定: `claude-sonnet-5-5`）

#### Grok

`UAGENT_PROVIDER=grok` の場合に必要：

- `UAGENT_GROK_API_KEY`（必須）
- `UAGENT_GROK_BASE_URL`（省略可、既定: `https://api.x.ai/v1`）
- `UAGENT_GROK_DEPNAME`（省略可、既定: `grok-4.7`）

#### NVIDIA

`UAGENT_PROVIDER=nvidia` の場合に必要：

- `UAGENT_NVIDIA_API_KEY`（必須）
- `UAGENT_NVIDIA_BASE_URL`（省略可、既定: `https://integrate.api.nvidia.com/v1`）
- `UAGENT_NVIDIA_DEPNAME`（省略可、既定: `nvidia/nemotron-3-nano-30b-a3b`）

#### DeepSeek

`UAGENT_PROVIDER=deepseek` の場合に必要：

- `UAGENT_DEEPSEEK_API_KEY`（必須）
- `UAGENT_DEEPSEEK_BASE_URL`（省略可、既定: `https://api.deepseek.com`）
- `UAGENT_DEEPSEEK_DEPNAME`（省略可、既定: `deepseek-flash`）
- `UAGENT_DEEPSEEK_API`（省略可）: `messages` で Anthropic Messages API を使います。
- `UAGENT_DEEPSEEK_MESSAGES_BASE_URL`（省略可、既定: `https://api.deepseek.com/anthropic`）: 上の経路のベース URL。
- `UAGENT_DEEPSEEK_TEMPERATURE`（省略可、既定: `0.2`）
- `UAGENT_DEEPSEEK_TOP_P`（省略可、既定: `1.0`）
- `UAGENT_DEEPSEEK_PRESENCE_PENALTY`（省略可、既定: `0.0`）
- `UAGENT_DEEPSEEK_FREQUENCY_PENALTY`（省略可、既定: `0.0`）

サンプリングの4項目は、思考（thinking）が無効のときだけ送ります。

#### Z.AI (Zhipu AI)

`UAGENT_PROVIDER=zai` の場合に必要：

- `UAGENT_ZAI_API_KEY`（必須）: Zhipu AI API キー。
- `UAGENT_ZAI_BASE_URL`（省略可、既定: `https://api.z.ai/api/paas/v4/`）。
- `UAGENT_ZAI_DEPNAME`（省略可、既定: `glm-5.3`）。

#### Alibaba Cloud (Qwen)

`UAGENT_PROVIDER=alibaba` の場合に必要：

- `UAGENT_ALIBABA_API_KEY`（必須）
- `UAGENT_ALIBABA_BASE_URL`（省略可）
- `UAGENT_ALIBABA_DEPNAME`（省略可、既定: `qwen3.7-plus`）

#### Moonshot (KIMI)

`UAGENT_PROVIDER=moonshot` の場合に必要：

- `UAGENT_MOONSHOT_API_KEY`（必須）
- `UAGENT_MOONSHOT_BASE_URL`（省略可、既定: `https://api.moonshot.cn/v1`）
- `UAGENT_MOONSHOT_DEPNAME`（省略可、既定: `kimi-k3.1-pro`）

#### Xiaomi MiMo

`UAGENT_PROVIDER=mimo` の場合に必要：

- `UAGENT_MIMO_API_KEY`（必須）
- `UAGENT_MIMO_BASE_URL`（省略可）
- `UAGENT_MIMO_DEPNAME`（省略可、既定: `mimo-v2.6-pro`）

#### LM Studio

`UAGENT_PROVIDER=lmstudio` の場合に必要：

- `UAGENT_LMSTUDIO_TRANSPORT`（省略可: `sdk`、`chat` または `responses`。既定: `responses`。`UAGENT_RESPONSES` より優先）
- `UAGENT_LMSTUDIO_BASE_URL`（省略可、既定: `http://localhost:1234/v1`）
- `UAGENT_LMSTUDIO_DEPNAME`（省略可、既定: `local-model`）

`UAGENT_LMSTUDIO_TRANSPORT` の選択肢：

- `responses`: OpenAI互換の `POST /v1/responses`（既定。LM Studio 0.3.29以降が必要）
- `chat`: OpenAI互換の `POST /v1/chat/completions`
- `sdk`: LM Studio Python SDK（`lmstudio`。チャット／推論専用）。この値を選択した場合のみパッケージを自動インストールします。

SDK transportでは `UAGENT_RESPONSES` と `previous_response_id` は使用しません。これらのOpenAI互換機能が必要な場合は `chat` または `responses` を使用してください。LM StudioにAPIキーは不要です。

#### DeepL 翻訳

`translate_text`で`provider=deepl`を指定した場合、または`provider=auto`でDeepLのキーが設定されている場合に使用します。`deepl` Pythonパッケージは必要時に自動インストールされるか、`tools`オプション依存関係からインストールできます。

- `UAGENT_DEEPL_AUTH_KEY`（任意）: DeepL API認証キー
- `DEEPL_AUTH_KEY` / `DEEPL_API_KEY`（任意の別名）: 互換性のため利用可能

`translate_text` のプロバイダー選択：

- `auto`: キーがあり対象言語がDeepL対応ならDeepLを優先し、それ以外はGoogle Translateを使用します。
- `deepl`: DeepLを強制し、非対応言語は明確なエラーにします。
- `google`: Google Translateを強制します。

DeepLの主なロケール変換は、`fil` → `TL`（タガログ語）、
`zh_CN` → `ZH-HANS`、`zh_TW` → `ZH-HANT`です。英語・ポルトガル語の
地域別ソースコードも、DeepLの入力仕様に合わせて正規化されます。
対応言語の最新情報は公式ドキュメントを参照してください：
<https://developers.deepl.com/docs/getting-started/supported-languages>

#### Google Cloud 設定

Gemini / Vertex AI で Google Cloud アクセスが必要な機能で使用します。

- `UAGENT_GOOGLE_CREDENTIALS`: Google Cloud サービスアカウント JSON のパス、または JSON 文字列（省略可）。
- `UAGENT_GOOGLE_LOCATION`: Google Cloud のロケーション/リージョン（例: `asia-northeast1`）。

#### AWS / GCP / Azure 管理ツール

AWSツール（`aws_api`）:

- `UAGENT_AWS_ACCESS_KEY_ID`（任意）
- `UAGENT_AWS_SECRET_ACCESS_KEY`（任意）
- `UAGENT_AWS_SESSION_TOKEN`（任意）
- `UAGENT_AWS_PROFILE`（任意）
- `UAGENT_AWS_REGION`（任意）

GCPツール（`gcp_api`）:

- `UAGENT_GCP_CREDENTIALS_FILE`（任意）: サービスアカウントJSONファイルのパス。未指定時はGoogle Application Default Credentialsを使用します。

Azureツール（`azure_api`）:

- `UAGENT_AZURE_TENANT_ID`（サービスプリンシパル使用時）
- `UAGENT_AZURE_CLIENT_ID`（サービスプリンシパル使用時）
- `UAGENT_AZURE_CLIENT_SECRET`（サービスプリンシパル使用時）
- `UAGENT_AZURE_SUBSCRIPTION_ID`（必須）

Azureのサービスプリンシパル情報が揃っていない場合は、`az login` によるAzure CLI認証を使用します。書き込みAPIは `confirm_write=true` を明示した場合のみ実行されます。

#### Web検索・UCPツール

- `UAGENT_DDG_SSL_VERIFY`（省略可、既定: 有効）: `0` で `search_web` のTLS証明書の検証を無効にします。通信の改ざんを検出できなくなるため、必要な場合だけ使ってください。
- `UAGENT_UCP_AGENT_PROFILE_URL`（UCPのリクエストに必須）: 公開しているプラットフォームプロファイルのURL。
- `UAGENT_UCP_PAYMENT_CREDENTIAL_TOKEN`（省略可）: 決済の完了に使うトークン。`.env.sec` に保存してください。
- `UAGENT_UCP_AP2_KEY_FILE`（省略可）: AP2署名用の秘密鍵（PEM）。未設定なら `UAGENT_UCP_DEFAULT_KEY_FILE` を使います。
- `UAGENT_UCP_CACHE_TTL`（省略可、既定: `300`）: キャッシュの秒数。

`UAGENT_` を除いた従来の名前も使えます。両方ある場合は `UAGENT_` 付きが優先です。

#### MiniMax

`UAGENT_PROVIDER=minimax` の場合に必要：

- `UAGENT_MINIMAX_API_KEY`（必須）: MiniMax API キー。
- `UAGENT_MINIMAX_BASE_URL`（省略可、既定: `https://api.minimax.io`）。
- `UAGENT_MINIMAX_DEPNAME`（省略可、既定: `MiniMax-M3`）。

#### HuggingFace (Inference API / Serverless)

`UAGENT_PROVIDER=hf` の場合に必要：

- `UAGENT_HF_API_KEY`（必須）: HuggingFace API トークン (HF_TOKEN)。
- `UAGENT_HF_BASE_URL`（省略可、既定: `https://router.huggingface.co/v1`）。
- `UAGENT_HF_DEPNAME`（省略可、既定: `openai/gpt-oss-120b`）。

> **注**: HuggingFace は OpenAI 互換の Inference API エンドポイントを提供します。ツール呼び出しは使用するモデルに依存します。

#### Novita AI

`UAGENT_PROVIDER=novita` の場合に必要：

- `UAGENT_NOVITA_API_KEY`（必須）: Novita AI API キー。
- `UAGENT_NOVITA_BASE_URL`（省略可、既定: `https://api.novita.ai/openai`）。
- `UAGENT_NOVITA_DEPNAME`（省略可、既定: `tencent/hy3`）。
- `UAGENT_NOVITA_TEMPERATURE`（省略可）

#### Sakana AI (Fugu)

`UAGENT_PROVIDER=sakana` の場合に必要：

- `UAGENT_SAKANA_API_KEY`（必須）: Sakana AI API キー。
- `UAGENT_SAKANA_BASE_URL`（省略可、既定: `https://api.sakana.ai/v1`）。
- `UAGENT_SAKANA_DEPNAME`（省略可、既定: `fugu`）。

#### SAKURA AI Engine

`UAGENT_PROVIDER=sakura` の場合に必要：

- `UAGENT_SAKURA_API_KEY`（必須）: SAKURA AI Engine API キー。
- `UAGENT_SAKURA_BASE_URL`（省略可、既定: `https://api.ai.sakura.ad.jp/v1`）。
- `UAGENT_SAKURA_DEPNAME`（省略可、既定: `llm`）。
- `UAGENT_SAKURA_TEMPERATURE`（省略可）: モデルの Temperature 設定。

#### Sarashina AI

`UAGENT_PROVIDER=sarashina` の場合に必要：

- `UAGENT_SARASHINA_API_KEY`（必須。`SARASHINA_API_KEY` も使用可）。
- `UAGENT_SARASHINA_BASE_URL`（省略可、既定: `https://api.sarashina.ai/v1`）。
- `UAGENT_SARASHINA_DEPNAME`（省略可、既定: `sarashina3.2-mini-thinking`。チャットモデルは `sarashina3-nano` も利用可。`sarashina3-guard` はモデレーション専用で、通常のチャットモデルではありません）。
- `UAGENT_SARASHINA_TEMPERATURE`（省略可）: サンプリング温度。

#### Meta Model API

`UAGENT_PROVIDER=meta` の場合に必要：

- `UAGENT_META_API_KEY`（必須）
- `UAGENT_META_BASE_URL`（省略可、既定: `https://api.meta.ai/v1`）
- `UAGENT_META_DEPNAME`（省略可、既定: `muse-spark-1.3`）

#### Together AI

`UAGENT_PROVIDER=together` の場合に必要：

- `UAGENT_TOGETHER_API_KEY`（必須）
- `UAGENT_TOGETHER_BASE_URL`（省略可、既定: `https://api.together.ai/v1`）
- `UAGENT_TOGETHER_DEPNAME`（省略可、既定: `MiniMaxAI/MiniMax-M3`）
- `UAGENT_TOGETHER_TEMPERATURE`（省略可）

#### Vercel AI Gateway

`UAGENT_PROVIDER=vercel` の場合に必要：

- `UAGENT_VERCEL_API_KEY`（必須）
- `UAGENT_VERCEL_BASE_URL`（省略可、既定: `https://gateway.vercel.ai/v1`）
- `UAGENT_VERCEL_DEPNAME`（省略可、既定: `openai/gpt-6-luna`）
- `UAGENT_VERCEL_TEMPERATURE`（省略可）

#### Microsoft Foundry Local

`UAGENT_PROVIDER=foundry_local` の場合に必要：

- `UAGENT_FOUNDRY_LOCAL_BASE_URL`（必須）: このPCのエンドポイント（例: `http://localhost:<port>/v1`）。ほかのホストは使えません。
- `UAGENT_FOUNDRY_LOCAL_API_KEY`（省略可、既定: `dummy`）
- `UAGENT_FOUNDRY_LOCAL_DEPNAME`（省略可、既定: `phi-4-mini`）

詳しくは [Foundry Local ガイド](FOUNDRY_LOCAL.ja.md) を見てください。

### Decision Provider

Decision Providerは通常は既定値 `none` です。ただし、
`UAGENT_PROVIDER=openai` かつDecision Providerの設定がない場合は、OpenAI Decisions
（既定モデル `gpt-6-luna`）をauto-pilotの判定に使用します。従来のLLMレビューアを使う場合は
`UAGENT_DECISION_PROVIDER=none` を明示してください。

- `UAGENT_DECISION_PROVIDER`: `none` / `typesafe` / `openrouter` / `openai` / `laya`
- `UAGENT_DECISION_LIVE_TEST`: TypeSafe/OpenRouter/OpenAI Decision Provider の実API smoke testを意図的に実行するときだけ `1` を設定します。通常CIでは未設定です。
- TypeSafe/Jev:
  - `UAGENT_DECISION_TYPESAFE_DEPNAME`（既定: `jev-latest`）
  - `UAGENT_DECISION_TYPESAFE_BASE_URL`（既定: `https://api.typesafe.ai`）
  - `UAGENT_DECISION_TYPESAFE_API_KEY`
- OpenRouter Decisions/Jev:
  - `UAGENT_DECISION_OPENROUTER_DEPNAME`（既定: `~typesafe/jev-latest`）
  - `UAGENT_DECISION_OPENROUTER_BASE_URL`（既定: `https://openrouter.ai/api`）
  - `UAGENT_DECISION_OPENROUTER_API_KEY`（`UAGENT_OPENROUTER_API_KEY` または `OPENROUTER_API_KEY` があれば省略可）
- OpenAI Decisions:
  - `UAGENT_DECISION_OPENAI_DEPNAME`（既定: `gpt-6-luna`）
  - `UAGENT_DECISION_OPENAI_BASE_URL`（既定: `https://api.openai.com/v1`）
  - `UAGENT_DECISION_OPENAI_API_KEY`（OpenAI認証情報またはOpenAI APIキーがあれば省略可）
- Laya:
  - `UAGENT_DECISION_LAYA_DEPNAME`（既定: `laya-multilingual`）
  - `UAGENT_DECISION_LAYA_DEVICE`（既定: `auto`）

OpenRouterのDecision Providerは通常のchat completionsではなく、
Decisions API（`/api/alpha/decisions`）を使用します。

### 3. エージェントの基本動作

- `UAGENT_LANG`: ホスト UI の言語（例: `en`, `ja`, `zh_CN`, `zh_TW`, `ko`, `th`, `es`, `fr`, `de`, `it`, `pt_BR`, `ru`）。
- `UAGENT_WORKDIR`: エージェントが操作を行うデフォルトの作業ディレクトリ。
- `UAGENT_LOAD_INSTRUCTIONS`: 指示ファイルは起動時に読み込まれ、読み込んだファイルが表示されます（[指示ファイル](#指示ファイル)を参照）。`0`にすると読み込みません。モデルは書かれている指示に従うため、信頼できないファイルがあるフォルダーでは`0`にしてください。
- `UAGENT_INSTRUCTIONS_SKIP_PROMPT`: `0`にすると、どの指示ファイルを読み込むかを起動時に確認します（CLI、GUI、Web）。既定では確認せずに読み込みます。
- `UAGENT_INSTRUCTION_FILES`: どの指示ファイルを読むか。`agents-md-or-claude-md`（既定）、`agents-md-and-claude-md`、`agents-md`、`claude-md`のいずれかです。
- `UAGENT_INSTRUCTION_EXCLUDES`: 読み込まない指示ファイル。`**/monorepo/AGENTS.md`のような、絶対パスに対するglobで指定します。複数あるときは`:`（Windowsでは`;`）で区切ります。
- `UAGENT_ROLE_FILE`: CLI の起動時に読み込むタスク固有の役割文ファイル。`--role-file` が指定されている場合は CLI オプションが優先されます。相対パスは `uag` の起動ディレクトリから解決されます。詳細は `USAGE.ja.md` の `--role-file` を参照してください。
- `UAGENT_WEB_HOST`: Web サーバーのバインドアドレス（既定: `127.0.0.1`）。外部アクセスを許可するには `0.0.0.0` に設定します。
- `UAGENT_STREAMING`: LLM 応答のストリーミング表示の有効/無効（`1`: 有効（既定）、`0`: 無効）。
- `UAGENT_VERBOSITY`: 回答の詳しさ（`off`, `low`, `medium`, `high`）。モデルへの書き方の指示で、出力トークン数は制限しません。制限するには `UAGENT_MAX_TOKENS` を使います。
- `UAGENT_PARALLEL_WORKERS`: 並列ツール実行のスレッド数（既定: `8`）。I/O バウンドなタスクが多い場合は増やしてください。
- `UAGENT_AUTO_UNLOAD_ROUNDS`: 指定されたラウンド数だけ使用されなかったツールを自動的にアンロードします（既定: `10`）。`0` に設定すると自動アンロードが無効になります。
- `UAGENT_CONSECUTIVE_TOOL_CALL_LIMIT`: 隣接するLLMラウンドが同じtool名だけを使う場合の上限です。引数は問いません。tool名が混在するラウンドでリセットされます（既定: `50`）。
- より具体的なloop guardとして、同一tool+引数の反復4回、management targetの反復4回、または2〜4ラウンドの正確なtool呼び出しcycleが3回繰り返された場合にも停止します。cycle履歴は1回の`run_llm_rounds`内に限定し、引数は短いhashのみ保持します。Claude、Gemini、Vertex AI、およびMessages APIとConverse APIの`computer`操作はこれらのguardの対象外で、computer useのポリシーが上限を管理します。
- `UAGENT_MAX_TOOL_ROUNDS`: 1回のユーザー操作で許可するLLM/toolラウンドの最大数（既定: `512`）。異なる・反復しない作業の最終安全上限です。
- `UAGENT_FILE_GREP_TURN_LIMIT`: 1回のユーザー操作で実行できる`file_grep`の最大回数（既定: `8`）。超過後は`read_file`、indexのsection、`code_map`などへ切り替えるよう促します。
- `UAGENT_STARTUP_TIMING`: `1` に設定すると、起動、stdin loop、最初のevent、最初のLLMの計測値をstderrへ出力します。`[startup-timing] timeline.*` は CLI エントリーポイントからの累積時間と、直前のチェックポイントからの差分（`delta`）を出力します。Sandbox 状態表示、Decision Provider、プラグイン、長期記憶、ツール準備、起動フック、スケジューラーなどを個別に確認できます。既存の `total` は初期起動フェーズのみで、入力待ち開始までの総時間ではありません。Python インタープリター起動前の時間は含みません。 `detail.banner.llmcapa.*` に、バナー内のモデル名、Responses対応、非推奨判定、合計の所要時間を表示します。`detail.llmcapa.catalog_import` / `scoped_get` / `unscoped_get` / `prefix_search` に、能力カタログの読み込みと照会の所要時間を表示します（照会が実行された場合のみ）。`detail.provider.detect` / `dependency` / `model` はプロバイダー判定・依存確認・モデル名取得を計測します。OpenAI/Metaでは `detail.provider.openai.*` にSDK import、認証情報取得、URL取得、HTTPクライアント生成、SDKクライアント生成を出力し、`detail.provider.httpx.*` にHTTPクライアント内部のimport、タイムアウト設定、生成、登録を出力します。依存確認にはSDKのimportも含まれる場合があります。親子の計測値は重複するため合算しないでください。計測フラグが無効の場合は表示しません。
- `UAGENT_SHOW_ROUND_STATUS`: `1` に設定すると、各LLM roundの機械可読な`[ROUND]`行をstderrへ出力します。公開statusは`completed`、`continue`、`failed`、`cancelled`、`interrupted`です。
- `UAGENT_SHOW_USAGE`: 会話の大きさとセッションのトークン累計は、既定でフルスクリーンCLIのステータス行、GUIのステータスバー、Webの入力欄の下に表示されます。どれも使えない場合は、providerが返した使用量を`[USAGE]`行でstderrへ出力します。`0`で非表示にできます。`:tokens`は同じ1行を表示し、この設定に関係なく使えます。数字の意味は[使用方法](USAGE.ja.md#トークン表示)を参照してください。
- `UAGENT_MCP_SESSION_REUSE`: プロセス内でStreamable HTTP MCPセッションと`tools/list`結果を再利用します（既定: `1`）。`0`に設定すると呼び出しごとの接続作成に戻ります。
- `UAGENT_TOOL_RESULT_JSON_UNESCAPE`: `1`に設定すると、JSON形式のtool結果を`ensure_ascii=False`で再直列化してからLLMへ渡します。`\u65e5`のようなUnicodeエスケープを読みやすい文字へ変換します。既定: `0`。
- `UAGENT_AUTO_REVIEW_LANGUAGE`: auto-pilotのreviewer feedbackに指定する言語またはlocale（例: `ja`、`en`）です。未指定時は現在のUI localeを使い、`COMPLETE`と`CONTINUE`はプロトコル用に固定します。
- `--complete-regex REGEX`: 非対話またはauto-pilot実行時のCLIオプションです。直近のassistant本文が正規表現に一致した時点で停止し、構造化された`[COMPLETE]`行を出力します。例: `uag --inject-message-auto "build the project --max-rounds 5" --complete-regex "^ALL DONE$"`。
- 非対話実行の終了コード: 完了は`0`、失敗・loop guard・最大round到達は`1`、キャンセル・割り込みは`130`です。
- `UAGENT_TOOL_RESULT_MAX_CHARS`: LLMへ渡す各tool結果の最大文字数（既定: `12000`）。通常会話中およびResponses APIで履歴を再送する際に適用されます。上限を超えた結果は先頭と末尾を残して短縮します。`0` で短縮を無効化します。`skills_load` の結果は、スキルの指示を欠けずに渡すため短縮しません。
- `UAGENT_HISTORY_TOOL_RESULT_MAX_CHARS`: 旧設定名。`UAGENT_TOOL_RESULT_MAX_CHARS` が未設定の場合のみ使用されます。
- `UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS`: この文字数を超えるテキスト形式のtool結果をworkdirローカルのartifactへ保存し、LLMにはプレビューと参照だけを渡します（既定: `100000`）。`0` でartifact化を無効にできます。その場合も通常の結果サイズ上限は適用されます。

#### 指示ファイル

指示ファイルには、あなた自身やプロジェクトの進め方を書いて、モデルに伝えます。次の順に読み込むので、作業ディレクトリに近いものほど後になります。

1. **個人用:** `~/.uag/AGENTS.md`（なければ`~/.claude/CLAUDE.md`）、続いて`~/.claude/rules/`と`~/.uag/rules/`。`UAGENT_STATE_DIR`を設定していると、`~/.uag`の代わりにそのフォルダーを使います。
2. **プロジェクト用:** 上のフォルダーから作業ディレクトリまで、フォルダーごとに`AGENTS.md`、`.uag/AGENTS.md`、`.claude/rules/`と`.uag/rules/`の`.md`ファイル、`AGENTS.local.md`の順。ファイルシステムのルートは探しません。`AGENTS.local.md`は自分だけの指示に使い、`.gitignore`に追加してください。

`CLAUDE.md`、`.claude/CLAUDE.md`、`CLAUDE.local.md`も同じように読みますが、これらのフォルダーのどこにも`AGENTS.md`、`.uag/AGENTS.md`、`AGENTS.local.md`がないときだけです。そのため、**`CLAUDE.md`しかないプロジェクトに`AGENTS.local.md`を置くと、`CLAUDE.md`は読まれなくなります**。両方読むには、`UAGENT_INSTRUCTION_FILES=agents-md-and-claude-md`にしてください。

- ファイルの中に`@パス`と書くと、そのファイルも読み込みます。読み込んだ先の`@`も含めて、4段までです。パスは、書かれているファイルからの相対パスです。`~`はホームフォルダー、空白は`\ `と書きます。`@`の前には空白か行頭が必要です。コードの中の`@`は対象外です。
- プロジェクトの外を指す`@`と、rulesフォルダーの中の外へのリンクは、`:skills trust`でプロジェクトを信頼するまで読み込みません。個人用のファイルからは、どこのファイルでも読み込めます。
- モデルには、どのファイルを読み込んだか、誰の指示か、後のファイルが優先されること、あなたの依頼が最優先であることも伝えます。
- 行頭から始まるHTMLコメントは、モデルに渡す前に取り除きます。
- **エージェントの作業中**は、作業ディレクトリより下のファイルを使うと、そこまでの途中のフォルダーにある指示ファイルとルールも読み込みます。フォルダーに`AGENTS.md`がなければ、そのフォルダーの`CLAUDE.md`を読みます。「使う」とは、ファイル用のツールで読み書きすること、または`cat notes.txt`のような単純なコマンドで読むことです。
- ルールは、対象のファイルを絞れます。その場合は、エージェントが対象のファイルを使ったときに読み込みます。

  ```markdown
  ---
  paths:
    - "src/api/**/*.ts"
  ---
  入力は必ず検証する。
  ```

  パターンは、`.uag`または`.claude`があるフォルダーからの相対パスです。個人用のルールでは、作業ディレクトリからの相対パスです。`*`は1つのフォルダーの中だけ、`**`はフォルダーをまたいで一致し、`{ts,tsx}`はどちらかに一致します。`*.md`はどのフォルダーでも、`/*.md`は基準のフォルダーの直下だけで一致します。
- 作業中に読み込んだファイルは、ツールの結果と一緒に1回だけ渡し、圧縮で消えたら次に使ったときにまた渡します。4万文字を超える分は渡しません。`UAGENT_INSTRUCTIONS_SKIP_PROMPT=0`のときは読み込みません。
- **サブエージェント**にも、起動時の指示ファイルと、使ったファイルや見るよう頼まれたファイルに対応する指示を渡します。`summarizer`と`translator`には渡しません。役割のファイルでは`"project_instructions": false`、プラグインのエージェントでは`omitClaudeMd: true`と書くと渡しません。起動時に確認する設定では、選んだファイルだけを渡します。
- **作業ディレクトリが変わったとき**は、次の発言と一緒に、新しい場所と、そこの指示ファイルのうちまだ渡していないものをモデルに伝えます。`:cd`、保存したセッションの読み込み、WebやGUIでの変更、エージェント自身による移動のどれでも同じです。前の場所の指示は、そのフォルダーの中の作業だけに適用されます。
- **何が読み込まれているかは**、`:instructions`で確認できます。モデルが今持っているファイルと読み込んだきっかけ、読み込んでいないファイルとその理由を表示します。`:instructions show 1`で、1番のファイルについてモデルに渡した文面を表示します。
- 指示ファイルを編集したときは、`:reload`で読み直せます。起動時に読み込んだ内容は、圧縮しても残ります。
- 4 MiBを超えるファイルは読み込みません。4万文字を超えるファイルは、一覧に「大きいファイル」と文字数を表示します。毎回のリクエストで、その分だけ容量を使うためです。
- サンドボックスでは、作業領域の中のファイルだけを読みます。
- **組み込みモード**（`--embedded`）では、個人用も含めて、指示ファイルを読み込みません。たまたま置いてあるファイルで動作が変わらないようにするためです。読み込むには、`UAGENT_LOAD_INSTRUCTIONS=1`にしてください。組み込みモードでは現在のプロジェクトを信頼済みとして扱うため、その場合はプロジェクトの外を指す`@`も読み込みます。
- **非対話モード**（`--non-interactive`、`--inject-message`）でも、同じファイルを読み込みます。`UAGENT_INSTRUCTIONS_SKIP_PROMPT`の値に関係なく確認はせず、読み込んだファイルは標準出力ではなく標準エラー出力に表示します。外部からのプルリクエストを処理するCIのように、他人がこれらのファイルを変更できる場所では、`UAGENT_LOAD_INSTRUCTIONS=0`にしてください。モデルが書かれている指示に従ってしまうためです。

#### LLM パラメータ（OpenAI 互換）

LLM API に直接渡されるオプションパラメータです。

- `UAGENT_MAX_TOKENS`: 応答の最大トークン数（任意）。思考やツール呼び出しの分も数えられるため、小さすぎると本文の前に打ち切られることがあります。
- `UAGENT_TOP_P`: Nucleus サンプリングパラメータ（例: `0.9`）。
- `UAGENT_STOP`（Grokのみ）: カンマ区切りの停止シーケンス（例: `stop,because`）。
- `UAGENT_SEED`（Grokのみ）: 再現性のある生成のための乱数シード。
- `UAGENT_FREQUENCY_PENALTY`（Grokのみ）: 頻度ペナルティ（例: `0.5`）。
- `UAGENT_PRESENCE_PENALTY`（Grokのみ）: 存在ペナルティ（例: `0.5`）。

### 4. 高度な機能（Responses API, 推論など）

- `UAGENT_RESPONSES`: `1` に設定すると、対応プロバイダ（Azure/OpenAI/Bedrock/OpenRouter/Ollama）で "Responses API" を有効にします。
- `UAGENT_OPENAI_FAST_MODE`: `1`/`true`/`yes`/`on` に設定すると OpenAI Fast mode（`service_tier=fast`）を要求します。OpenAI 専用で、Azure や他のプロバイダーでは無視されます。
- `UAGENT_REASONING`: 推論モデルの推論努力レベル（`off`, `auto`, `minimal`, `low`, `medium`, `high`, `xhigh`）。
  未設定のとき、DeepSeekはResponses API（既定）では推論し、Chat Completionsでは推論しません。`off` にすると、どちらでも推論を止めます。
- `UAGENT_VLLM_THINKING_TOKEN_BUDGET`: vLLM Chat Completionsで使用する推論トークン上限（省略可、正の整数）。llmcapaで`thinking_token_budget`対応を確認したモデルのみ対象。指定時はbudget対応モデルの`UAGENT_REASONING`から算出した値より優先し、effortを同時送信しません。自動選択時はChat Completionsを選び、Responsesの明示指定はエラーとします。
- `UAGENT_REASONING_EFFORT`: Grok / xAI モデルの推論努力レベル（`none`, `low`, `medium`, `high`, `xhigh`）。`UAGENT_REASONING`が未設定のときに使います。
- `UAGENT_DEBUG_OPENAI_RUNTIME`: `1` に設定すると、OpenAI互換ランタイムのメタデータを記録します。Sarashinaではリクエストのフィールド名、メッセージのrole/フィールド名/content型、ツール名/数、ツールごとのスキーマキーワード名を記録します（プロンプト、応答、APIキー、ツール引数の値は記録しません）。Foundry Localではツール名/数や応答のfinish reason/ツール呼び出し数を記録しますが、プロンプト、応答本文、ツール引数は記録しません。

### 5. 組み込み Web 検索

LLM バックエンドが直接提供する組み込み Web 検索（グラウンディング）機能の設定です。

- **`UAGENT_GEMINI_WEB_SEARCH`**: Gemini / Vertex AI の組み込み Google 検索（Google Search Grounding）を制御します。
  - `1`, `true`, `yes`, `on` または **未設定（デフォルト）** の場合に有効。有効時はローカルの Web 検索ツールが自動的に無効化されます。
  - `0`, `false`, `no`, `off` に設定すると無効化され、ローカルの Web 検索ツールが使用されます。

## リアルタイム音声環境変数

- `UAGENT_AUDIO_REALTIME_PROVIDER`: プロバイダーの上書き（`openai` / `azure` / `bedrock` / `grok` / `xai` / `google` / `gemini` / `vertexai`）。
- `UAGENT_GEMINI_API_KEY` / `UAGENT_GOOGLE_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_API_KEY`: Gemini Realtime用APIキー。
- `UAGENT_GEMINI_REALTIME_DEPNAME` / `UAGENT_GOOGLE_REALTIME_DEPNAME`: Realtimeモデル名（既定: `gemini-3.1-flash-live-preview`）。
- `UAGENT_GEMINI_REALTIME_VOICE` / `UAGENT_GOOGLE_REALTIME_VOICE`: プリセットボイス名（既定: `Puck`）。
- `UAGENT_AZURE_REALTIME_DEPNAME`: Azure Realtimeのデプロイメント名（未設定なら `UAGENT_AZURE_DEPNAME`）。エンドポイント、キー、APIバージョンは `UAGENT_AZURE_BASE_URL`、`UAGENT_AZURE_API_KEY`、`UAGENT_AZURE_API_VERSION` を使います。
- `UAGENT_BEDROCK_REALTIME_DEPNAME`（既定: `amazon.nova-sonic-v1:0`）、`UAGENT_BEDROCK_REALTIME_VOICE`（既定: `matthew`）。
- `UAGENT_BEDROCK_REALTIME_REGION`: Bedrock Realtimeのリージョン。未設定なら `UAGENT_BEDROCK_REGION`、`AWS_REGION`、`AWS_DEFAULT_REGION`、`us-east-1` の順に使います。資格情報は [Bedrock ガイド](BEDROCK.ja.md) を見てください。

## 暗号化環境ファイルの鍵を待つ時間

`.env.sec` を開く鍵がOSの鍵保管（Windowsの資格情報マネージャーなど）にあるとき、起動時に応答を待つ秒数を `UAGENT_KEYRING_TIMEOUT` で指定します（既定 `60`、最大 `300`）。時間内に応答がなければ、その起動では `.env.sec` の設定を使わず、ファイルも変更しません。`.env` に書いても間に合わないので、uagを起動する前に環境変数で指定してください。

## 暗号化環境ファイルの編集

`uag_envsec` コマンドは単体の PyPI パッケージ `uag-envsec` が提供します。`.env.sec` は暗号化されているため、直接編集せずこのコマンドで編集してください。変更内容は uag の再起動時に読み込まれます。

環境変数の追加・更新（旧uagとの互換性のため、例では`--format-version 0`を指定）:

```text
uag_envsec add --format-version 0 --file .env.sec --key UAGENT_OPENAI_IMG_GENERATE_DEPNAME --value gpt-image-2.5-flare
```

環境変数の完全削除:

```text
uag_envsec delete --format-version 0 --file .env.sec --key UAGENT_OPENAI_IMG_GENERATE_DEPNAME
```

暗号鍵が既定の場所にない場合は `--key-file PATH` を指定してください。変更後は uag を再起動してください。
