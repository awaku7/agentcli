# 使用方法（コマンドラインオプション）

このドキュメントでは、uag エントリポイントで使用可能なコマンドラインオプションについて説明します。

______________________________________________________________________

## エントリポイント

| コマンド | Python モジュール | インターフェース |
|---|---|---|
| `uag` | `python -m uagent` | CLI (stdin ループ) |
| `uagg` | `python -m uagent.gui` | GUI (PySide6) |
| `uagw` | `python -m uagent.web` | Web サーバー (FastAPI) |
| `uaga` | `python -m uagent.a2a.server` | A2A HTTP サーバー |

______________________________________________________________________

## CLI 起動オプション (`uag`)

### `--workdir` / `-C <パス>`

作業ディレクトリ。設定されていない場合は、環境変数 `UAGENT_WORKDIR` が優先され、それがない場合はカレントディレクトリが使用されます。
ディレクトリが存在しない場合は作成されます。

### `--use-tool` / `--no-use-tool`

LLM へのツール定義の送信を有効または無効にします。 `UAGENT_USE_TOOL` 環境変数を上書きします。

- `--use-tool` はツール送信を強制的に有効にします。
- `--no-use-tool` はツール送信を強制的に無効にします。

無効にしている場合、LLM はツール定義を受け取らず、いかなるツールも呼び出すことができません。

### `--computer-use` / `--no-computer-use`

Computer Use を有効または無効にします。 環境変数 `UAGENT_COMPUTER_USE` を上書きします。

### `--inject-message` / `-M <message>`

起動時に LLM にメッセージを挿入し、完了後に終了します。 これは `--non-interactive` を意味します。

### `--role-file <path>`

明示した UTF-8 ファイルを、起動時のタスク固有の役割・判断規則として system メッセージに追加します。`--embedded`、`--inject-message`、`--inject-message-auto` と併用できます。既定の system メッセージは変更・削除されず、役割文はその前に追加されます。役割文には既定の安全規則、ツール制約、外部コンテンツ方針より下位であることを明記します。ただし、同じ system role の指示間の優先順位はモデルが解釈するため、物理操作などの安全境界は既存の確認・実行制御に依存します。

`--role-file` を省略した場合は `UAGENT_ROLE_FILE` 環境変数を使用します。CLI オプションが環境変数より優先されます。相対パスは `uag` を起動したディレクトリから解決されます。空ファイル、UTF-8 以外のファイル、64 KiB を超えるファイルが指定された場合は、LLM を呼び出さず起動エラーになります。

```text
uag --embedded --enable-tool handle_mcp_v2 --role-file route_item.txt --inject-message-auto "品目: 電池 --max-rounds 1"
```

役割文の内容は会話ログにも記録されます。API キーなどの秘密情報は含めないでください。

### `--embedded`

制約のある、または再現性が重要なデプロイメント向けの組み込みモードです。

- セッションストアを無効にします。
- 明示的に有効にしない限り、ツール管理ツール (`tool_catalog`, `tool_load`, `unload_tool`) を非表示にします。
- `AGENTS.md`などの指示ファイルを読み込みません。読み込むには`UAGENT_LOAD_INSTRUCTIONS=1`を設定します。
- 現在のプロジェクトを信頼済みとして扱います。そのため、プロジェクトのスキル（`./.agents/skills`、`./skills` など）は `:skills trust` なしで見つかります。
- スキルが見つかると、`skills_load` と `skills_read_file` を自動で読み込みます（`--enable-tool` で指定したツールの後ろに並びます）。モデルは `tool_load` なしでスキルを使えます。

### `--enable-tool <name>`

起動時にツールを明示的に読み込みます。このオプションは複数回指定でき、コンマ区切りの名前も指定可能です。

```
uag --embedded --enable-tool handle_mcp_v2 --enable-tool human_ask
uag --embedded --enable-tool handle_mcp_v2,human_ask
```

指定された順序は保持され、LLM に提示されるツールの順序に反映されます。明示的に有効化されたツールは、自動アンロードの対象外となります。

### `--plugin-dir <path>`

指定されたディレクトリからプラグインを読み込みます。このオプションは複数回指定可能です。

______________________________________________________________________

## ローカルUAGメッセージ（自然文で利用）

対話CLI/GUIと、認証済みWebのprivate roomは起動時に自動参加します。同じOSユーザー・同じ `UAGENT_STATE_DIR` のUAGに対して、たとえば「ほかに起動中のUAGはある？」「現在の作業状況をピアと共有して」と自然文で依頼してください。`local_messaging(action=list, purpose="...")` は、現在のworkdirと短い作業目的をendpointの状態情報として登録し、同じscopeのpeer一覧とともに返します。`local_messaging(action=send)` は選択したpeerへの状況照会です。受信側は問い合わせ本文を会話に取り込まず、明示的に公開した作業目的だけを送信元に返します。状況返信はUI通知として表示し、LLM turnとして処理しません。作業を頼むときは「○○で動いているUAGに△△を頼んで」のように依頼します（`mode="request"`）。相手はそれを新しいturnとして実行し、最後の回答が自動で戻って、こちらの新しいturnになります。相手が失敗・中断・終了した場合も通知されます。目的は会話全体から自動収集せず、短い要約を `purpose` に渡してください（最大500文字）。省略時は `UAGENT_WORK_PURPOSE` の値または空欄です。

参加を止めるには `UAGENT_LOCAL_MESSAGING=off` を設定してプロセスを再起動します。Webはprincipal・private room・project単位で分離され、公開roomは参加しません。A2Aはさらに管理者が `UAGENT_LOCAL_MESSAGING_A2A=on` を設定した場合だけ参加します。A2Aの受信は自動ではなく、認証済みタスクが `local_messaging(action=inbox)` を明示的に呼び出した場合に限ります。

機能の詳細と信頼境界は[設計書](design/LOCAL_UAG_MESSAGING_DESIGN.ja.md)を参照してください。

## CLI 専用のオプション

### `--inject-message-auto <goal-options>`

非対話型のインジェクションされたゴールからオートパイロットを開始します。値は `:auto` と同じオプションを使用します。オプションを含む場合は、値全体を引用符で囲んでください。

```
uag --embedded --enable-tool handle_mcp_v2 --inject-message-auto "アイテムを並べ替える --max-rounds 10"
uag --embedded --enable-tool handle_mcp_v2 --inject-message-auto "項目を並べ替える --infinite"
```

通常モードでは、レビュアーの判断パスが使用されます。 `UAGENT_AUTO_SENTINEL=1` に設定すると、シングルLLM センチネルモードが有効になります。 このモードでは、ターゲットの `LLM` は各応答を、以下のいずれか1つで正確に終了させる必要があります：

- `<AUTO_CONTINUE>` — 次のラウンドを実行
- `<AUTO_COMPLETE>` — 正常に終了

マーカーが欠落しているか無効な場合、オートパイロットは安全に停止します。この場合でもターゲットの LLM は実行されますが、追加のレビュアー LLM 呼び出しのみが回避されます。

### `--non-interactive`

非対話モード。stdin ループを開始しません。 ファイルパスが位置引数として指定された場合、それが処理された後、プログラムは直ちに終了します。

`AGENTS.md`などの指示ファイルは、対話モードと同じように読み込みます（`--embedded`を付けた場合を除く）。信頼できないファイルを扱うCIなどでは、`UAGENT_LOAD_INSTRUCTIONS=0`にすると読み込みません。[指示ファイル](ENVIRONMENT.ja.md#指示ファイル)を参照してください。

```
uag --non-interactive README.md
uag --non-interactive --workdir /tmp/project
```

______________________________________________________________________

## トークン表示

トークン数は、全画面表示の CLI では画面の一番下、GUI ではステータスバー、Web では入力欄の下に出ます。`:tokens` でも同じ1行を表示できます。

```text
ctx 48,210/200k (24%) | Session: in 120,430 / cached 98,000 / out 3,400
```

| 表示 | 意味 |
|---|---|
| `ctx 48,210` | 今の会話の大きさ。モデルが応答するたびに更新され、その後のツールの結果は次の応答で加わります。履歴を圧縮すると減ります |
| `/200k (24%)` | モデルが一度に扱える上限と、そのうち使っている割合。上限が分からないモデルでは出ません |
| `~`（数字の前） | 推定が混じっている印。最初の応答の前や、履歴を圧縮した直後などに付きます。次の応答が使用量を報告すると、たいてい正確な値に直ります |
| `in` | モデルに送った量の合計。`cached` を含みます |
| `cached` | `in` のうち、プロバイダーのキャッシュから読まれた分。多くのプロバイダーで料金が安くなります |
| `out` | モデルが返した量の合計。推論に使った分も含みます |

- 残りの余裕は `ctx` の割合で、使った量は `Session` の数字で分かります。
- `in` が `ctx` よりずっと大きくなるのは正常です。モデルは呼び出しのたびに会話の全体を入力として受け取り、その全体が毎回 `in` に足されます。ツールを使うと、1回の依頼の中でもモデルが何度も呼び出されます。
- `Session` の合計は、`uag` を起動し直すか、別のセッションに切り替えると 0 に戻ります。Web では部屋ごとに別々に数えます。
- プロバイダーが報告しない項目は出ません。画面の幅が足りないときは `ctx` だけになります。GUI では、マウスを重ねると残りも見られます。
- 請求額ではなく目安です。正確な使用量はプロバイダーの管理画面で確認してください。

`UAGENT_SHOW_USAGE=0` で非表示にできます。`:tokens` はそのまま使えます。

外部のプログラムは、同じ数字をデータとして受け取れます。非表示の設定には影響されません。

| 出力 | 場所 |
|---|---|
| AG-UI（`/agui/run`。`uag-sdk` が使います） | モデルを呼び出すたびに届く `token_usage` という CUSTOM イベントと、`RUN_FINISHED` の `context` と `usage`。`usage` は1回の実行の分です |
| エディター用の WebSocket サーバー | `chat` の結果の `context` と `usage` |

______________________________________________________________________

## Web サーバーのオプション (`uagw`)

### `--host <address>`

Webサーバーのバインド先アドレス（デフォルト: `127.0.0.1`、`UAGENT_WEB_HOST`で上書き可能）。

デフォルトでは、Web サーバーはローカルホスト (`127.0.0.1`) でのみリスニングします。ネットワーク上の他のマシンからアクセスできるようにするには、`--host 0.0.0.0` を使用してください。

```env
UAGENT_WEB_ALLOWED_ORIGINS=http://192.168.1.10:8000
```

```
uagw --host 0.0.0.0
uagw --host 192.168.1.10
```

### `--use-tool` / `--no-use-tool`

LLM へのツール定義の送信を有効または無効にします。 `UAGENT_USE_TOOL` を上書きします。

### `--computer-use` / `--no-computer-use`

Computer Use を有効または無効にします。 `UAGENT_COMPUTER_USE` を上書きします。

### `--no-frontend`

HTML テンプレートや静的なフロントエンドファイルを使用せずに、API のみを実行します。

### `--embedded`

セッションストアを無効にし、ツール管理ツールを非表示にします (`tool_catalog`, `tool_load`, `unload_tool`)。`UAGENT_LOAD_INSTRUCTIONS=1`を設定しない限り、指示ファイルも読み込みません。

______________________________________________________________________

## A2A サーバーオプション (`uaga`)

### `--host <address>`

A2A HTTP サーバーのバインド先アドレス（デフォルト: `0.0.0.0`、`UAGENT_A2A_HOST` で上書き可能）。

### `--port <number>`

A2A HTTP サーバーのポート番号（デフォルト: `8765`、`UAGENT_A2A_PORT` で上書き可能）。

### `--reload`

コード変更時のホットリロードを有効にする（デフォルト：オフ、`UAGENT_A2A_RELOAD`で上書き可能）。

```
uaga --host 127.0.0.1 --port 8080 --reload
```

### `--use-tool` / `--no-use-tool`

LLM へのツール定義の送信を有効または無効にします。 `UAGENT_USE_TOOL` を上書きします。

### `--computer-use` / `--no-computer-use`

Computer Use を有効または無効にします。 `UAGENT_COMPUTER_USE` を上書きします。

### `--embedded`

セッションストアを無効にし、ツール管理ツール (`tool_catalog`, `tool_load`, `unload_tool`) を非表示にします。`UAGENT_LOAD_INSTRUCTIONS=1`を設定しない限り、指示ファイルも読み込みません。

______________________________________________________________________

## 関連する環境変数

| 変数 | 説明 |
|---|---|
| `UAGENT_PROVIDER` | LLM プロバイダー名（起動時に必須） |
| `UAGENT_*_API_KEY` | 選択したプロバイダーの API キー |
| `UAGENT_WORKDIR` | デフォルトの作業ディレクトリ |
| `UAGENT_WEB_HOST` | Web サーバーのバインドアドレス（デフォルト：`127.0.0.1`） |
| `UAGENT_A2A_HOST` | A2A サーバーのバインドアドレス（デフォルト：`0.0.0.0`） |
| `UAGENT_A2A_PORT` | A2A サーバーのポート (デフォルト: `8765`) |
| `UAGENT_A2A_RELOAD` | A2A ホットリロードをデフォルトで有効にする |
| `UAGENT_LOCAL_MESSAGING` | ローカルUAG間メッセージ（既定: `on`、`off` で参加しない） |
| `UAGENT_LOCAL_MESSAGING_A2A` | A2Aのローカルメッセージendpointを有効化（`UAGENT_LOCAL_MESSAGING=on` との併用が必要） |
| `UAGENT_USE_TOOL` | `0`、`false`、`no`、または `off` に設定するとツールを無効化 |
| `UAGENT_COMPUTER_USE` | Computer Use をデフォルトで有効または無効にする |
| `UAGENT_SESSION_STORE` | セッションストアを有効または無効にする； 組み込みモードでは `0` が強制される |
| `UAGENT_PLUGIN_DIRS` | 追加のプラグイン検索ディレクトリ |
| `UAGENT_AUTO_SENTINEL` | `1`に設定すると、シングルLLMオートパイロット・センチネルモードを有効にする |
| `UAGENT_CONSECUTIVE_TOOL_CALL_LIMIT` | 同じtool名を使う連続ラウンドの上限（引数は異なっても可。複数toolのラウンドでリセット。デフォルト: `50`） |
| `UAGENT_MAX_TOOL_ROUNDS` | ユーザー操作あたりの最大 LLM/ツール実行回数（デフォルト: `512`） |
| `UAGENT_SHRINK_CNT` | メッセージ内のオプションの自動圧縮しきい値（`0`/未設定 = 無効） |
| `UAGENT_SHRINK_KEEP_LAST` | 縮小後に保持するメッセージ数（デフォルト: `20`） |
| `UAGENT_LANG` | インターフェースの言語（`ja`、`en` など） |

環境変数の完全な一覧については、[ENVIRONMENT.md](ENVIRONMENT.md)を参照してください。

______________________________________________________________________

## 例

### OpenAI を使用した最小限の起動

```
set UAGENT_PROVIDER=openai
set UAGENT_OPENAI_API_KEY=sk-...
uag
```

### 基本ツールのみを使用したローカル環境

```
set UAGENT_PROVIDER=ollama
set UAGENT_OLLAMA_DEPNAME=qwen2.5:7b
uag
```

### すべてのインターフェース上のWebサーバー

```
set UAGENT_WEB_HOST=0.0.0.0
set UAGENT_WEB_ALLOWED_ORIGINS=http://192.168.1.10:8000
uagw
```

または

```
set UAGENT_WEB_ALLOWED_ORIGINS=http://192.168.1.10:8000
uagw --host 0.0.0.0
```

### ローカルホスト上のカスタムポートで動作する A2A サーバー

```
uaga --host 127.0.0.1 --port 8080
```

### 小規模なモデルでツールを無効にする

```
uag --no-use-tool
```

### 非対話型のファイル処理

```
uag --non-interactive README.md
```
