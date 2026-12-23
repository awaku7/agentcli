# DEVELOP（開発者向け）

このドキュメントは **uag（ローカル ツール実行エージェント）** の開発者向けメモです。

- エントリポイント:
  - **CUI**: `python -m uagent`（コマンド: `uag`）
  - **GUI**: `python -m uagent.gui`（コマンド: `uagg`）
  - **Web**: `python -m uagent.web`（コマンド: `uagw`）

______________________________________________________________________

## XLSM静的解析

`spreadsheet_analyze` は `.xlsm` ブックを読み取り専用で解析します。ワークシート構造には `openpyxl`、埋め込みVBAの抽出には `oletools` を使用し、マクロは実行しません。シート、数式、結合範囲、VBAのプロシージャ・呼び出し関係、および注意が必要な処理をJSONまたはMarkdownで出力します。翻訳リソースは `src/uagent/tools/spreadsheet_analyze_tool.json` にあります。

## 0. 動作環境

- Python 3.11 以上（`pyproject.toml` の `requires-python` 準拠）
- Git（バージョン管理および一部ツールで必須）
- Windows / macOS / Linux

依存の最低バージョンは `pyproject.toml` だけを根拠にする。共通のインストーラー（`_pip_auto.install_with_status`。遅延 import、選んだプロバイダーの SDK、起動時の llmcapa の確認が使う）は、呼び出し側が版を指定しないとき、インストール済みの uag のメタデータ（`declared_version_spec`）を読む。下限を下回っていれば、上限も含む指定で上げる。上限を超えて入っているものはそのままにする（確認するのは下限だけ）。入っていなければ、その指定で入れる。`UAGENT_AUTO_INSTALL` の方針はいつもどおり適用する。このプロセスがすでに読み込んだパッケージは、ディスク上では上げるが、`sys.modules` からは外さない（NumPy などのネイティブ拡張は、1つのプロセスで2回は読み込めない）。そのプロセスでは古い版のまま動き、インストーラーが再起動を促す。そのため CLI の起動時の事前読み込みは、下限を下回る SDK を読み込まない（`below_declared_minimum`。メタデータを1回読むだけ）。`make_client` が最初の import の前に上げる。この確認のために `packaging` を必須の依存にしている。メタデータがない場合（ソースを `PYTHONPATH` で使うとき）は何も宣言されず、llmcapa は `llmcapa_util.LLMCAPA_VERSION_SPEC` を使う。

______________________________________________________________________

## 1. 主要コンポーネント / 関連ファイル

- **Core**: `src/uagent/core.py`
  - 会話履歴、ログ、Busy状態（ステータス）、UI連携、（圧縮/要約などの）周辺機能
- **CLI**: `src/uagent/cli.py`
  - 標準入力ループ、`:cd`/`:ls`/`:cp`/`:mv`/`:head`/`:tail` 等のコマンド、起動時処理（Mode A では `main()` 内で workdir 初期化）
  - `:head <path> [n]` は先頭 n 行（既定 20 行）を表示し、`:tail <path> [n]` は末尾 n 行（既定 20 行）を表示する
  - `:cp` / `:mv` は workdir 内の安全なファイル操作を使うコマンドとして扱う
- **フルスクリーン CLI 表示**: `src/uagent/cli_impl/console_view.py`
  - 下端のステータス行に、トークン帳簿の1行を既定で表示する。例:
    `ctx 48,210/200k (24%) | Session: in 120,430 / cached 98,000 / out 3,400`。
    `UAGENT_SHOW_USAGE=0` で非表示にできる。`:tokens` も同じ1行を出す。
    - `ctx` は今の会話がコンテキスト窓を占めている量、`Session` はセッションで使った量の累計。
      `~` は推定が混じっている印。
    - どちらも `src/uagent/runtime/token_ledger.py` が持つ。応答が報告した入力の大きさを基準にし、
      その後に増えたメッセージだけを推定する。
    - プロバイダーの使用量オブジェクトを読むのは `src/uagent/runtime/provider_usage.py` だけ。
      プロバイダーを足すときはここに書く。
- **LLM Orchestration**: `src/uagent/uagent_llm.py`
  - 対話ラウンド実行、tool call の実行、429等のリトライ制御
  - ラウンド / メッセージ / tool call のヘルパは以下に分割済み
    - `src/uagent/llm_helpers.py`
    - `src/uagent/llm_message_helpers.py`
    - `src/uagent/llm_round_helpers.py`
    - `src/uagent/llm_flow_helpers.py`
  - ラウンドループの一部は別モジュールにある（`uagent_llm` から再エクスポート）
    - `src/uagent/llm_loop_guards.py`: ツールのループガード（会話ごとの状態）
    - `src/uagent/llm_turn_context.py`: ターンごとのコンテキスト準備とラウンドのコンテキスト計画
    - `src/uagent/llm_responses_runtime.py`: Responses の続きの状態とリモート復旧
    - `src/uagent/llm_registry_round.py`: プロバイダレジストリ経由のラウンド
    - `src/uagent/llm_computer_use_nav.py`: Computer Use の URL 直接ナビゲーション
  - リトライ / backoff ヘルパは `src/uagent/llm_errors.py`
- **セッションストア（オプトイン、SQLite）**: `src/uagent/runtime/session_store.py`
  - `SessionStore` は接続、スキーマ、セッション、メッセージ、判断ログを持つ。その他の領域は mixin に分かれている: `session_store_tools.py`（ツール呼び出し・結果・コンテキスト）、`session_store_agent_state.py`、`session_store_receipts.py`（サブエージェントの receipt）、`session_store_compaction.py`、`session_store_index.py`（語の索引、検索、要約）
  - 共通の定義は `session_store_common.py`、接続と切断は `session_store_attach.py`。import は `session_store` から行う（公開名を再エクスポートしている）
- **Providers**: `src/uagent/providers/util_providers.py`
  - 環境変数に基づきクライアント生成（Azure/OpenAI/Bedrock/OpenRouter/Perplexity Router/Ollama/Gemini/Vertex AI/Grok/Claude/NVIDIA/DeepSeek/Z.AI/Alibaba/Moonshot/MiMo/LM Studio/MiniMax/Sakana/Sakura/Novita/Together/Vercel 等）
  - プロバイダキーの一覧は `src/uagent/providers/provider_caps.py` の `ALL_PROVIDERS` で一元管理。
    `detect_provider()` と `env_validate.py` はそこから参照する。追加時は `ALL_PROVIDERS` に追記すること。
- **Utilities**: `src/uagent/util_tools.py`
  - tools callbacks 注入、初期メッセージ構築、コマンド処理、補助関数
- **Startup init**: `src/uagent/runtime/runtime_init.py`（互換レイヤ）
  - `src/uagent/runtime/runtime_workdir.py`: `decide_workdir()` / `apply_workdir()`
  - `src/uagent/runtime/runtime_banner.py`: `build_startup_banner()`
  - `src/uagent/runtime/runtime_env.py`: `validate_or_exit_startup_env(context=...)`
  - `src/uagent/runtime/runtime_memory.py`: `append_long_memory_system_messages()`
- `runtime/runtime_init.py` は、利用可能なら起動時にカレントディレクトリの `.env` と `.env.sec` を読み込みます（`.env` を先に読み込み、`.env.sec` は `.uagent.key` があれば使って復号します）

関連ドキュメント:

- ツール作成方法: `src/uagent/docs/DEVELOP_TOOL.md`
- ホスト側 i18n: `src/uagent/docs/DEVELOP_I18N.md`（コンパイル: `python scripts/compile_locales.py` / QC: `python scripts/po_qc_summary.py`）

Web UI のアップロードは `<ルームの base>/.uagent_web_uploads/<ルーム>/` に保存する。サンドボックスを有効にすると、ルームのツールは隔離された作業場所の中だけで動き、作業場所からの相対パスしか受け付けない。そこでターンを動かす前に、そのターンのアップロードを、マネージャーの信頼できる経路 `stage_files` で作業場所の `attachments/<保存名>`（150文字を超える名前は、先頭・ハッシュ・拡張子を残して短くする）にコピーする（`web_impl/upload_staging.py`。子ワーカーに渡す場合は親プロセスが渡す前に、プロセス内で動かす場合はスコープを結び付けたあとにコピーする）。メッセージにはホストのパスではなく作業場所のパスを書く。添付の項目はブラウザから来るので、コピーするのはルームのアップロード先の直下にある通常のファイルだけで、失敗したらログに残してホストのパスのまま進む。画像と一緒に送ったファイル（PDF など）も、マルチモーダルのメッセージで名前とパスを伝えるようにした（以前は抜け落ちていた）。

添付の設定と振り分け（issue #680）は、AG-UI・Web UI・GUI で共通にした。`runtime/attachment_settings.py` に、以前は固定値だった上限をまとめた。`--attachment-max-count`（8）、`--attachment-max-total-bytes`（10485760）、`--attachment-inline-max-chars`（100000。0 なら埋め込まない）、`--attachment-native auto|off`、`--attachment-native-max-bytes`（0 はモデルの上限以外に制限なし）、`--attachment-native-max-pages`（0 は各アダプターの既定値で、Claude 100・Gemini 1000・OpenAI 制限なし。値を決めると1ファイルにもリクエスト内の PDF 全体にも効くが、モデル自身の上限は超えない。`attachment_routing.pdf_page_limit` を参照）、`--attachment-transcribe-max-bytes`（26214400。下の「ホスト側での代行実行」を参照）。どれも `uag`・`uaga`・`uagw`・`uagg` のオプションで、引数を解析した直後、最初に `.env` を読む前に、対応する `UAGENT_ATTACHMENT_*` 環境変数へ設定する。起動時の環境のスナップショットに入るので、`.env` より優先され、あとで読み直しても消えない（オプション > 環境変数 > 既定値）。環境変数の値が不正なら既定値に戻し、ログに残す。`GET /agui/capabilities`（AG-UI のゲートと bearer 認証）は実際に使う上限を返すので、クライアントは決め打ちしなくてよい。`attachment_routing.route_attachment` は、添付ごとに、プロバイダー自身の入力形式でも送る（`native`）か、パスだけで渡すかを決める。`native` には、`--attachment-native auto`、上限内のサイズ、アダプターの対応、モデルの対応がすべて要る。画像のアダプターとモデルの確認は、既存の `util_image.provider_allows_chat_vision`（プロバイダー登録の画像の送り方と llmcapa の vision。モデルが不明なら画像として送る）で、これを GUI・CLI に加えて AG-UI と Web UI でも使うようにした（CLI も、振り分けや設定で外れた画像と llama.cpp 向けの動画は埋め込まない。パスはもう入力文にある）。画像として送らない画像は、ほかのファイルと同じくパスで渡す（GUI も同じ。GUI の `analyze_image` の経路は、画像を受け付けないプロバイダーやモデルのときだけ使う）。そのまま送るかどうかの切り替えとサイズの上限は、GUI の llama.cpp 向けの動画にも効き、外れた動画はパスで伝える。文書・音声・動画は、`attachment_routing.ADAPTER_NATIVE_INPUTS` への登録と、llmcapa の対応（ファイル・音声・動画の入力、`document.input_mime_types`、`document.max_input_bytes`）が要り、モデルが不明ならパスで渡す。この表に載せるのは、アダプターがそのまま送れるもので、Gemini・Vertex AI の音声（10 MB まで）と、Claude の PDF（base64 の `document` ブロック。`providers/llm_claude.py` で本文の前に置く）。Claude の PDF は、リクエストの上限がプラットフォームによって違い、しかもリクエスト全体にかかるので1件24 MiB までとし、ページ数は既定で100まで（1M トークン未満の文脈での上限）とする。1ページごとにテキストと画像の両方のトークンを使うので、100にしておけば PDF が文脈を埋め尽くさない。`--attachment-native-max-pages` で、モデルの上限（llmcapa の `document.max_pages`。1M トークンの文脈なら600）まで引き上げられる。Gemini API の PDF もインラインで送る（`providers/llm_gemini.py`。generateContent では `inline_data` のパート、Interactions API では `document` のコンテンツ）。1件32 MiB・1000ページまでとする（公式ドキュメントでは1ファイル 50 MB・1000ページ、1リクエスト1000ページ、インラインのデータは1リクエスト 100 MB まで）。Vertex AI は PDF の上限がモデルごとに違うので、PDF は載せない。OpenAI の PDF は Chat Completions の `file` パート（`{"type": "file", "file": {"filename", "file_data": <data URL>}}`）として送り、Responses API では `responses_common.normalize_content_items` が `input_file` に直す。1件32 MiB までとする（公式ドキュメントでは1ファイル 50 MB 未満、リクエスト内のファイル合計 50 MB まで。ページ数の上限は記載がない）。Responses API では、Word・Excel・PowerPoint・RTF・ODT の文書も同じように送る（`NativeInput.responses_media_types`。Chat Completions の file パートは PDF だけを受け付け、テキストの形式は本文に入れる）。振り分けの時点ではそのラウンドの API がまだ決まっていないので、`capability_resolver.responses_transport_selected`（ラウンドと同じ決め方：`UAGENT_RESPONSES` のオン・オフ、なければ自動の判定）で予測する。API を知っている送る直前の変換（`use_responses_api`）は、こうした文書を Responses API のときだけ送り、それ以外はパスのままにする。AG-UI・Web UI・GUI は、PDF と同じく文書のバイト列を data URL として添付に付ける（`attachment_routing.document_attachment_data`）。パートは `runtime/provider_context.project_messages_for_provider` が `openai` のときに作るので、レジストリ経路と旧経路のどちらでも送られる。リクエスト全体で 45 MiB の予算を新しい PDF から数え、パートにした PDF と予算を超えた PDF は、送る側の写しの `attachments` から取り除く。ページ数の上限がないプロバイダーでも、PDF をそのまま送るにはページ数がわかる必要がある。PDF のページ数は pypdf で数え（`attachment_routing.pdf_page_count`）、数えられない PDF（pypdf が無い、壊れている、暗号化されている）はパスで渡す。AG-UI と Web UI は、そのまま送ると決めた PDF の添付に data URL を付け、GUI はそのまま送るファイルの添付を足す（`attachment_routing.native_file_attachments`）。CLI も、入力した文に書かれたファイル（`util_image.extract_file_paths`。引用符で囲めば空白を含むパスも可）のうち、モデルがそのまま受け取れる文書・音声を、画像と同じ確認に並べる（`cli_impl.main._build_cli_user_message`）。y と答えたときだけ添付し、それ以外は文だけを送って、モデルがツールで読む。ここでも API は予測するので、OpenAI の Office 文書は、そのラウンドが Responses API を使うときだけ対象になる。Claude に送るには、llmcapa がそのモデルのファイル入力を対応と答える必要がある（Anthropic のカタログは公式の PDF 対応ページから導く）。Claude のページ数と大きさの上限はリクエスト全体にかかるので、アダプターは送る会話全体で予算（既定で100ページ・24 MiB。ページ数は `attachment_routing.pdf_page_limit`）を数え、新しい PDF から入れる。Gemini のアダプターも同じように数える（1000ページ・48 MiB）。どちらも `attachment_routing.pdf_attachment_data` と `request_pdf_allowance` を使う。添付の項目にはページ数（`pages`）を持たせ、ページ数がわからない PDF や予算を超える PDF は document として送らない（パスは本文に残る）。Web UI は保存する履歴から添付を取り除くので、そのターンでそのまま送る PDF だけをターンの履歴メッセージに残し、ターンが終わったら取り除く。以降のターンにはパスだけが残る。GUI では PDF も画像と同じく会話の履歴に残るので、予算に収まる間は以降のターンでも送り直す。パスで渡すと決めた添付は、メッセージの `attachments` で `"native": False` を付け、すべての添付を読む Gemini のアダプターもそれを飛ばす。保存したファイルとそのパスは、どの場合も残る。

ホスト側での代行実行（`runtime/sandbox_host_broker.py`）は、サンドボックスのターンに、隔離されたワーカーからは届かないサービスを使わせる仕組みで、サンドボックスにネットワークも API キーも渡さない。今あるのは `audio_transcribe` の1つだけ。サンドボックスのツール一覧と一緒にモデルへ示し（固定の定義で `url` は無い）、サンドボックスのツールと同じ経路で扱う（`mxc_backend.sandbox_routed_tool_names`）。`MxcSessionManager.run_tool` はほかのサンドボックスの呼び出しと同じくスコープを確かめ、作業場所のパスの別名（`@A{n}/...`）を、単発実行のツールと同じく作業場所の相対パスに展開してから（ホスト側で `.uag/` の別名の保存ファイルを読むときは、単発実行のツールの場合も含め、同じくリンクをたどらず大きさに上限のある読み方をする）、ホストがそのスコープ自身の作業場所からファイルを読む。受け付けるのは単純な作業場所の相対パスだけ（絶対パス・`..`・`\`・`:` は不可）。`dir_fd` があるプラットフォームでは、ディレクトリとファイルを1段ずつ前のものからの相対で `O_NOFOLLOW` と `O_NONBLOCK` で開く（FIFO でホストが止まらない）。`dir_fd` が無い場合（Windows）は、開く前と後の両方で途中のシンボリックリンクとジャンクションを断り、開いたハンドルが作業場所の中で見つけたファイルと同じもの（ボリュームとファイル番号）であることを確かめる。そのうえで開いたハンドルで通常のファイルであることを確かめ、`--attachment-transcribe-max-bytes`（既定 26214400）で大きさを制限する。中身はホストの一時ファイルへ写すので、送る内容をサンドボックスが差し替えることはできない。文字起こしはホストの `UAGENT_AUDIO_TRANSCRIBE_*` の設定で `audio_transcribe_tool.transcribe_trusted_file` を通して行い、作業フォルダの確認は飛ばし、結果にはホストのパスではなく作業場所のパスを書く。知らない引数（`url` を含む）は断る。Web のプロセスワーカーでは、マネージャーを持つ親プロセスへサンドボックスの RPC で渡し、代行実行の呼び出しは RPC の120秒ではなく最大660秒待つ。AG-UI は、音声の添付には `audio_transcribe` を使うようモデルに伝える。

______________________________________________________________________

## 2. 全体アーキテクチャ（実行の流れ）

1. `uag` / `uagg` / `uagw` が起動。
1. 起動時初期化（主に `runtime/runtime_init.py`）
   - workdir の決定（CLI引数 `--workdir/-C`、環境変数 `UAGENT_WORKDIR`、または自動）
   - 必要ならディレクトリ作成し `chdir`
   - 起動バナー文字列を生成して表示
   - 利用可能ならカレントディレクトリの `.env` と `.env.sec` を読み込む
1. ツールをロード（`src/uagent/tools/__init__.py`）
   - 内部ツール: `src/uagent/tools/*.py` を探索して登録
   - 外部ツール: `UAGENT_EXTERNAL_TOOLS_DIR` の `*.py` をロード（任意）
1. プロバイダのクライアントを生成（`util_providers.make_client`）
1. UI（CLI/GUI/Web）が入力を受け取りイベントとしてキューへ積む
1. `uagent_llm.run_llm_rounds()` が対話ラウンドを実行
   - tool call があれば実行し、結果を履歴へ追加して再帰
   - 429 Rate Limit 等の backoff は `llm_errors.py` に実装

### Gemini / Vertex API mode

`UAGENT_GEMINI_API_MODE` は `gemini` と `vertexai` のメインチャット経路を明示的に上書きします。未設定時は `gemini_api_mode(model, provider)` が、llmcapaで該当モデル・プロバイダーの `interactions_api` 対応が確認できた場合のみInteractionsを選択し、不明・非対応なら従来の `generate_content` を使います。Interactionsを明示指定しても、カタログ上で非対応のモデルは拒否します。Vertex AI の Express モード（APIキーがあり `UAGENT_VERTEXAI_PROJECT` / `GOOGLE_CLOUD_PROJECT` がない状態）では、この変数でInteractionsを指定しても常に `generate_content` を使います。Interactions API はプロジェクト付きのパスが必要で、SDK は代わりに `/v1beta1/interactions` へ送って404になるためです（判定は `providers/util_providers.py` の `vertexai_express_mode()`）。Interactionsは `providers/llm_gemini_interactions.py` にディスパッチし、`store=false` のステートレス要求でUAGの会話履歴を送ります。思考署名やツール呼び出し履歴を再送できるよう、Interactionsの生ステップをassistantメッセージの `_gemini_content` に保持します。アダプターは Interactions API の改訂 `2026-05-20`（2026年5月26日からの既定）の `steps` 形式の応答を読み、すべての `interactions.create` で公式に記載された `Api-Revision: 2026-05-20` ヘッダーを付けて、その改訂に固定します（`_INTERACTIONS_API_REVISION`。Gemini API と Vertex AI の両方）。Google が既定の改訂を変えても、応答の形は変わりません。google-genai がこのヘッダーを付けるのは Live の Interactions だけです。新しい改訂へは、応答の読み取りと一緒に、意図して移ります。このモードではGenerateContent用キャッシュを作成せず、ストリーミングが有効でもAPI応答完了後に既存コールバック経由で一括表示します。

______________________________________________________________________

## 3. Tools システム（仕組みの概要）

### 3.1 ツールの発見と登録

ツールは `src/uagent/tools/` 配下のプラグインモジュールです。

登録条件:

- `TOOL_SPEC: dict` を持つ（OpenAI function schema 互換のメタデータ）
- `run_tool(args: dict) -> str` を持つ（実行関数）

ロード処理:

- `src/uagent/tools/__init__.py` が import 時に `_load_plugins()` を実行
- 登録情報、`get_tool_specs()`、`run_tool()` も `__init__.py` にある。補助処理は次の非公開モジュールに分かれ、パッケージから再エクスポートされる:
  - `tools/_manifest.py`: 遅延読み込み用のツール spec マニフェスト（キャッシュ）
  - `tools/_catalog.py`: `get_tool_catalog()` と CJK のクエリ分割（初回の検索時に読み込む）
  - `tools/_trace.py`: ツールの trace 行と、翻訳された実行前の説明文
  - `tools/_dynamic_commands.py`: `CMD_SPEC(S)` のコマンド登録（`_DYNAMIC_COMMANDS`）
- 内部ツールは `pkgutil.iter_modules()` で列挙して import/reload される
- `UAGENT_EXTERNAL_TOOLS_DIR` が指定されていれば、そこから `*.py` を追加ロードする

### 3.2 callbacks 注入（host → tools）

ツールからホスト（core）の機能を使うために、callbacks を注入します。

- `util_tools.init_tools_callbacks(core)` → `tools.init_callbacks(cb)`

特に `human_ask` は、stdin_loop/GUI 等と同期するために callbacks を使って状態共有します。

### 3.3 LLM に渡す tool specs

- `tools.get_tool_specs()` は、LLMへ送信するツール定義を返す
- 互換性のため、関数名を top-level `name` にミラーする場合がある
- `function.system_prompt` のような拡張フィールドは LLM送信時に削除される

### 3.5 Tool trace（実行ログ）

既定（`UAGENT_SHOW_TOOL_RESULTS=2`）では、実行前にローカライズ済みのアクション行を
stdout に表示します。専用の説明がないツールも、操作と主な対象（ファイル名・URL など）
だけの短い要約を表示します。この行は自由形式の本文をサイズだけで表します。表示行は
400文字以内です。

CLI と Web では、その下に引数の内容を表示します。パッチは色付きの差分で200行まで、ほかの
長い引数は先頭の20行までで、省いた行数を添えます。`UAGENT_TOOL_ARGS=full` で全部を
表示します。秘密情報はマスクします。環境変数、ヘッダー、鍵、エンコード済みデータ、
ログイン用コード、`secrets` ツールに渡す本文は、サイズだけを表示します。

`UAGENT_SHOW_TOOL_RESULTS=0` にすると従来の `[TOOL] 2025-... name=<tool> args=<masked-json>` 形式に戻り、`1` では従来のトレースに実行後の結果要約を加えます。
GUI/Web では、結果要約の行がホストのメッセージ表示ではツールメッセージの代わりになります。ただし、生成画像のように結果が `attachments` を持つものは例外で、ツールメッセージ自体も記録します。ホストが添付をインライン表示するためで、要約行では運べないからです。

Web クライアントへ渡す添付は、サーバー側のパスではなくバイト列そのものです。`_enrich_message_attachments`（`web_impl/helpers.py`）は、送り出す添付の項目を、画像・音声・その他のファイルの区別なく `data_url` にそろえます（項目が持つ base64、無ければファイルのバイト列を、画像の data URL と同じ 10 MB の上限で読む）。項目の `path` / `saved_path` / `file_path` は落とし、`name` が無ければファイル名から補います。相対パスはサーバーのプロセスの作業ディレクトリではなく、ルームの基点ディレクトリ（`/local-file` と同じ基点）から解決するので、別の場所にあるルームでも自分のファイルを読めます。バイト列を用意できない項目もパスは残さず、クライアントは名前だけを表示します。
トレース行の日時はオプトインで、既定では出ません。`UAGENT_TOOL_TRACE_TIMESTAMP=1` のときだけ表示します。
ツール側で `x_scheck.emit_tool_trace=false` を指定するとトレースを抑制できます。
`human_ask` は全モードでトレースを抑制します。`apply_patch` は diff ヘッダーから
対象ファイル名を表示します。詳細は `DEVELOP_TOOL.md` の 3.4.1 を参照してください。

### 3.5.1 大きな Tool Result の Artifact 化

`UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS`（既定: `100000`）を超える
テキスト形式の Tool Result は `<state-dir>/artifacts/`（通常は
`~/.uag/artifacts/`）以下へ保存されます。
LLM には全体ではなく、サイズを制限したプレビューと
`artifact://...` 形式の参照だけを渡します。

保存時には、利用可能であれば現在の SessionStore を使用し、一般的な
認証情報らしき値をマスクします。詳細が必要な場合は、読み取り専用の
`artifact_read` ツールで Artifact ID または参照を指定し、必要な行範囲
だけを取得します。現在のセッションに属さない Artifact は取得できません。

この処理はプロバイダ変換より前に行うため、Meta など特定プロバイダ専用の
メタデータを Tool Message に追加せず、全プロバイダで共通に利用できます。

SessionStore と Artifact の SQLite 接続は WAL モード、
`synchronous=NORMAL`、busy timeout を使用します。該当する接続では外部キー
も有効にし、Artifact 書き込みは一時ファイルへのコピー後にアトミック rename
します。共有 SessionStore 接続は直列化され、メッセージ置換と JSONL import は
単一トランザクションで実行します。セッション単位のメッセージ、Tool Call、
Policy Decision、Artifact の検索用インデックスも初期化時に作成します。
セッションを削除すると、新形式のグローバル Artifact のレコードとディレクトリも
削除します。旧形式の workdir 内 Artifact は意図的に変更しません。
SQLite または JSONL へ保存する前に、Tool Message のコピーから画像・音声・
PDF・スクリーンショット・MCP バイナリのインラインデータを bounded marker
へ置換します。メモリ上の UI / リモート向け attachment は変更しません。

### 3.5.2 Exec の途中経過（ストリーミング、バックグラウンド、自動スライス）

4 つの exec ツール（`cmd_exec_json`、`pwsh_exec`、`bash_exec`、
`python_exec`）は `tools/safe_exec_ops.py` の共通ストリーミング基盤を
使います。リーダースレッドが子の stdout/stderr を到着順にプロセス単位の
バッファへ取り込むため、終了前に出力を観測できます。最終結果のバイト列は
`subprocess.run()` が返すものと同一です（子はバイナリパイプで起動し、
リーダースレッドがテキストモードのデコードと universal newlines を
再現します）。割り込みとタイムアウトの挙動は従来どおりですが、割り込み時
の結果にも途中までの出力が含まれるようになりました（タイムアウト時は
従来から含まれていました）。

その上に `tools/exec_background.py` が `exec_id` をキーとする
バックグラウンド実行のレジストリを持ちます。

- 各 exec ツールは `background: true` でコマンドを開始し、`exec_id` を
  すぐ返せます。`exec_poll` は前回ポーリング以降の出力と状態を返し、
  `exec_kill` はプロセスツリーごと停止します。
- 自動スライス: 同期呼び出しがスライスしきい値を超えたらバックグラウンド
  へ移り、ツールタイムアウトまでブロックする代わりに
  `{running: true, exec_id, output so far}` を返します。この機能は
  オプトアウト方式で、`UAGENT_EXEC_PROGRESS`（ToolCallbacks の
  `exec_progress_enabled`）は既定で有効です。`0`/`false`/`no`/`off` に
  すると従来の同期のみの挙動に戻ります。スライスは
  `UAGENT_EXEC_SLICE_MS`（`exec_slice_ms`、既定 15000 ms、最小 250）です。
- 同時実行は最大 4 件で、それを超える開始は理由付きで拒否されます。
  バックグラウンド実行はメモリ上のみで、`exec_kill` かホスト終了で
  止まります。生成キャンセル（Esc）では止まりません。
- バックグラウンド実行の完了は、出力パイプの EOF ではなくメイン
  プロセスの終了で決まります。パイプを引き継いだ子孫プロセスが
  実行中扱いを引き延ばすことはなく、その後で書いた出力もキャプチャ
  バッファに入り、`exec_poll` で取得できます。開始時にプロセス
  グループを記録しておくため、完了後でも `exec_kill` やホスト終了で
  その子孫プロセスを止められます。子孫プロセスが生きている可能性の
  ある完了済みエントリは、保持件数の上限を超えても残し、その停止手段が
  切り捨てで失われないようにします。終了したのにゾンビとして残っている
  子孫プロセスは、この保持の判定では生きている扱いにしません。記録した
  グループがすでになくなっている場合は、再利用されたかもしれない
  グループ ID へ信号を送らず、停止手段の所有をそこで手放します。
- バックグラウンド実行が終わると、ホストの event queue へ
  `{"kind": "exec_job_notice", ...}` がちょうど 1 回だけ入ります
  （`sub_agent_job_notice` と同じ形）。終了コードと、未ポーリングの
  出力が残っているかを含み、CLI が 1 行の通知として表示します。
  さらに CLI は、次のラウンド境界で LLM にも届けます（タイマー
  イベントとして付け替え、本文は上限のある通知文だけにし、出力
  そのものは入れません。中身は LLM が `exec_poll` で取りに行きます）。
  ただし `exec_poll` が終端状態と全出力をすでに届けている場合は
  LLM への受け渡しを抑止し、受け渡し自体もちょうど 1 回だけに
  なります（`exec_background.claim_notice_llm_delivery`）。
  通知の失敗が実行に影響することはありません。
- Web では、コマンドはルームに結び付いたワーカープロセスで動きます。
  常駐ワーカーは通知の受け取り口（`web_impl/exec_notices.py`）を持つ
  ので、自動スライスが Web でも働きます。通知はワーカーのパイプを通って
  ルームに表示され、コマンドを始めた人としてターンを始めます。その人が
  接続していなければ、ルームの次の発言と一緒に LLM へ渡します。
  ワーカーが入れ替わるときは、そのコマンドを止めてルームに表示します。
  常駐ワーカーがない場合（`UAGENT_WEB_WARM_WORKERS=0`、ルームワーカーが
  1 つ、サンドボックス）と A2A では、従来どおり終了を待ちます。

フォアグラウンド実行中は、新しい出力行がツールトレースの下にも表示
されます（末尾行のみ、ANSI 除去）。この表示は `tools/_trace.py` 経由の
ベストエフォートで、実行には影響しません。`exec_poll` で取得した
新しい出力も、同じ形で末尾の数行を表示します。

- **ツールレベル (`tool_level`)**: `TOOL_SPEC` に指定してロードを制御します。`-1` は無効、`0` は有効、`1` は条件付きロード（デフォルト無効）です。

### 3.6.2 GPT-5.4+ / Responses API のツール送信フロー

`UAGENT_RESPONSES=1` かつ OpenAI/Azure + GPT-5.4+ の場合、ツール送信方法が変わります:

**デフォルト (native mode)**: 全ツールをサーバに送信し、サーバ側 `tool_search` が絞り込みます。管理ツール(`tool_catalog`/`tool_load`/`unload_tool`)も含まれます。対象の OpenAI/Azure Responses リクエストには `context_management: [{"type":"compaction","compact_threshold":...}]` を明示的に付け、閾値にはローカルの auto-shrink と同じ値を使います。対象かどうか（`is_server_side_compaction_enabled`）は、まず `responses_manager.py` のプロバイダ表で、その経路がコンパクションを送れるか（OpenAI と Azure だけ）を見ます。その中では、llmcapa がモデルを知っていれば llmcapa が決め（`server_compaction_forms` に `"threshold"` が必要）、llmcapa にコンパクションの情報が無いモデル（独自の名前を付けた Azure のデプロイなど）はプロバイダの既定のままです。つまり llmcapa はモデルごとに止めることはできても、経路が対応していないプロバイダで動かすことはありません。3つの呼び出し箇所（リクエスト、ローカルの auto-shrink を飛ばす判定、構造化 auto-shrink の投影）はどれも同じ `depname` を渡すので、判定は必ずそろいます。有効化後は、入力トークン数が閾値を超えたときにサーバ側で自動圧縮されます。この経路では `/responses/compact` を別途呼び出しません。なお、プロバイダが構造化エラー `context_length_exceeded` を返した場合、UAG は古い履歴を削ったうえで最新のユーザー要求を保持し、最大1回だけ再試行します。永続化された会話履歴は変更しません。

**`UAGENT_GPT54_TOOL_SEARCH=legacy`**: クライアント側で `_select_tool_specs_legacy()` がツールを絞り込みます。初期は `tool_catalog`/`tool_load`/`unload_tool`/`human_ask` のみ送信され、LLM が `tool_catalog` で発見 → `tool_load` で動的ロードします。

**`UAGENT_GPT54_TOOL_SEARCH=native`**（明示指定）: デフォルトと同じですが、管理ツールが除外されます。`_should_preload_lazy_specs()` が True になり、サーバー側の絞り込み用に利用可能なツール定義が登録されます。

**Gemini/Vertex Interactions Tool Retrieval**: 選択中のモデルについて llmcapa が `tool_search` を肯定し、Gemini API モードが `interactions` の場合、UAG は `{"type":"tool_search"}` と `defer_loading: true` を付けた関数定義を送ります。スキーマはプロバイダ側が必要時に取得しますが、関数の実行は通常の権限チェックを通して UAG が行います。能力情報が不明なら既存の `tool_catalog` フローを使います。`UAGENT_GPT54_TOOL_SEARCH` とは独立しています。Provider extra は `google-genai[httpx]>=3.9.0,<4` を使用します。SDK 3.x の既定が `v1` のため、Gemini Developer API の Tool Retrieval では `v1beta` を明示します。

**Anthropic Messages の Tool Search**: 選択中の Claude モデルについて、llmcapa が Messages API 上のサーバー側 `tool_search` を肯定した場合、公式の `tool_search_tool_bm25_20251119` と登録済みツール定義を送りますが、冗長な管理用ブートストラップの `tool_catalog` / `tool_load` / `unload_tool` は除外します。遅延定義には `defer_loading: true` を付け、よく使うツールの一部は即時利用できる状態にします。`server_tool_use` / `tool_search_tool_result` を含む Anthropic の応答ブロックはそのまま履歴に保持して次のリクエストへ再送し、発見された通常の `tool_use` は従来どおり UAG の権限チェックを通して実行します。能力情報が不明なら既存フローにフォールバックします。`UAGENT_ANTHROPIC_TOOL_SEARCH` は `native`（デフォルト、BM25 優先）、`bm25`、`regex`、`off` を指定できます。選択された形式も llmcapa の能力情報で検証します。

**Anthropic のプロンプトキャッシュ**: 直接の Claude 経路でのみ、UAG は安定した明示ブレークポイントを2つ置きます。最後の通常のツール定義とシステムブロックです。あわせてトップレベルの自動 `cache_control` も送り、そのブレークポイントが毎回最後のキャッシュ可能ブロックへ移るため、伸びていく会話もキャッシュから読まれます。互換ゲートウェイにはこれらの指令を送らず、各ゲートウェイ自身のキャッシュ方針に従います。トップレベルの指令を拒否された場合は、自動キャッシングなしで1回だけ再試行します。`UAGENT_CLAUDE_CACHE_TTL` は2つの安定ブレークポイントの TTL を選びます。既定は両方とも1時間キャッシュです。サーバー側ツール検索ではツール定義は固定の一式で送られるため前の部分が安定し、長めの保持で対話の5分を超える間隔もカバーできます。長い TTL を短い TTL の後ろには置けないため、2つの層は同じ TTL を使います。`5m` を設定すると両方とも5分の ephemeral キャッシュになり、それ以外の値は既定の1時間のままです。長い TTL のエントリは短い TTL より前に置く必要があるため、自動ブレークポイントは常に5分のままです。

**Anthropic のサーバーコンパクション**: 直接の Claude 経路では、オンデマンドコンパクションに対応するモデル（llmcapa がそのモデルを知っていれば llmcapa が決める。`server_compaction_forms` に `"on_demand"` があるかを `llmcapa_util.server_compaction_forms` で見る。知らなければ `_claude_on_demand_compaction_by_name` のモデル名の規則で決める。規則は Fable 5 以降、Mythos 5 以降、Opus 4.6 以降 / 5 以降、Sonnet 4.6 以降 / 5 以降、Haiku 5.5 以降）で、Anthropic のサーバー側コンパクション（ベータ `compact-2026-09-04`）を使います。セッションが新しいユーザーターンで再開したとき、間隔が `UAGENT_CLAUDE_COMPACTION_IDLE_MIN` 分（既定10分）以上空いていて、変換後の履歴が推定 `UAGENT_CLAUDE_COMPACTION_MIN_TOKENS` トークン（既定50000）以上ある場合、UAG はまず履歴だけを別の要約リクエストで送り、返ってきた署名付き compaction ブロックに置き換えます。ブロックは、置き換えたメッセージの指紋と一緒にセッションストア（`server_compaction_states` の provider `claude`）へそのまま保存され、履歴の先頭がそのメッセージの間は後のターンでも使い続けます。履歴が一致しなくなった場合や、API がブロックを拒否した場合は、ブロックを捨てて履歴全体を送ります。ツールのループの途中ではコンパクションは起きず、要約が失敗したり空だったりした場合は履歴全体でそのまま進みます。無効にするには `UAGENT_CLAUDE_SERVER_COMPACTION=off` を設定します。

**xAI（Grok）のサーバーコンパクション**: Grok の gRPC 経路（レジストリのランタイム `grok_runtime.py` と、フォールバックの `llm_grok_round.py` の両方）では、`providers/xai_compaction.py` が xAI のオンデマンドコンパクション（xai_sdk の `client.chat.compact_context`。xAI には自動のしきい値方式がありません）を使います。対象は llmcapa が `"on_demand"` を持つと報告するモデルだけで、モデル名の規則はありません。新しいユーザーターン（ツールのループの途中では起きません）で、それより前の履歴が推定 `UAGENT_XAI_COMPACTION_MIN_TOKENS` トークン（既定50000）以上あり、次のどちらかに当たるとき、UAG はその履歴を圧縮します。セッションが `UAGENT_XAI_COMPACTION_IDLE_MIN` 分（既定10分）以上空いたとき、またはリクエストがモデルの長文脈料金のしきい値（llmcapa の `extra.long_context_threshold_tokens`、`llmcapa_util.long_context_threshold_tokens`）に届きそうなときです。先頭の system メッセージは圧縮せず、圧縮結果はその直後に置きます。圧縮結果は毎回 xai_sdk と同じ形（`encrypted_content` を持つ `ROLE_USER` メッセージ）で組み立て直します。圧縮結果（`{"id", "encrypted_content", "model"}`）は、置き換えたメッセージの指紋と一緒に `server_compaction_states`（provider `grok`）へ保存し、履歴の先頭がそのメッセージのままで、モデルも同じ間は使い続けます。後で条件に当たったときは、新しいターンと一緒に圧縮し直します。圧縮が失敗したり空だったりした場合、履歴の先頭が書き換わった場合、モデルを変えた場合、圧縮結果を使ったリクエストが失敗した場合は、どれも履歴全体を送ります。ローカルの auto-shrink は安全網として残ります。圧縮の呼び出しの使用量は、そのラウンドの使用量に加えます。無効にするには `UAGENT_XAI_SERVER_COMPACTION=off` を設定します。プロバイダの列ができる前のストアにある Claude の行は、`SessionStore` を開いたときに `claude_compaction_states` から `server_compaction_states` へ移します。

**OpenRouter Responses の Tool Search**: Responses API を使用し、llmcapa が選択中モデルのサーバー側 `tool_search` と `regex` variant を肯定した場合、UAG は `{"type":"openrouter:tool_search"}` と `defer_loading: true` を付けたツール定義を送ります。`human_ask` / `calculator` / `fetch_url` / `search_web` / `python_exec` は即時利用可能にし、`tool_catalog` / `tool_load` / `unload_tool` は除外します。ツール実行は従来どおり UAG が行い、通常の権限チェックを通します。応答がステートレスなため、型付き入力項目と生の Responses 出力項目（推論・検索状態を含む）、対応する `function_call_output` を次のリクエストへ再送します。OpenRouter側機能はベータで、現時点では `regex` variant のみです。`UAGENT_OPENROUTER_TOOL_SEARCH` は `native`（既定、llmcapaで対応確認時）、`legacy`、`off` を指定でき、`UAGENT_GPT54_TOOL_SEARCH` とは独立しています。能力情報が不明、または履歴の生出力がない場合は既存フローにフォールバックします。

**OpenRouter Messages の Tool Search**: `UAGENT_OPENROUTER_API=messages` で Anthropic互換 Messages API 経路を選択します。Anthropic SDK の base URL は `https://openrouter.ai/api`（`UAGENT_OPENROUTER_MESSAGES_BASE_URL` で上書き可能）です。llmcapa が Messages のサーバー検索と `regex` を肯定した場合、UAG は `tool_search_tool_regex_20251119` と遅延関数定義を送り、Anthropic形式の応答ブロックをそのまま継続履歴に保持します。ツール実行は UAG の権限チェックを通します。この設定がなければ既存の Chat / Responses API 経路を維持します。

**DeepSeek Responses の client-side Tool Search**: llmcapa が `deepseek-flash` の Responses API 上で client 実行を肯定した場合、UAG は `{"type":"tool_search","execution":"client"}` を送信します。返された `tool_search_call` をローカルの `tool_catalog` 検索に渡し、対応する `tool_search_output` と一致した関数スキーマを履歴へ追加します。実関数の実行は通常の UAG 権限チェックを通します。履歴はステートレスに再送し、`previous_response_id` は使いません。Chat Completionsでは非対応で、llmcapaが非対応とする `deepseek-v4-pro` では有効になりません。`UAGENT_DEEPSEEK_TOOL_SEARCH` は `native`（既定、llmcapaが対応確認時）、`legacy`、`off` を指定でき、GPT-5.4/OpenRouterの設定とは独立しています。

**DeepSeek Messages の Tool Search**: `UAGENT_DEEPSEEK_API=messages` で Anthropic互換 Messages API を選択します。base URL は `https://api.deepseek.com/anthropic`（`UAGENT_DEEPSEEK_MESSAGES_BASE_URL` で上書き可能）です。llmcapa が対応を肯定する `deepseek-flash` では、`tool_catalog` によるローカル検索結果を `tool_reference` ブロックへ変換し、定義済みの遅延ツールを会話中に追加します。発見後の関数実行も UAG が通常の権限チェックを行います。`UAGENT_DEEPSEEK_TOOL_SEARCH=legacy` / `off` で遅延読み込みを無効にできます。`deepseek-v4-pro` は llmcapa が非対応とするため有効になりません。Chat Completions経路は変更しません。

**Bedrock の経路**: 既定は Converse API 経路です（`providers/llm_bedrock_converse.py`、boto3 の `bedrock-runtime` クライアント）。boto3 は base 依存ではなく、Bedrock を使うときに遅延インストールされます。リージョンは `UAGENT_BEDROCK_REGION`（なければ `AWS_REGION` / `AWS_DEFAULT_REGION` / 有効な AWS プロファイル）から解決し、資格情報は標準の AWS チェーンを使います。起動時チェックで必須なのはリージョンだけです。`UAGENT_BEDROCK_BASE_URL` を設定するとクライアントの `endpoint_url` として使い（VPC エンドポイントやプロキシ向け。ゲートウェイ形式の `/openai/v1` は取り除きます）、`UAGENT_BEDROCK_API_KEY` を設定すると Bedrock API キーとして、boto3 セッションのトークンプロバイダチェーンに `AWS_BEARER_TOKEN_BEDROCK` の Bearer トークンとして登録します（専用の環境マッピングで保持し、クライアントの Config で `signature_version="bearer"` を固定します。botocore が Bearer 認証を優先するか判定するときに読むのはプロセス環境だけなので、この固定がチェーン内の SigV4 資格情報より Bearer を優先させます。キーはこのクライアントだけに効き、プロセス環境は変えないため、後から作るクライアントは自分の資格情報をそのまま使えます。AWS のアクセスキーがなくても認証できます）。既定のモデル ID は `global.openai.gpt-6-luna`（`UAGENT_BEDROCK_DEPNAME`）です。Converse にはサーバー側ツール検索がないため、ツール発見は selected-schemas に fail-closed します。`UAGENT_BEDROCK_API=messages` で InvokeModel（Messages）経路、`gateway` で OpenAI 互換ゲートウェイ経路を選べます。ゲートウェイ経路では、AWS 公式ホストのベース URL を正規化します。Converse 用に設定した素の `bedrock-runtime` / `bedrock-mantle` のエンドポイントには、OpenAI 互換の面がある `/openai/v1` を補い、`/v1` や `/openai/v1` で終わるベースはそのまま保ち（Mantle では大半のモデルが `/v1`、一部が `/openai/v1` です）、`/openai/v1/responses`、`/openai/v1/chat/completions`、`/v1/responses`、`/v1/chat/completions` で終わる完全なリクエスト URL はベースの形に戻します。それ以外のホストはそのまま使います。プロンプトキャッシュは Converse の `cachePoint` ブロックを使い、Messages 経路と同じ配置にします。システムブロックの後とツール定義の後に固定のブレークポイントを置き、最後のメッセージの末尾に移動するブレークポイントを置いて、伸びていく会話をキャッシュから読めるようにします（ツールなしの補助呼び出しではシステムのブレークポイントだけを残します）。固定のブレークポイントには既定で1時間の TTL（`ttl: "1h"`）を付けます（Messages 経路と同じ）。`UAGENT_BEDROCK_CACHE_TTL=5m` で Bedrock 既定の5分にできます。1時間の TTL を拒否するモデルには既定の TTL で再試行し、cachePoint 自体を拒否するモデルには cachePoint なしで1回だけ再試行します。拒否はモデルごとにプロセス内へ覚え、次回からは最初から対応する設定で送るので、毎ターンの無駄な再試行はしません。llmcapa のプロンプトキャッシュ記録がそのモデルをカバーしている場合は、再試行ではなく記録で決めます。Converse 経路で明示キャッシュに対応していないと記録されたモデル（明示対応が否定されている、`bedrock-runtime` エンドポイントで否定されている、または明示対応が他の API に限定されている）には cachePoint ブロックを一切送らず、対応しているモデルでは TTL を記録の許容値に丸め、ブレークポイントを記録されたフィールドに限ります。記録のないモデルは従来どおり再試行で合わせます。 `UAGENT_BEDROCK_PROMPT_CACHE=0` でこの経路のプロンプトキャッシュを無効にできます。キャッシュの読み書きは usage の `cacheReadInputTokens` / `cacheWriteInputTokens` で返り、Messages 経路と同じキーにそろえて記録します。

**その他のプロバイダ**: 通常の Chat Completions / Responses API パスを使用します。ツールは `tool_catalog` → `tool_load` で個別に発見・動的ロードできます。`UAGENT_GPT54_TOOL_SEARCH` の影響は受けません。

**発見の診断（オプトイン）**: `UAGENT_DEBUG_TOOL_DISCOVERY=1` を設定すると、ツールを送信するラウンドごとに JSON 1 行がログディレクトリの `tool_discovery.jsonl` に追記されます。各行には発見の判定（`mode`、`reason`）、プロバイダ/モデル、`tool_catalog` が送信ツールに含まれていたか（`catalog_sent`）が入るので、想定外に `tool_catalog` が呼ばれたラウンドを後から確認できます。デフォルトはオフで、オフ時は環境変数の確認だけです。

**プロンプトの誘導文のリコンサイル**: システムプロンプトはセッション開始時に一度だけ作られ、経路が環境変数由来の場合もあるため、tool_catalog の誘導文が後のラウンドの実際の発見モードと食い違うことがあります（例: セッション途中のモデル切替）。`_run_one_round` で意味変換の直前に、そのラウンドの経路でプロンプトを作り直し、古い variant を持つシステムエントリを差し替えます。差し替えが起きたときは `[System Prompt] Rebuilt for ...` と表示します。共有経路に置いているのは意図的で、デフォルトで有効なレジストリ経路は OpenAI 互換フォールバックの前に返るため、フォールバック内に置くとそのラウンドには届きません。また意味変換の前に置いているのも意図的で、翻訳が有効なとき変換はシステムエントリの文面を書き換えるため、変換後にリコンサイルすると送信用の文面を認識できなくなります。sub-agent は役割専用プロンプトを使い誘導文を持たないため、影響を受けません。

**`previous_response_id` 継続**:

- OpenAI/Azure Responses: 有効な `resp_*` のときツールループ間で `previous_response_id` を保持。
- **Grok / OpenRouter / DeepSeek client Tool Search**: `previous_response_id` は送らず、ローカル全履歴を再送します。OpenRouter の通常経路は `input` を文字列化し、OpenRouter native Tool Search と DeepSeek client Tool Search は型付き Responses 項目と検索状態を再生します。
- stale rid / `invalid_prompt` / `APIResponseValidationError`（文字列 `error.code` 等）時: rid クリア、`responses_state["_stale_rid_occurred"]` 設定、全履歴で 1 回リトライ。2 回目失敗で continuation クリア。
- Compat 除去: `apply_openrouter_responses_compat` と `_normalize_openrouter_send_kwargs` は常に `previous_response_id` を pop。

**auto-unload**: `previous_response_id` が設定されている場合（全プロバイダ）、または native GPT-5.4 tool_search / Gemini Interactions Tool Retrieval / OpenRouter Responses Tool Search / DeepSeek Responses client Tool Search が有効な場合はスキップされます。

詳細は `TOOL_FLOW.md` を参照してください。

### 3.7 Agent Skills のライフサイクル

- `:skills` は、選択したスキルを**そのターンのユーザーメッセージ**として、現在の位置に追加します（`util_message.build_skill_user_message`）。1行目は読める形の `[Skill] <名前> (<パス>)` で、その後にスキル本文と実行の指示が続きます。有効化の記録（名前、パス、宣言された `allowed-tools`、フックのダイジェスト、`seq`、`active`）は、メッセージの `_uagent_skill` キーに入れます。このキーはセッションログとセッションストアに残り（読み込み直しでは `normalize_message_from_log` が残します）、プロバイダへの送信前に `project_messages_for_provider` が取り除きます。新しいメッセージより前は何も変わらないので、プロンプトキャッシュ、Responses の継続、Gemini のキャッシュはそのまま使えます。`UAGENT_SKILL_INJECTION=system` にすると以前の動きに戻ります。この場合は、先頭の system ブロックの末尾に `[SKILL] name=… path=… allowed-tools=… hooks_sha256=… seq=…` の system メッセージを入れます（確認文は「system-level instruction」となり、Responses の継続をリセットし、Gemini のキャッシュをクリアします）。設計: `docs/archive/SKILL_INVOCATION_MESSAGE_DESIGN.md`（#665）。
- どちらの形式も、すべての場所で有効化の記録として扱います（Web ワーカーの reconcile、`:skills active`、重複チェック、`:skills clear`、`finish_skill`）。スキルを終えるとき、`[SKILL]` system メッセージは今までどおり削除しますが、ユーザー形式のメッセージは `active: false` にするだけです（過去のユーザーメッセージを消すと履歴が書き換わり、プロンプトキャッシュが壊れ、サーバー側コンパクションの圧縮結果も無効になるため）。`finish_skill` は、スキルが終わったことをツールの結果で伝えます（ツール呼び出しとその結果の間にはメッセージを入れられないため）。`:skills clear` は、`[Skill finished] …` というユーザーのメモを1つ足します（`_uagent_skill_note`）。
- 有効なユーザー形式のスキルのメッセージは、要約で消しません。`shrink_messages` と `compress_history_with_llm` は、縮約で落ちるときに要約の直後へ戻します。構造化縮約の投影は、チェックポイントより古いものをチェックポイントの要約の直後に残します。Claude と xAI のサーバー側コンパクションは、圧縮結果がそのメッセージを含むとき、圧縮結果の直後に送り直します（送信用のコピーには記録がないので、本文で見分けます。`skill_history.active_skill_message_contents`）。終わったスキルのメッセージは、ほかのメッセージと同じく要約・圧縮されます。`:skills apm use` も同じモードに従います。既定では同じ組み立て処理でスキルをユーザーメッセージとして追加し（コンパクションの経路のために本文も記録します）、`UAGENT_SKILL_INJECTION=system` のときは、これまでどおり `[SKILL]` の system メッセージを入れます。
- スキルメッセージはセッションログに保存され、再読込時に復元されます。
- 付属ファイルは先に読み込みません。スキルメッセージの最後に `[Skill files]` の案内を付け、スキルのディレクトリと、必要なときだけ `skills_read_file` で読むことを伝えます。このツールは行の範囲を返します（`start_line` は1から、`max_lines` は既定500・最大5000。返す文字数は60,000まで。1行がそれより長いときは切って `line_truncated` を付けます）。結果には `start_line`・`end_line`・`total_lines`・`has_more`・`next_start_line` が入ります。ファイルサイズの上限 `maxb` は変わりません。
- スキルの一覧で使う `load_skill_frontmatter_only` は、SKILL.md を閉じの `---` までしか読みません。2MB のサイズ上限は、ファイルサイズで引き続き確認します。
- スキルを探す場所（`agent_skills_shared.get_skill_roots`）は、優先度の高い順に次のとおりです。`UAGENT_SKILLS_DIRS`（スコープ `configured`）、作業ディレクトリのプロジェクト（`project`）の `./.agents/skills`、`./.uag/skills`、`./skills`、`./.claude/skills`、`./.cursor/skills`、`./.github/skills`、`./.uag/plugins/*/skills`、`./.claude/plugins/*/skills`、ユーザー（`user`）の `~/.agents/skills`、`~/.uag/skills`、`~/skills`、`~/.claude/skills`、`~/.uag/plugins/*/skills`、`~/.claude/plugins/*/skills`。同じ名前のスキルがあるときは、先の場所のものを使います（プロジェクトがユーザーより優先）。`skills_list` はもう一方に `shadowed_by` を付け、カタログはログに警告を出して除きます。
- プロジェクトの場所は、信頼したプロジェクトでだけ探します。リポジトリが黙ってスキルを追加できないようにするためです。`:skills trust` は作業ディレクトリを `<状態ディレクトリ>/trusted_skill_projects.json` に記録し（その下のディレクトリにも効きます）、`:skills untrust` は削除し、`:skills trusted` は一覧を表示します。ホームディレクトリは常に信頼済みとして扱います。組み込みモード（`--embedded` / `UAGENT_EMBEDDED=1`）では、対話のコマンドなしで動くため、どのプロジェクトも信頼済みとして扱います。信頼していないプロジェクトにスキルがあるときは、プロジェクトごとに一度だけ通知し、そのスキルは探しません。
- 探索には上限があります。各場所から6階層まで、2000ディレクトリまでで、`.git`、`node_modules`、`__pycache__`、`.venv`、`venv` は飛ばします（`iter_skill_dirs`）。
- セッション開始時に、`build_initial_messages` が `[SKILL CATALOG]` のシステムメッセージを1つ追加します（`runtime/skills_catalog.py`）。各スキルの名前・説明・SKILL.md の場所を `<available_skills>` で並べ、合うスキルは `skills_load` で有効にするようモデルに伝えます。スキルがないとき、`UAGENT_SKILLS_CATALOG=0` のとき、サンドボックスモードのとき（スキルの場所はホストのディレクトリのため）、起動時にツールが無効（`--no-use-tool` または `UAGENT_USE_TOOL=0` で決まる `core.tools_enabled`）のときは追加しません。カタログを送るときは、`skills_load` と `skills_read_file` を読み込んで固定します（`skills_catalog.ensure_skill_tools`。組み込みモードでは `tool_load` が隠れているため）。`enable_single_tool(append=True)` で読み込むので、`--enable-tool` で指定したツールの後ろに並びます。`:skills trust` / `untrust` は、今の履歴のカタログを作り直します。ツールを無効・有効にする（`:tools off|on`、Web の切り替え）と、カタログを外す・戻します。モデルがツールに対応しておらず自動で無効にしたときも、再試行とその後のラウンドでカタログを外します。カタログが変わった履歴は、次のラウンドでシステムメッセージを送り直します（Responses の続きはリセットします）。プロジェクトの指示ファイルと同じく、`:load` では引き継ぎません。
- 読み込みは寛容に、検証は厳密に扱います。`skills_load` とカタログは、壊れた frontmatter を、コロンを含む値を引用符で囲んで一度だけ読み直します（`parse_frontmatter_yaml(lenient=True)`）。名前に問題があるスキルも、ログに警告を出して一覧に入れます（名前がなければディレクトリ名を使います）。説明がないスキルや frontmatter が読めないスキルは除きます。`skills_validate` は、これらをすべてエラーとして報告します。
- モデルが自分で呼んだ `skills_load` は、ユーザー形式の有効化に変えます（`runtime/skill_load_activation.py`。`_execute_tool_calls` から呼びます）。ツール結果は短い案内（パス、`resources`、フック）に置き換え、`build_skill_user_message(selected_by_user=False)` で作ったスキルメッセージを、そのラウンドのツール結果の後ろに追加します（`:skills` の「ユーザーが選んだ」という文ではなく、モデルが読み込んだこと、必要なら別のスキルも読み込めることを伝えます）。これで短縮・縮約・構造化縮約の投影・Claude/xAI のコンパクションが `:skills` の有効化と同じように扱い、読み込んだ定義（frontmatter と本文。記録の `definition_sha256`）が変わっていなければ、もう一度読み込んでも `already_active` を返して重複を防ぎます。定義が変わっていれば、前の有効化を終え（`_clear_skill_messages`）、新しい指示を送り直します（`superseded`）。Responses API の続きでは、ツール出力の後にユーザーメッセージを置けないため、本文はツール結果に残し、そのメッセージに `_uagent_skill_load`（パスと定義のダイジェスト）の印を付けます。重複を防ぐのは、印の付いたメッセージが履歴に残り、スキルが実行時にも有効な間だけです（定義が変わって送り直したときは前の印を外します。アーティファクトとして保存されるほど大きい結果は、プレビューしかモデルに届かないため印を付けません）。縮約で消えた後は、もう一度読み込めます。`skills_load` の結果は `UAGENT_TOOL_RESULT_MAX_CHARS` の対象外です（`runtime.history.UNBOUNDED_RESULT_TOOLS`）。アーティファクト化のしきい値を超える結果は、これまでどおりアーティファクトとして保存します。
- 名前での実行（`runtime/skill_invocation.py`）: `:skills <名前> [依頼]` はスキルを直接選びます（`find_skill`。`<プラグイン>:<スキル>` は `.../plugins/<プラグイン>/skills/` の下のスキルに一致します）。`util_tools.handle_command` は、組み込みとツール登録のコマンドをすべて試した後、「Unknown command」の直前でだけ `:<名前> [依頼]` を試します（`invoke_skill_shortcut`）。スキルがコマンドを置き換えることはありません。`RESERVED_COLON_COMMANDS` には、`handle_command` が扱う組み込みをすべて載せました（`otel`、`credential(s)`、`session(s)`、`mem-restore` が抜けていました）。依頼の文は、有効化の後にユーザーメッセージとして追加します。
- 実行できる人の制御（Claude Code の frontmatter）: `agent_skills_shared` の `skill_model_invocable` / `skill_user_invocable`。`disable-model-invocation: true` のスキルはカタログに入れず（名前は確保したまま）、`skills_load` は `user_skill_invocation()` の中（`:skills` が設定するコンテキスト変数。ツール引数では名乗れません）以外では拒否します。そのため、ツールポリシーはフックの確認を求めません。`user-invocable: false` のスキルは `:skills` と近道に出しません。`skills_list` は両方を `model_invocable` / `user_invocable` として返します。
- `skills_load` は `resources` を返します。スキルに同梱されたファイルを、スキルのディレクトリからの相対パスで並べたもので、中身は読みません（最大200件。それより多いときは `resources_truncated` を付けます）。
- スキルは、正規化したディレクトリで区別します（`skill_history._skill_key`）。frontmatter の `name` が同じでも、探す場所が違うスキル（たとえば `~/.claude/skills/pdf` と `./skills/pdf`）は、pin・フック・記録を別々に持ちます。名前は表示用で、パスのない登録の鍵にだけ使います。`finish_skill` や `unpin_skill_tools` に渡すスキルの指定は、パスでも名前でもかまいません。ただし名前は、その名前の有効なスキルが1つだけのときに限って解決します。複数あるときは、`finish_skill` はパスの一覧を付けたエラーを返し、何も解除しません。`[SKILL]` メッセージと記録の両方にパスがあるときは、パスが一致するかどうかで判断します。フックエンジンでは、スキルのフックを `skill:<ディレクトリ>` という名前で扱います。
- `allowed-tools`（スキルが有効な間に pin して読み込むツール。uag ではツールの使用を制限するものではありません）は、カンマや空白で区切った文字列か、文字列のリストで書けます（`agent_skills_shared.parse_allowed_tools`）。Claude Code のツール名は uag のツールに対応させます（`Read`→`read_file`、`Write`→`create_file`、`Edit`/`MultiEdit`→`replace_in_file`、`Bash`→`bash_exec`、`Grep`→`file_grep`、`Glob`→`search_files`、`LS`→`list_dir`、`WebFetch`→`fetch_url`、`WebSearch`→`search_web`）。`Bash(git log:*)` のような引数の指定は外し、ツール全体を pin します。uag に相当するもののない Claude Code のツール（`Task`、`TodoWrite`、`NotebookEdit` など）は、検証で警告を出し、`skills_load` の `allowed_tools_ignored` に入れ、pin しません。リストは `[SKILL]` ヘッダに `, ` でつないで書きます（`format_allowed_tools`）。Python のリスト表記では書きません。オブジェクト型スキル（`agent_skills_object`）は、定義のダイジェストに関わるため、これまでの解釈のままです。
- `:skills status` で有効なスキルを確認でき、`:skills clear` で解除できます。
- スキル指示は base の `SYSTEM_PROMPT` とは分けて保持します。
- 有効なスキルは `tools/skill_history.py` が（所有者、frontmatter の `name`。なければディレクトリパス）の単位で管理します。各スキルが固定したツールを個別に記録するので、1つのスキルを終了しても他のスキルのメッセージと固定は残り、複数スキルで共有するツールは最後のスキルが終わるまで固定されたままになります。`finish_skill` は `skill` 引数なしでは現在の所有者の全スキル終了（従来どおり）、ありではそのスキルだけを終了します。
- スキルは SKILL.md frontmatter に Claude 形式の `hooks` を書けます。読み込み時にフックエンジンのメモリ上オーバーレイへ登録され（プラグインのレジストリファイルには書きません）、スキルが有効な間だけ全ての発火に混ざり、スキル終了や `:skills clear` で外れます。定義が不正な場合は警告だけ出して、フックなしでスキルを読み込みます。
- 実行できる種類（`command` / `http` / `mcp_tool`）のフックを含むスキルの読み込みにはホストの確認が要ります。`tool_policy.policy_for("skills_load", ...)` がその呼び出しを破壊的操作として分類し、共通ディスパッチャがフック有効化の前に確認します（対話式の `:skills` 経路はもともとスキル自体への確認をしています。その確認文には、スキルが登録するフックをすべて表示します。イベント、matcher、種類と、コマンド・HTTP の宛先・MCP ツールを出し、長い内容は `+N chars` の印を付けて切ります。何かを実行するフックがあるときは警告し、`skills_list` が見つけた検証のエラーと警告も表示します。確認時に表示したフックのダイジェストと、`skills_load` が登録したものを比べ、その間に SKILL.md が変わっていたら有効化を取り消してコマンドをキャンセルします）。`:skills apm use` の経路はディスパッチャを通らないので、実行できるフックを持つスキルを適用する前に `human_ask` で確認し、確認の返事でなければ適用を取りやめます。有効なスキルの状態には所有者キー（`hooks_engine.current_skill_owner`）が付きます。Web の部屋（コマンド処理の周りに Web ルートが束縛するセッション選択コンテキスト、Web ワーカーが実行中の部屋について束縛する Web ルームコンテキスト、または束縛済みターンコンテキストの `room_id` から解決し、どれも同じキーになります）、A2A のセッション、または CLI など所有者のない文脈の既定所有者です。Web ワーカーは、LLM ラウンド用のターン束縛より前に走る `UserPromptSubmit` の発火についても、その周りにターンコンテキストを束縛します。解除の経路（`_clear_session_skills` 経由の `:load` / `:sessions load`、`:skills clear`、全スキル終了）はすべて現在の所有者のスキルだけを外し、`load_hooks_registry()` が混ぜるのも現在の所有者のスキルフックだけなので、同じプロセスを共有する部屋同士で互いのスキル状態を外したり発火させたりすることはありません。同じ所有者の中では、`:load` / `:sessions load` の切り替え時に全スキルの固定とフックを外すので、前のセッションのフックが読み込んだセッションで発火することはありません。読み込んだセッションのスキルは登録し直しません（ツールの固定の従来の扱いと同じで、もう一度読み込めば有効になります）。スキルのディレクトリパスは登録時に正規化した絶対パスで保存するので、`:cd` のあとでもディレクトリ指定の `finish_skill` が解決できます。`:skills` の選択では、実行時の状態が消えた復元済み `[SKILL]` メッセージは「有効」とはみなさず、もう一度選ぶと確認と登録を通って有効化します（古いメッセージは置き換えます）。実行時の状態が残っているスキルは従来どおり「Already active」になります。Web のターンは、親プロセスでの有効化を見ていないワーカープロセスで動きます（登録はプロセス内だけのもので、部屋の状態には載りません）。そのためワーカーはターン開始時に、これから使う履歴からその部屋の有効なスキルを導出し直します（`tools/skill_history.reconcile_active_skills_from_messages`）。`[SKILL]` メッセージのあるスキルを、フックが発火する前に、現在の SKILL.md frontmatter からその部屋の所有者で登録し直し、ファイルを読めなくなったスキルは飛ばし、メッセージが履歴から消えた導出登録（親側で終了したスキルなど）は外します。ワーカープロセスの中で直接した登録（メッセージを入れないターン中の `skills_load`）はこの導出の対象外で従来どおり残ります。導出時に確認はしませんが、フックは有効化の時点の内容に結び付きます。各 `[SKILL]` メッセージには、有効化したフック定義の SHA-256 ダイジェスト（`hooks_sha256=`）が記録され、導出ではファイルの現在のフックがそのダイジェストと一致するときだけフックを登録します。有効化のあとで追加・変更されたフックと、ダイジェストを記録する前に書かれたメッセージ（ダイジェストを持ちません）は、確認を通る経路でもう一度有効化するまで、スキルと固定だけを導出し、フックは導出しません。導出登録には、もとになった有効化の情報（フックのダイジェストと、宣言された `allowed-tools`）を記録します。同じスキルの有効化メッセージが別の情報を持つようになった場合（スキルを解除してフックや `allowed-tools` を変えて有効化し直し、メッセージが書き換わった場合）は、古い登録をそのまま引き継がず、新しい有効化から登録を作り直すので、古いコマンドがワーカーで動き続けることはなく、新しく承認されたフックが効くようになり、固定も新しく宣言されたツールに置き換わります。APM の経路でスキルを適用し直した場合は、ローカルの `:skills` 適用経路と同じく、前の有効化メッセージを置き換えるので、履歴に残る有効化はスキルごとに1つだけです。それでも同じスキルの有効化メッセージが2つ履歴に残っている場合は、最後に承認された有効化である最新のものを導出に使います。
- 登録と履歴の有効化メッセージが食い違う場合にどちらを採るかは、有効化の順序で決めます。すべての有効化には、単調に増えるカウンタ（`tools/skill_history.next_skill_activation_seq`）から採った通し番号を付けます。有効化メッセージはヘッダーの最後の項目として `seq=` に記録し、直接登録はレコードに持ち、引き継ぎ用スナップショットは項目ごとに持ちます（復元した登録も順序の中の位置を保ちます）。Web の部屋では、カウンタの到達点も部屋に持たせ（`WebRoom.skill_activation_seq`。ワーカーへ送る部屋の状態に含め、戻ってくる状態でも受け取ります）、サーバーとワーカーが同じ部屋について同じ系譜から番号を採ります。CLI など1プロセスで完結する場合は、プロセス内のカウンタだけで足ります。導出では、有効化の情報が食い違うときに通し番号を比べ、大きい方を採ります。履歴の有効化より新しい直接登録は、編集したスキルをターン中に承認して読み直したもの（メッセージは入れません）なので、登録した内容のまま残します。逆に古い直接登録は、新しい有効化メッセージから作り直します。導出登録についても、レコードより古いメッセージでは置き換えません。通し番号が同じで情報も同じなら引き継ぎ（何もしません）。通し番号が同じで情報が違う場合は、履歴から作り直す従来の扱いに戻します。通し番号を記録する前に書かれたメッセージは番号を持たず、0 として読みます（どの番号付き有効化よりも古い扱いです）。そのため、番号付きの直接登録は番号なしの古い履歴に勝ち、番号なしの履歴だけでも従来どおり導出と作り直しができます。スキルのリセット（`skill_reset_generation`）は番号に関係なく全登録を外し、カウンタは巻き戻らないので、リセット後の有効化は必ずリセット前より大きい番号になります。

______________________________________________________________________

## 4. 起動時挙動（workdir / banner / 長期記憶）

### 4.1 workdir の決定ルール

workdir は次の優先順位で決定されます。

1. CLI引数: `--workdir` / `-C`
1. 環境変数: `UAGENT_WORKDIR`
1. 自動: カレントディレクトリ

### 4.2 起動バナー

起動時INFO（workdir/provider/base_url/api_version/Responses等）は以下で生成されます。

- `runtime.runtime_init.build_startup_banner()`（`src/uagent/runtime/runtime_banner.py` が実装）

LLM API mode の表示は、Gemini Developer API / Vertex AI では選択中モデルと設定に応じて `Interactions API` または `GenerateContent API`、Claude では `Anthropic Messages API` を示します。Bedrock では経路に応じて `Bedrock Converse` または `Bedrock Messages API (InvokeModel)` を示します（gateway 経路は従来どおりの表示です）。OpenAI互換プロバイダーの `Responses` / `ChatCompletions` 表示も従来どおりです。

クラウドプロバイダーでは、設定された認証方式も `auth = ...` として表示します（方式のみで、キー自体は出しません）。Bedrock は経路ごとに判定し、Converse と Messages は API キーが設定されていれば（Messages では SDK が自分で読む `AWS_BEARER_TOKEN_BEDROCK` も含みます）`API key (Bearer)`、なければ `AWS credential chain (SigV4)`、gateway はキーが設定されているときだけ `API key (Bearer)` を示します。Vertex AI は `API key`、`credentials file`、または ADC、Azure は API キーが設定されていれば `API key` を示します。

### 4.3 長期記憶/共有メモ

長期記憶（個人）と共有メモ（共有長期記憶）は、可能な場合 system message として履歴に挿入されます。

______________________________________________________________________

## 5. MCP server ツール補足

MCP 関連ツールには次があります。

- `mcp_servers_tool.py`
- `mcp_tools_list_tool.py`
- `handle_mcp_v2_tool.py`
- `mcp_servers_shared.py`

最近の smoke test では、template 作成と add/list/validate/set_default/remove の基本フローをカバーしています。

`mcp_servers_validate_tool.py` は、callback ベースの truncate が使えない場合でも、そのまま結果文字列を返せるよう安全化されています。

______________________________________________________________________

## 6. ソースコードナビゲーションツール（idx ファミリー）

`*2idx` ツールは、ソースファイルを全体読み込みせずに、番号付きインデックスまたは特定の定義セクションを取得するためのツールです。全ツール共通のインターフェースを持ちます。

```
<tool>(path="...", mode="index")     → 番号付き目次
<tool>(path="...", mode="section", section=N) → N 番目の定義のソースコード
```

すべての idx ツールは、生のテキストではなく標準の結果エンベロープ（`DEVELOP_TOOL.md` §4.0 参照）を返します。成功時のエンベロープは `{"ok": true, "msg": "<テキストの先頭行>", "d": {"text": "..."}}` で、インデックスやセクションのテキスト自体は `d.text` のペイロードに入ります。呼び出し側はソーステキストをそこから読みます。失敗時のエンベロープは `{"ok": false, "st": <結果コード>, "msg": "<失敗の内容>"}` で、`d` ペイロードはありません（`st` は通常の失敗では `err` で、`path` が無いなど呼び出し自体が実行されなかった場合は `args` になります）。

| ツール | 対象ファイル | パーサー | 検出対象 |
|--------|-------------|----------|---------|
| `md2idx` | .md | 見出しパーサー | ATX/setext 見出し |
| `py2idx` | .py | `ast` | class, def, method, decorator |
| `ts2idx` | .ts/.js | 正規表現 | class, interface, type, enum, function, arrow, method, namespace |
| `jv2idx` | .java | 正規表現 | package, class, interface, enum, record, field, constructor, method, throws |
| `cs2idx` | .cs | 正規表現 | namespace, class, struct, record, interface, enum, property, constructor, method, delegate, event, operator |
| `dart2idx` | .dart | 正規表現 | library, mixin, extension on, typedef, class, factory, getter/setter, トップレベル関数 |
| `cpp2idx` | .c/.cpp/.h/.hpp | 正規表現 | namespace, class, struct, union, enum, template, function, constructor, destructor, method, field, typedef, using |
| `cobol2idx` | .cbl/.cob/.cpy | 正規表現 | division, section, paragraph, data（01-66, 77, 78）, program-id, fd, select, copy, declaratives |
| `cl2idx` | .cl/.clp/.clle | 正規表現 | pgm, endpgm, dcl, dclf, label, call, callprc, 制御コマンド, monmsg, include |
| `dds2idx` | .pf/.lf/.dspf/.prtf/.dds | 正規表現（固定列意識） | record, field, key, select/omit, join, file keywords, REF/REFFLD 追従, DSPF indicator/attr/const |
| `rpg2idx` | .rpg/.rpgle/.sqlrpgle | 正規表現（固定/free） | ctl-opt, dcl-f/s/c/ds/pi/pr/proc, begsr, /copy, F/D/P/C-spec, EXEC SQL, /IF |
| `rs2idx` | .rs | 正規表現 | mod, struct, enum, trait, impl, fn, const, type alias, macro_rules! |
| `go2idx` | .go | 正規表現 | package, type struct/interface, func（レシーバ付き含む）, const, var |
| `php2idx` | .php | 正規表現 | namespace, class, interface, trait, enum, function, method, const, property, define |
| `swift2idx` | .swift | 正規表現 | class, struct, enum, protocol, extension, func, init/deinit/subscript, var/let, case |
| `kt2idx` | .kt | 正規表現 | class, interface, object, enum class, data class, fun, val/var, init, companion, extension function |
| `ppt2idx` | .pptx | `python-pptx` | スライドタイトル、テキスト本文、スピーカーノート |
| `excel2idx` | .xlsx/.xlsm | `openpyxl` | シート名、行列数、ヘッダー、シート別セルデータ |
| `pdf2idx` | .pdf | `pdfplumber` | ページ一覧、先頭行・プレビュー、ページ別本文 |
| `json2idx` | .json | `json` | キーパス（JSONPath相当）、要素数、構造概要 |
| `csv2idx` | .csv/.tsv | `csv` | ヘッダープレビュー、行ブロック範囲 |
| `docx2idx` | .docx | `python-docx` | 見出し階層（目次）、段落セクション |
| `html2idx` | .html/.xml | `beautifulsoup4` | 見出し（h1-h6）、セクション構造、本文 |
| `sql2idx` | .sql | 正規表現 | CREATE TABLE/VIEW/PROCEDURE, DDL/DMLブロック |
| `log2idx` | .log/.txt | 正規表現 | タイムスタンプブロック、エラー・警告イベント |

全 idx ツールは外部依存ゼロ（Python 標準ライブラリのみ）。

#### IBM i \*2idx 残件（スコープ外 — 実装オープン作業なし）

`cl2idx` / `dds2idx` / `rpg2idx` の実装トラックは **完了**。以下は意図的な非目標（詳細は `SPEC_CL2IDX_DDS2IDX.md` §5.9 / §10）:

| 領域 | 残件 | 備考 |
|------|------|------|
| 共通 | EBCDIC ソース | `read_index_source` 対応: utf-8-sig / utf-8 / cp932 / shift_jis / euc_jp のみ |
| 共通 | `ibmi2idx` 自動ディスパッチャ | **作らない**（拡張子→ツールは LLM + description） |
| `dds2idx` | マルチライブラリ / 完全オブジェクト解決 | 同一 workdir の REF 追従・深さ 1 のみ |
| `dds2idx` | DSPATR 全ビット組合せの意味論 | 索引ラベルは引数文字列を保持 |
| `dds2idx` | PRTF 座標レンダリング | 索引のみ（印刷レイアウトエンジンは持たない） |
| `dds2idx` | ICF / 特殊デバイス / バイナリソース | 対象外 |
| `rpg2idx` | 固定桁の全方言バリアント | 主要 F/D/P/C/H/I/O パスのみ |
| `rpg2idx` | 埋め込み SQL の詳細意味解析 | `EXEC SQL` の索引化まで |
| `rpg2idx` | `/IF` 式の評価実行 | 条件コンパイル行の検出・索引まで |

回帰: `tests/test_cl2idx_tool.py`, `tests/test_dds2idx_tool.py`, `tests/test_rpg2idx_tool.py`。

## コードオントロジーとプロジェクト構造

`code_map`で生成した、現在のプロジェクト全体のコードオントロジーです。

- [repository-ontology.jsonld](../../../docs/repository-ontology.jsonld)（JSON-LD形式、`project_only=true`）

生成コマンド:

```text
code_map(path=".", format="ontology", project_only=true, include_symbols=true, include_relations=true)
```

Mermaid形式のプロジェクト構造図:

- [code_map_20260920_105019_150369.mmd](../../../docs/code_map_20260920_105019_150369.mmd)

## リアルタイム音声アーキテクチャ

- OpenAI Realtime、xAI Grok Voice API、および Google Gemini Multimodal Live API (`gemini-3.1-flash-live-preview`) をサポート。
- テキストCLI側の実行フローに影響を与えないよう、`src/uagent/realtime.py` 内に完全に分離して実装。

## 保守メモ（util_tools 分割・テスト）

- `util_tools.py` は facade とコマンドディスパッチを担当し、機能別実装は `util_common.py`、`util_image.py`、`util_mode.py`、`util_help.py`、`util_message.py`、`util_model.py`、`util_cmd_files.py`、`util_cmd_auto.py`、`util_cmd_session.py` に分割されています。
- Claude 4.6+ は Anthropic API仕様に従い `thinking.type=adaptive` と `output_config.effort` を使用します。effort 対応モデルの判定は可能な限り `llmcapa` の能力情報を利用します。
- テストは英語・日本語の両方で実行します。
  - `UAGENT_LANG=en python -m pytest -q`
  - `UAGENT_LANG=ja python -m pytest -q`
- Matter テストを含め、テスト収集のため `tests/__init__.py` を配置しています。

## 追加整理（英語版との内容同期）

英語版に追加されている運用情報を、日本語版にも反映する。

### 3.6.1 ツール無効化モード（`UAGENT_USE_TOOL` / `:tools on/off`）

- `UAGENT_USE_TOOL=0`（`false` / `no` / `off`）でLLMへのツール送信を無効化できる。
- CLI引数 `--use-tool` / `--no-use-tool` は環境変数より優先される。
- CLIでは `:tools on` / `:tools off` で次のLLMラウンドから切り替えられる。
- Webでは `/api/tools-enabled` のGET/POSTで状態を確認・変更できる。実行中の変更は拒否される。
- 実行時フラグは `core.tools_enabled` で、各ラウンドの `run_llm_rounds()` が参照する。
- **Web設定カタログ**: `GET /api/settings/catalog` は `{"ok": true, "settings": [...]}` を返し、既知の `UAGENT_*` 設定を1件ずつ並べます（認証済みの利用者なら取得できます）。各項目には `name`、種類 `kind`（`bool` / `number` / `enum` / `secret` / `string`）、`group`、`default`、`is_set`、`restart_required` が入り、秘密でない項目には現在の `value` も入ります。`UAGENT_PROVIDER` には選択肢 `choices`（`ALL_PROVIDERS`）も付きます。
- `POST /api/settings/catalog` は `{"name": ..., "value": ...}` を受け付けます（管理者のみ。`value` が `null` のときは設定を消します）。カタログで検証し（不明な名前、数値の形式、選択肢への一致。不正な場合はHTTP 400）、`os.environ` を更新して、CLIの `:env set` / `:env save` と同じ `save_uagent_envsec()` で保存します。戻り値は `{"ok": true, "setting": ...}` です。保存に失敗したときは `os.environ` の前の値に戻すので、拒否された編集が保存されていない実行時変更として残ることはありません。
- カタログは保存された登録情報ではなく、実行時に作ります。`web_impl/settings_catalog.py` が `get_known_uagent_env_keys()`（`:env` の元になるソース走査）とプロセス環境にあるキーを合わせ、種類と既定値は呼び出し側のリテラル既定値と `_env_bool` / `_env_int` / `_env_float` から取るので、コードとずれることはありません。数値の項目には、利用側が `int(...)` で読む場合に `integer: true` も付きます（呼び出し側の `int()` / `float()` 変換と int / float ヘルパー呼び出しから判定）。整数の設定は整数として検証するので、`int()` で読めない `1.5` や `1e3` のような書き方は拒否します。数値リテラルの既定値は全体を読み、桁区切りの `_` を取り除いて報告します（`100_000` は `100000` になります）。
- 秘密の項目と実行時専用キー: `SECRET_RE`（`API_KEY|AUTH_KEY|ACCESS_KEY|ACCESS_TOKEN|_TOKEN$|TOKEN_IDENTITIES|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL`。uag-settings のパターンに `AUTH_KEY` / `ACCESS_KEY` を足して、`UAGENT_DEEPL_AUTH_KEY` のような認証情報も対象にし、`TOKEN_IDENTITIES` を足して `UAGENT_TOKEN_IDENTITIES` も対象にします）に合うキーは `secret` 種類で、値は絶対に返しません（`is_set` だけ）。書き込みは書き込み専用です。`_RUNTIME_ONLY_UAGENT_KEYS` のキーは読み取り専用（`runtime_only: true`）で書き込みを拒否します。`save_uagent_envsec()` が保存済みファイルの値をそのまま残すため、編集しても保存に残らず、黙って効かなくなるからです。
- 再起動の扱い: 環境変数の設定は起動時に読まれるため、全項目が `restart_required: true` で、保存した変更は次回起動時に効きます。設定タブにもその旨を表示します。`/api/tools-enabled` と違い、実行中の書き込みでもターンを邪魔しないため、実行中チェックはありません（`:env set` と同じ）。

### 3.8 Batch state

`batch_state_tool.py` は複数ファイル作業の状態と経過をSQLite（`~/.uag/batches/task_history.sqlite3`）に保存する。`UAGENT_BATCHES_DIR` で保存先を変更できる。`conversation_id` と `instructions` も保存され、`init`、`load`、`status`、`current`、`complete_file`、`skip_file`、`error_file`、`reset`、`finalize`、`list` を提供する。WALとトランザクションを使用し、`task_events` に更新履歴を記録する。JSON状態ファイルは使用しない。

### 3.9 OSスケジューラ付きタイマー

`set_timer` に `os_persist=true` を指定すると、uagが停止中でもOSスケジューラから起動できる。Windowsは`schtasks`、Linuxは`systemd-run`（フォールバック`at`）、macOSは`at`を使用する。満了時は `python -m uagent --inject-message ... --workdir ...` で非対話処理を起動する。`list` は全バックエンドで `create` が返したジョブ名を返し、`delete` はその名前で受け付ける。`at` はデーモン（macOSの`atrun`、Linuxの`atd`）が止まっていても登録だけは成功してしまうため、`at` 経路では作成前にデーモンが実際にジョブを実行できる状態かを確認し、できなければ理由を付けて失敗として返す。

### 3.10 APMスキル連携

Microsoft APMが `apm_modules/` 以下に配置したパッケージ（依存の種類により `<alias>/`、git依存は `<owner>/<repo>/`、Azure DevOpsは `<org>/<project>/<repo>/`、ローカル依存は `_local/` 以下）の `.apm/skills/*/SKILL.md` を `:skills apm list/use/dir/help` から検出・有効化できる。APMのインストール自体はユーザーが行い、uagは生成済みファイルを読み込むだけである。

### ローカルメッセージング

`runtime/local_messaging.py` は、同じOSユーザー・同じマシンで動くUAGプロセス同士の共有SQLiteメールボックスと、プロセス内のpollerを提供する。対話CLI/GUIは `UAGENT_LOCAL_MESSAGING=off` でない限り自動で参加し、認証済みWeb private roomにもroom/principal/projectで範囲を絞ったendpointができる。A2Aの参加には追加で `UAGENT_LOCAL_MESSAGING_A2A=on` が要り、A2Aタスクは明示的にstatus返信を取得する。メッセージの種類は `status_request`、`request`、`status`（返信）。`local_messaging` Toolの `send` には `mode` があり、`status`（既定）は `status_request` を送って受信側が公開済みstatusで自動返信し、`request` は本物の作業依頼を送る。公開statusは、明示されたpurposeがあればそれが優先され、無ければホストのstatus providerがheartbeatごとに短い自動statusを出す（CLI/GUIはcoreの状態で、ユーザーの入力待ち・実行中ツールなどの現在のラベル付き処理中・待機中。Webはroomの処理中/待機中）。

CLI/GUIホストはrequest配送を受け付ける。ランタイムは `request` を受理済みにし、`local_request_received` イベントを出し、ホストは `[LOCAL]` 行を表示して、依頼文を `external_message_text` で未信頼データとして囲んだうえで次のturnの入力として実行する。配送文面には囲みの外側に返信方法の案内も付き、返信は送信元endpointへ mode='request' で送ること、mode='status' では公開statusの自動返信だけで本文は届かないことが示される。イベントループは直列なので、実行中のturnがあれば後ろに並び、割り込まない。Web private roomのendpointも配送を受け付ける。roomアダプタは、囲んだ依頼文をWebワーカー経由で本物の新しいturnとして実行する。turnの文脈は配送時点でroomに束縛されたconnectionから作り直し（`make_turn` がOIDCセッションとroom権限を再検証し、無効ならfail-closedで実行しない）。roomが処理中なら拒否せず空きを待ち、ワーカーの競合で落ちたturnは回数を区切って再試行し、それでも始められない場合はroomへ `[LOCAL]` の失敗通知を表示する。配送できないランタイム（イベントキューが無い、ホストが受け付けていない）では、`request` はstatus自動返信に落として黙って捨てない。A2Aの `inbox` は `status` 返信を集め、`status_request` には自動返信し、`request` は飲み込まずにメールボックスへ未決定のまま残す。endpoint は作業依頼を受け付けるかどうかを公開する。inbox をポーリングしない endpoint（A2A endpoint）は受け付けないと公開し、そういう endpoint 宛の `request` は、pending のまま失効させるのではなく、`send_message` が送信時に理由付きのエラーで返す（A2A 宛は `a2a_send` ツールへ案内する）。この公開が始まる前に書かれた endpoint レコードには値が無く、受け付けるものとして扱う。受信したstatus返信はUIだけの通知として表示する。peer一覧・status照会・作業依頼の送信は自然文で依頼し、メッセージング用のコロンコマンドは無い。この経路を変えるときは `tests/test_local_messaging.py`、`tests/test_local_messaging_tool.py`、`tests/test_web_local_messaging.py`、`tests/test_local_peer_i18n.py` を実行する。設計は `docs/design/LOCAL_UAG_MESSAGING_DESIGN.ja.md`。

### 6.1 実行時のプロセス終了方針

復旧可能な実行時エラーでプロセス全体を終了させない。ランタイムヘルパは例外を送出し、CLI/GUI/Web/A2Aがエラーとして処理する。起動時の明示的なfail-fastを除き、裸の`sys.exit`を追加しない。ツールホストはツール内の`Exception`と`SystemExit`をエラー文字列へ変換するが、`KeyboardInterrupt`は握りつぶさない。

### A2Aのタスクストア

A2Aサーバーはタスク（各ターンの入力メッセージと返答、状態、チェックポイント）を既定でSQLiteに保存する。会話の継続、タスクAPI、再起動後の復旧が再起動をまたいで働く。`UAGENT_TASK_STORE=memory` にするとプロセスのメモリだけに置く（ディスクには書かず、停止で全部消える）。既定のファイルは待ち受け先（アドレスとポート）ごとに `<状態ディレクトリ>/a2a/` の下に分かれる。既定のアドレス `0.0.0.0` では、ポート8765（またはポートが分からないとき）は `tasks.sqlite3`、それ以外のポートは `tasks-<ポート>.sqlite3`。それ以外のアドレスでは `tasks-<アドレス>-<ポート>.sqlite3`（アドレスは小文字にし、IPv6の角括弧を外し、`:` のようにファイル名に使えない文字は置き換えてアドレスの短いハッシュを付ける）。OSに任せたポート（`--port 0`）はファイルを持たずメモリに置く。アドレスとポートは実際に待ち受ける値で、使用中のときに次の空きポートへ移った後の値を `main()` が `UAGENT_A2A_HOST`／`UAGENT_A2A_PORT` に書き戻したものを読む。アドレスも含めるのは、アドレスが違えば同じポートで複数のサーバーが動けるため（例：`127.0.0.1` と `127.0.0.2`）。待ち受け先ごとに分けるのは、起動するサーバー（`recover_tasks=True`）が自分のファイル内の未完了タスクをすべて `FAILED`（`TASK_INTERRUPTED_BY_RESTART`）にするためで、ファイルを共有すると互いの実行中タスクを落としてしまう。`UAGENT_TASK_STORE_PATH` を指定するとそのファイルを使い、待ち受け先ごとの分割は効かなくなるので、同時に動かすサーバーには別々のパスを与える。親ディレクトリは `SQLiteTaskStore` が作る。保存期間：最後の動きが `UAGENT_TASK_STORE_RETENTION_DAYS`（既定30。0で無効。不正な値は30として扱う）より古く、IN_PROGRESS／CANCEL_REQUESTED のタスクを持たないコンテキストを丸ごと消す。コンテキストの無いタスクは1件ずつ判断する。サーバーとして動くプロセスは、起動時（`recover_incomplete` の直後）と、lifespan のタスクから `_TASK_STORE_SWEEP_INTERVAL_SEC`（6時間）ごとに掃除する。どちらも `recover_tasks=True` で作ったアプリ（つまり `main()`）だけで、テストや組み込み先では動かない。掃除が失敗してもログ（`task_store.prune_failed`）を残すだけでサーバーは止めず、毎回 `task_store.pruned` を件数だけで記録する。`prune_contexts` は確認と削除を1つの `BEGIN IMMEDIATE` トランザクション（メモリは1回のロック）で行うので、掃除の間にコンテキストへ書かれたターンがあればそのコンテキストは残る（ファイルを共有する別プロセスでも同じ）。`uaga --prune-tasks [--older-than-days N] [--dry-run] [--vacuum]` は、その待ち受け先のストアを1回掃除して終わる。プロバイダ設定の確認より前に動き、`--host`／`--port` を使用中ポートの退避なしにそのまま使うので、動いている別の待ち受け先のファイルを指すことはない。`--vacuum` は `SQLiteTaskStore.vacuum()` を呼ぶ。設計は `docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`。詳しくは `docs/RESTART_RECOVERY.md`。実装は `a2a/server.py`（`_build_task_store`、`_default_task_store_path`、`_task_store_host`）と `a2a/task_store.py`。

### A2A 1.0 への準拠（版・エラー・能力）

A2A の操作（`/message:send`、`/message:stream`、`/tasks`、`/tasks/{id}`、`/tasks/{id}:cancel`、`/tasks/{id}:subscribe`、`/extendedAgentCard`、プッシュ通知設定のルート）には `A2A-Version` が要る（ヘッダー。ヘッダーが無ければ同名のリクエストパラメータ）。無いか空なら `0.3` とみなし、パッチ版は無視し（`1.0.1` は `1.0`）、`1.0` 以外は VersionNotSupportedError で断る。Agent Card と、AG-UI および uag 独自のルートは版の交渉をしない。エラーの本文はすべて AIP-193 の形 `{"error": {"code": <HTTPステータス>, "status": <google.rpc.Code名>, "message", "details": [google.rpc.ErrorInfo]}}`。A2A が定めるエラーはドメイン `a2a-protocol.org` と仕様の理由を持ち、HTTP ステータスと status は仕様 §5.4 の対応に従う（`TASK_NOT_FOUND` は404。終了済みタスクの取消の `TASK_NOT_CANCELABLE`、終了済みまたは処理中のタスクへのメッセージと終了済みタスクの購読の `UNSUPPORTED_OPERATION`、`PUSH_NOTIFICATION_NOT_SUPPORTED`、`VERSION_NOT_SUPPORTED` はどれも400の `FAILED_PRECONDITION`）。`A2AClient.subscribe_task` は終了済みタスクのエラーを最後の `task` イベント1件に置き換える。サーバー独自のエラーはドメイン `uagent` で自分のコードを理由にする（例 `CONFLICT`、`SESSION_STORE_DISABLED`）。カードは `capabilities.extendedAgentCard: true` と `capabilities.pushNotifications: false` を宣言し、`Cache-Control: public, max-age=300` と `ETag` を付けて返す（`If-None-Match` が合えば304）。`defaultInputModes` は `text/plain` と `application/json` で、それ以外のメディア型（`text/*`、`application/json`、`application/*+json` 以外）の part は ContentTypeNotSupportedError で断る。A2A の応答と A2A のルートのエラーは `application/a2a+json` で返し、未設定の項目は `null` で出さずに省く（明示した `data: null` の part は null のまま）。`uaga --tck-scenarios`（試験専用。既定はオフで、オンにすると起動時に警告を出す）は、A2A TCK の台本のメッセージ（`tck-artifact-data`、`tck-message-response`、`tck-input-required` などの `messageId` の接頭辞）に、モデルではなく台本どおりに答える。手順は `docs/A2A_TCK.md`。実装は `a2a/versioning.py`、`a2a/errors.py`、`a2a/server.py`、`a2a/tck_scenarios.py`。

### 入力待ち（A2A での human_ask）

`/message:send` や `/message:stream` で始まったタスクのターンでモデルが `human_ask` を呼ぶと、ローカルの利用者ではなく A2A の依頼元に尋ねる。仕組みは次のとおり。

- ターンは `InputRequestSlot`（`runtime/input_request.py`）を束ねる。コンテキスト変数なのでツールのスレッドにも届き、`input_requests` を渡さない AG-UI の実行は従来どおり止めて待つ。
- `human_ask` は最初の質問をそこに記録してすぐ戻り、`run_llm_rounds` はそのラウンドでターンを終える（`_last_round_reason = "input_required"`。構造化出力の修正と Stop の継続は行わない）。ツールの確認は従来の経路（A2A では即拒否）のまま。`is_password` の質問は断る（答えが普通のメッセージとして保存されるため）。
- エンジンは質問と、そのターンの作業の要約（発言、呼んだツールと引数の抜粋、結果の抜粋。1件1500字、合計8000字まで）を返す。タスクは `INPUT_REQUIRED`（`TASK_STATE_INPUT_REQUIRED`）になり、質問が `status.message` に入る。ブロッキングの送信とストリームはここで返る（A2A §3.2.2）。そのタスクを追っていた `:subscribe` のストリームもここで閉じる（最初から入力待ちのタスクに開いた購読は、状態が変わるまで開いたまま）。
- ターンはサンドボックスの作業領域を消さずに保留する（`MxcSessionManager.park_scope`）。再開したターンはそのファイルを引き継ぎ、タスクを終えるターンか、入力待ちのタスクの取消で消す。保持期間の掃除やセッションの削除でタスクが消えたものも消す（`_sweep_parked_workspaces`）。保留した作業領域は再起動をまたがない。
- ターンは開いたままにしないので、待っているタスクは同時実行の枠もセッションのロックも使わない。再起動しても入力待ちのまま残り、放置されたものは保持期間の掃除でだけ消える。
- そのタスクを `taskId` で名指すメッセージが答えになる。`contextId` が無ければタスクのものを補い、違えば 400 `INVALID_ARGUMENT`。タスクは `IN_PROGRESS` に戻り、最初の入力と作業の要約を履歴に、答えをユーザーのメッセージにして新しいターンを動かす。終了済みや処理中のタスクへのメッセージは `UNSUPPORTED_OPERATION`。入力待ちのタスクの取消は、そのまま取消済みにする。
- やり取りはタスクの `history`（起動時に SQLite に列を足す。要約はサーバー専用のキー `uagReplay` に入れる）に保存し、タスクの `history` に出る。同じコンテキストの後のタスクには、会話の継続がこれも含めて渡す。
- クライアント側: `A2AClient.poll_task` と `RemoteAgentRuntime.wait` は入力待ちと認証待ちで止まる。`send_message(task_id=...)` で答える。`a2a_send` と `a2a_poll` は `input_required: {task_id, question}` を返し、`a2a_send(task_id=..., message=...)` で答えるよう（自分で答えられなければ先に `human_ask` で利用者に尋ねるよう）モデルに伝える。

### AG-UIエンドポイント（試作）

A2AサーバーにAG-UI 1.0のイベント面を足す試作。`UAGENT_A2A_AGUI_ENABLED` を有効にした場合だけルートが現れる（無効時は404）。`POST /agui/run` が1実行=1タスクで開始し（`threadId` はA2Aの `contextId` と同じで会話の継続が効く）、実行・文章・推論・ツールのイベントをSSEで流す。イベントの形はAG-UI 1.0の閉じたスキーマに従い、`threadId`／`runId` はそれを定義する実行イベントにだけ付け、再生用の連番は各イベントの `metadata.seq` とSSEの `id:` 行に載せる。ツール引数はイベント化の前に秘密をマスクし、大きさも丸める。ツールの結果に添付（生成画像など）があれば、TOOL_CALL_RESULT に `attachments` としてバイト列そのもの（base64、`{name, mediaType, data}` の形で、実行の添付と同じ形）を載せる。サーバー側のパスは載せないので、どのクライアントでも使える。バイト列を用意できない項目と、実行の添付の既定の上限（件数・合計サイズ）を超える分は落とす。クライアント宣言ツールの結果はクライアントが支配するデータなので、出自が分かる `_execute_tool_calls` の時点で添付項目のパス系キーを落とし、保存ファイル系の項目も取り込まない。その結果が運べるのはインラインのバイト列だけで、クライアントが名指したパスをサーバーのファイルシステムで解決することはない。割り込み（human_ask）は待つ形のままで、質問はCUSTOMイベントで出し、答えは `POST /agui/runs/{runId}/answer` で返す。ツールの承認確認も同じCUSTOMイベントで流れ、AG-UIの実行中はA2Aの即時拒否ではなく human_ask 経由でクライアントに聞く（無回答なら時間切れで拒否のまま）。承認のイベントには `kind: "approval"` とツール名・隠した引数が付き、通常の質問には `kind: "question"` が付く。再接続は `GET /agui/runs/{runId}/events?seq=` の再生＋追随、キャンセルは `POST /agui/runs/{runId}/cancel`。変換層は `a2a/agui.py`、録画フィクスチャは `tests/fixtures/agui/run-events.jsonl`。イベントスキーマの正本は `a2a/agui-events.schema.json`（uag-sdk 側は控えをピン留めして型生成に使う）。`tests/test_a2a_agui_schema.py` が記録と実際の出力の両方をスキーマと照合するので、形が変わったらまずそこで落ちる。実行開始時に PreToolUse フックも宣言できる（`hooks`、対象はツール名への正規表現、省略時は全ツール）。合うツール呼び出しの直前に `hook` のCUSTOMイベント（これもスキーマに収録）を出して実行を止め、同じ答え受け口で `{hookId, decision}` の形で許可／理由付き拒否／引数の差し替えを受ける。差し替えた引数は通常のポリシー確認をすべて通る。拒否はその呼び出しだけを失敗にして実行は続き、無回答は時間切れで拒否になる。実行をキャンセルすると待ち中のフックはその場で拒否で起こされ、時間切れまで止まらずに実行がほどける。同じ `hooks` に、文脈の点 `SessionStart` と `UserPromptSubmit` も宣言できる（マッチャーなし）。スレッドの最初のターン（SessionStart）と送信のたび（UserPromptSubmit。イベントにはプロンプトの抜粋が付く）に同じ `hook` イベントを出し、クライアントは `{hookId, additionalContext}` で答える。返ってきた文脈はシステム文として差し込まれ、SessionStart は最初のブロックへ、UserPromptSubmit はユーザーの文の直前に入る。この2つは PreToolUse の門とは逆で助言の立場にあり、無回答・キャンセル・形の崩れた答えのときは、何も差し込まずに実行が進む。同じ `hooks` に、点 `Stop` も宣言できる（マッチャーなし）。ターンが自然に終わったときだけ（ツール往復の上限を使い切ったとき、エラー、キャンセルのときは聞かない）、最終回答の抜粋を付けた同じ `hook` イベントを出し、クライアントは `{hookId, decision: "continue", reason}` で答えると、理由をユーザーの文として足してもう1ターン回せる（実行ごとに3回まで）。`{hookId, decision: "stop"}` か無回答なら、実行は普通に終わる（文脈の点と同じく助言の立場で、答えが無くても詰まらない）。この Stop は AG-UI のターン終わりの相談で、フックエンジン本来のセッション終了の Stop イベントとは別物。実行中にフックエンジンが発火したイベントは `hook_event` のCUSTOMイベント（これもスキーマに収録）として写す。実行がエンジンのイベント観測者になる形で、SubagentStart／SubagentStop、ツールのイベント、PreCompact、Notification が観測として届く。エンジンに無かった2つは新設した。PreCompact は圧縮が走る直前（構造化圧縮と Responses のサーバー側圧縮の両方）、Notification は human_ask が質問やツールの承認確認を出して待ちに入る時点で発火する。実行開始時に、実行ごとの指定も渡せる。`model`（その実行だけのモデル名の上書き。プロバイダはサーバーの設定のまま）、`systemPromptAppend`（実行の最初のプロンプトに足すシステム文。最大16384文字）、`maxTurns`（そのターンのツール往復の上限。`UAGENT_MAX_TOOL_ROUNDS` と同じ解決を通る）、`outputFormat`（最終回答が沿うべき JSON スキーマ。`{"type": "json_schema", "schema": {...}}` の形で、スキーマ自体も開始時に確かめ、大きさは16384文字まで）、`permissionMode`（実行の権限の姿勢。`"default"` はサーバーの設定どおり、`"plan"` は既存の権限の段階を使ってその実行のツール呼び出しを読み取り専用に絞り、最初のプロンプトに計画モードの注記も足す。絞る方向にしか効かず、環境の設定より緩めることはない。`acceptEdits` や `bypassPermissions` のような、名前の約束と動きがずれる名前は受け付けない）。形がおかしい値はフック宣言と同じく400で弾く。指定はターンの間だけ bind される run scope（`runtime/identity_context.py`）に乗り、同じ場所にターンのトークン使用量と停止理由がたまる。RUN_FINISHED には、プロバイダが報告した分の使用量が `usage` として付き、上限で止まったターンは outcome の種別が `success` ではなく `max_tool_rounds` になる。`outputFormat` の場合、スキーマはプロバイダの受け口が既に読むマーカーの形（`response_mode: json` ＋ `response_schema:`）で最初のプロンプトに足され、ターン終了後に最終回答を照合する。外れたら検証エラーを添えて同じタスクの中で1回だけ直させ、合えば RUN_FINISHED に `structuredOutput` が付き、最後まで合わなければ outcome の種別が `structured_output_invalid` になる（テキストの回答は届く）。守りが2つある。スキーマに書ける参照は文書の中の断片（`#…`）だけで、外への `$ref` は開始時に400で弾き、照合も取得を一切しない形で回す（クライアントのスキーマでサーバーが URL を取りに行くことはない）。ツール往復の上限で止まったターンには直しを入れず（使い切った上限を回し直さない）、その場合は outcome は `max_tool_rounds` が優先する。直しのターンは、流れていたメッセージを先に閉じてから始めるので、直した回答は失敗した回答にくっつかず新しいメッセージとして流れる。`NaN` や `Infinity`、`1e400` のような桁あふれの数も「合わない」扱いにする（厳密な JSON として書き戻せないため）。実行開始時に、サブエージェントの定義も宣言できる（`agents: [{name, description, prompt, tools?, model?}]`、最大16件。形がおかしければフック宣言と同じく400）。名前は、組み込みとファイルから読むロールのどちらともぶつかってはいけない。定義は run scope に乗り、エンジンが最初のプロンプトに一覧を出し、既存の `run_sub_agent` ツールが、組み込みとファイルのロールの次に宣言された名前を解決する。定義の `tools` はロールの許可リストになり、サブエージェントの安全な読み取り専用の土台を狭めるだけで、広げることはない。定義の `model` はそのエージェントの呼び出しの既定になり、呼び出し側で `model` を指定したらそちらが優先する。答えはサブエージェントの最後のメッセージがそのまま文章で戻る。呼び出しで `permission_level` の指定が無ければ、宣言されたエージェントは `read_only` で動き、ツールの一覧が効くようになる。SubagentStart／SubagentStop は既に `hook_event` の観測として届いていて、サブエージェント内部のツール呼び出しはそちらの実行路の中だけにあり、親の流れには写らない。

実行は自作ツールも宣言できる（`tools: [{name, description, inputSchema}]`、最大32件。形式がおかしければフックと同じく400で実行を断る）。ツールはクライアント側のプロセスで動き、サーバー側では実行しない。モデルへはその実行の間ずっと提示する（常時ロード。カタログ検索にも、プロバイダのツール検索による遅延読み込みにも乗せない）。名前には予約した接頭字（`app__`、配線上の名前だけ。宣言とイベントでは元の名前を使う）を付けるので、本体のツールと名前がぶつかることはない。モデルが呼ぶと、振り分けは PreToolUse フックの判定（`updatedArgs` の差し替えを含む）を通したあと、登録済みの実行関数ではなく、その実行に結び付けた外向きの実行役へ回す。`tool_call` の CUSTOM イベント（スキーマにもある）が元の名前と実際の引数を運び（クライアントが実行するので伏せ字にしない）、呼び出しは同じ answer の窓口への答え（`{toolCallId, result}`＝JSON の値なら何でもよく、文字列でなければ文字列化する。`{toolCallId, error}` でもよい）を待つ。答えが来なければ時間切れでツールの失敗になり、実行を取り消せば待ちも同じく起きる。外のツールの失敗はその呼び出しだけの失敗で、実行は続く。

実行には添付も付けられる（`attachments: [{name?, mediaType, data}]`。`data` は base64、画像もその他のファイルも同じ形。既定では最大8件、デコード後の合計10 MiB まで（どちらも設定で変えられ、`GET /agui/capabilities` で取れる。下の「添付の設定と振り分け」を参照）、名前は表示できる文字で255文字まで、`mediaType` は127文字までの ASCII の `type/subtype`。形が崩れた宣言は hooks と同じく400で実行ごと断る）。添付だけ（ユーザー文なし）の実行もできる。続けての入力は同じ `threadId` での次の実行なので、同じ項目で足りる。`a2a/agui_attachments.py` は、添付をすべてサーバーの作業ディレクトリの下（`.uagent_agui_uploads/<ストアの名前空間>/<taskId>/NN_<安全な名前>`）に保存する。名前空間はリスナーのタスクストアごとに分かれる（SQLite のファイルパスのハッシュから作る `db-…`、ファイルを持たないストアはインスタンスごとの `mem-…` で、終了時に消す）ので、同じ作業ディレクトリから起動した複数のリスナーが互いのアップロードを消すことはない。A2A のターンのツールはタスクごとに隔離された作業場所の中だけで動き、作業場所からの相対パスしか受け付けない。そこでエンジンは、スレッドの各ターンの始めに、そのスレッドで保存したファイル（前のターンの分とこのターンの分）を、信頼できるホスト側の経路（`MxcSessionManager.stage_files`。宛先は単純な相対パスだけで、シンボリックリンクを経由しない。失敗はログに残してターンは続ける）で、その作業場所の `attachments/<taskId>/NN_<安全な名前>` にコピーする。ユーザーメッセージにはその作業場所のパスを書くので、モデルはサンドボックスのツール（`read_file`、`archive_ops`、`python_exec` など）で処理できる。画像はさらに `image_url` の内容パーツとメッセージの `attachments` の一覧（`{type, mime, name, data_url, saved_path}`、Web UI の経路と同じ形）にする。テキストのファイル（`text/*` と、UTF-8 で読める主な構造化テキストの型）はさらに本文にも埋め込む（1件10万文字まで、切ったら印を付ける）。その他のファイルはパスを渡し、読むためのサンドボックスのツールを添える（PDF・DOCX・PPTX・XLSX・ODT・EML・RTF は `document_extract`、zip は `archive_ops`）。画像・PDF・音声をプロバイダー独自の入力形式でも送るかどうかは、モデルごとに `attachment_routing.route_attachment` が決める。メッセージの添付には、モデルへの届き方を `delivery` として記録する。値は `native`（プロバイダー独自の入力形式）、`inlined`（テキストをメッセージに写した。切り詰めたときは `inlineTruncated`）、`path`（それ以上は無く、モデルが保存先をツールで読む）のどれか。直接送ると振り分けた PDF でも、アダプターがかけるリクエスト全体のページ数・サイズの上限（新しいものから。値は `attachment_routing.request_pdf_budget` が各アダプターから読む）に収まらないものは送られないので、`path` と報告する。エンジンはこれを実行スコープに記録し（`record_attachment_delivery`）、実行はメッセージを組み立てた時点で CUSTOM イベント `attachment_delivery`（`{kind, attachments: [{index, name, mediaType, delivery, inlineTruncated?}]}`。スキーマに記載）として送る。サーバーは各 `delivery` を、そのターンの保存済み `metadata.aguiAttachments` に書き込む。画像生成の途中経過も同じ実行スコープのコールバックで流れる。画像ツールは部分画像と最終画像をコアの `image_event` コールバックで知らせ、`build_app` がそのコールバックを、束ねた実行スコープへの中継（`record_image_event`。ホストが既に入れた `image_event` はそのままにし、そのプロセスでの画像の見せ方はホストのものとする）に向け、実行はそれぞれを CUSTOM イベント `image_progress`（`{kind, partial, index, image: {name, mediaType, data}}`。スキーマに記載）として送る。Web UI が見せるライブのプレビューで、完成した画像はツール結果の添付としても届く。保存に失敗したら、タスクを作る前に500で実行を断る。保存する入力メッセージにはメタデータだけを `metadata.aguiAttachments`（`{name, mediaType, size, path}`。`path` は作業場所のパス。専用のキーなので、通常の A2A クライアントのメッセージのメタデータを添付と取り違えることはなく、ここで書いた形のパスだけがアップロード先のファイルに対応する）として残す。会話の継続ではそのターンのユーザー文に `[Attached: 名前 (型) at パス]` の注記として流し、セッション履歴ではターンごとの `attachments` として、パスを除いて返す（ターンがメッセージを組み立てた後は `delivery` も付く）。`GET /agui/sessions/{threadId}/messages/{taskId}/attachments/{n}`（同じゲートと bearer 認証。`n` はそのターンの `attachments` で0から数えた位置）は、保存したファイルの中身を保存した型で返す（保存した値が正しい ASCII の型でなければ `application/octet-stream`）。いつもダウンロードとして返し（`Content-Disposition: attachment` に RFC 5987 の UTF-8 名、`X-Content-Type-Options: nosniff`、`Cache-Control: private, no-store`）、クライアントは過去の添付を表示できる。ターンがそのスレッドのものでなければ404、位置が0以上の整数でなければ400、一覧の外なら404、ファイルがもう消えていれば404。fork したターンは、元のターンのファイルが残っている間はそれを返す。タスクのアップロード先は、そのタスクがストアから消えたら消す。`DELETE /agui/sessions/{threadId}` のあとと保存期間による削除のあとに、そのストアの名前空間の中だけで、タスク ID の名前のディレクトリのうちタスクがもう無いものを消す（シンボリックリンクはたどらない）。作られて10分未満のディレクトリは残すので、ファイルを保存してまだタスクを作っていない実行のものを消すことはない。fork でコピーしたターンは元のターンのファイルを指したままなので、元のセッションを消すとそのファイルも消える。

セッション管理（同じゲートと bearer 認証の下）。セッションは A2A のコンテキストで、ストアにそのタスクが1件でもあれば存在する。再開には専用のルートは要らない（同じ `threadId` で実行すれば続きになる）。`GET /agui/sessions` は、ストアにあるコンテキストを AG-UI と通常の A2A の区別なくすべて、最後の動きが新しい順に返す。各要素は `threadId`、`createdAt`／`updatedAt`（状態を問わずそのコンテキストの全タスクにわたる）、`turns`（SUCCEEDED のタスクだけを数える）、`active`（実行中かキャンセル中のタスクがある）、`activeRunId`（そのスレッドでまだ動いている AG-UI の実行。実行レジストリにあるそのスレッドの、終わっていない最新の実行で、保存場所は別に持たずレジストリから読む。無ければ `null`。通常の A2A で始めたタスクには実行 ID が無いので、`active` が真でも `activeRunId` が `null` のことがある）、`title`（後述。無ければ `null`）、`preview`（最初のタスクのユーザー文、最大200文字）。完了したターンが無いコンテキストも `turns: 0` で出す。`GET /agui/sessions/{threadId}/messages` は完了したターンを古い順に `{taskId, createdAt, updatedAt, user, assistant}` で返す（添付があったターンには `attachments` も付く）。中身は `_context_history` が会話の継続で使う形と同じだが、直近10件ではなく全部で、空の側は `null`。過去のターンのツール呼び出しは保存されていないので出ない。タスクが1件も無い `threadId` は404、完了したターンが無いコンテキストは `turns: []`。どちらも `pageSize`（既定50、`GET /tasks` と同じく1〜200に丸める）と `pageToken` でページを送り、`nextPageToken`（最後のページでは `""`）を返す。ルートごとにトークンの種類が違い、別のルートや `GET /tasks` のトークンは400（`INVALID_ARGUMENT`）で断る。セッション一覧は呼ぶたびに全タスクの軽い項目を読む（`GET /tasks` と同じ）。ページを送っている間に動きのあったコンテキストはトークンより前へ移り、繰り返しては返らない。`GET /tasks?contextId=` は同じレコードを A2A の形のまま全状態で見るための口として残る。ストア側は両方のタスクストアの `list_contexts`／`context_turns_page` で、SQLite には入力メッセージの contextId に対するインデックス `idx_tasks_context_created` を足した（会話の継続のコンテキスト別の問い合わせもこれを使う）。`POST /agui/sessions/{threadId}/fork`（本文は省略可。`{"throughTurn": n}` は完了したターンを1から数えた数で、省略すると全部）は、元のセッションの完了したターンのコピーを持つ新しいセッションを作り、`201 {threadId, sourceThreadId, turns}` を返す。元のセッションは変わらず、新しい `threadId` で実行すればコピーしたターンの続きになる（履歴が空でないので、fork 後の最初の実行でも SessionStart は聞かない）。元のセッションの SUCCEEDED のレコードは1回で読む（`context_succeeded_snapshot`。SQLite は1文、メモリは1回のロック）。同じスレッドの実行は作成順と違う順で終わることがあるが、読んでいる間に終わったターンで `throughTurn` が選ぶ範囲が変わることはない。実行中のターンはコピーしない。コピーには新しい contextId、新しいタスク ID と messageId を付け（ストアは入力メッセージの contextId でしかタスクのコンテキストを見分けない）、`created_at` は元のターンのまま、`updated_at` は fork した時刻にし（古い会話を fork した直後でも保存期間の掃除で消えず、セッション一覧の先頭に出る）、チェックポイント・エラー・`background_jobs` の報告は持たせない（そのジョブは元のタスクのもの）。どちらのストアも時刻が同じならタスク ID で順番を決めるので、新しい ID はまとめて作って並べ替え、元の順に割り当てる。これで時刻が同じターンも fork 側で同じ順に再生される。コピーは `create_many` でまとめて書く（SQLite は1トランザクション、メモリは1回のロック）。失敗したら1件も書かない。エラーは、存在しないスレッドが404。完了したターンが無いスレッド、正の整数でないか完了したターン数を超える `throughTurn`（丸めない）、JSON オブジェクトでない本文は400（`INVALID_ARGUMENT`）。`DELETE /agui/sessions/{threadId}` はセッションの全タスクをまとめて消し（`delete_context`）、204 を返す。存在しないスレッドは404、実行中かキャンセル中のタスクがある間は409（`CONFLICT`。その実行環境・実行バッファ・サブエージェントのジョブがまだタスクを参照している）。設計と理由は `docs/design/AGUI_SESSION_MANAGEMENT_DESIGN.md`、削除と保存期間は `docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`。`POST /agui/sessions/{threadId}/title`（本文 `{"title": "..."}`）はセッションの表示用タイトルを設定し、`{threadId, title}` を返す。タイトルは前後の空白を除いて200文字まで、空なら消す（`title: null`）。タスクと並べてストアに保存し（`set_context_title`。メモリは辞書、SQLite は `context_titles` 表）、セッションと一緒に消える（`delete_context` と保存期間による削除）ので、同じ ID を後で使う会話は無題から始まる。fork ではコピーしない。存在しないスレッドは404、本文が JSON オブジェクトでない・タイトルが文字列でない・上限を超える場合は400（`INVALID_ARGUMENT`）。スキーマのファイルには、これらの要求と応答の形もイベントの集合の外の `$defs` として記録してある（`RunAttachment`、`AttachmentMetadata`、`SessionListItem`）。

設定（同じゲートと bearer 認証の下）。`GET /agui/settings` は `UAGENT_*` 設定のカタログと現在値を返し、`POST /agui/settings`（`{name, value}`。`null` は解除）が1件の値を変える。カタログの導出と、検証して保存する経路は Web UI（`web_impl/settings_catalog.py`。`/api/settings/catalog` の窓口）と共通なので、両側が食い違うことはない。秘密情報の値は決して返さず（読みでは `is_set` だけを伝える）、書き込みは書き込み専用。検証に失敗したら、Web の窓口と同じ文面で400（このサーバーの AIP-193 のエラー形式に入れて返す）。A2A サーバーは bearer トークン1本の方式なので、そのトークンが資格情報そのもので、より細かい管理者の区別は無い。

運用（同じゲートと bearer 認証の下）。`GET /agui/tools-enabled` は `{"enabled": ...}` を返し、`POST /agui/tools-enabled`（`{enabled}`）は LLM へツールを送るかどうかを切り替える。Web UI の `/api/tools-enabled` と同じ意味で、フラグはこのサーバー自身のターンが毎ラウンド読むプロセス全体の `core.tools_enabled`。このプロセスで実行中のターンがある間は変更を409で断る（Web の窓口の busy の文面を AIP-193 のエラー形式に入れて返す）。実行中とは、終端イベントに届いていない AG-UI ラン（human_ask の回答待ちで止まっているランも、ターンが再開するので含む）と、アクティブな状態（`IN_PROGRESS` / `CANCEL_REQUESTED`）の A2A タスク。Web 側のルームのスキルカタログ更新に相当する処理は無い。AG-UI のターンは実行のたびに初期メッセージを作り直し、履歴の再生は user/assistant のメッセージだけを運ぶので、古くなるカタログは残らず、新しい値は次の実行から効く。サンドボックスの前提条件はサーバーのサンドボックスモードに従う（A2A の MXC はオプトイン）。既定の `off` モードではツールはホストで実行されるため、有効にする変更は常に行える。オプトインしたモード（`auto` / `mxc`）では、ツールを有効にする変更は、適合する MXC サンドボックスの実行基盤が入っていない場合も409（`FAILED_PRECONDITION`）で断る。ツールを無効にして起動したサーバー（`--no-use-tool` / `UAGENT_USE_TOOL=0`）は実行基盤を初期化しないので、成功と返してもサンドボックスのツールが全部断られるだけになる。その代わり、ツールを有効にして再起動が必要だと伝える。無効にする変更は常に行える。`GET /agui/logs` は `/api/logs` と同じもので、セッションの一覧をページ分け（`page` / `per_page` / `q`）し、包みも項目の形も同じ。出どころも同じで、SQLite のセッションストア（タスクの成果物の窓口と同じく必要時に開く。A2A のターンはターンごとにこのストアへ接続する）か、無ければ JSONL のログファイル。bearer トークン1本の方式なので、一覧はローカル相当の無フィルタ。Web 側のファイル分岐と違い、現在のログファイルも含める。このサーバーはタスクごとに `core.LOG_FILE` を切り替えないので、JSONL 方式ではこのプロセスの全ターンがそのファイルに入るからだ。ログ本文のプレビューと、流れてくるログ行のライブ配信はこの窓口の対象外。

メモリ（同じゲートと bearer 認証の下）。`GET /agui/memories` は長期メモリの一覧を返し、`POST /agui/memories`（`{note}`）は1件追加し、`PUT /agui/memories/{memory_id}` は1件の本文を置き換え、`DELETE /agui/memories/{memory_id}` は1件を忘れる。ストアと意味は Web UI のローカルモードの `/api/memories` と同じで、どちらも `tools.long_memory`（SQLite ストア、または JSONL ファイルの上にあるローカル（無スコープ）の層）を通る。この層は呼ぶたびにストアを開き直すので、この窓口が読み書きするのは CLI、エージェントのツール、ローカルの Web UI が見るのとまったく同じ記録で、削除はツールと同じ忘却の伝播を動かす。項目は Web の一覧の位置番号ではなく `memory_id` で指す（どの記録も安定した ID を持ち、位置番号はどれか1件が変わるたびにずれるため）。一覧の項目は Web の形（`idx` / `ts` / `datetime` / `note`）を保ち、加えて `memory_id` を持つ。置き換えはストア層の検査結果を区別して返し（長すぎるノートや資格情報らしく見えるノートは400）、Web の位置番号の経路が同じ失敗を404に畳むのとは違う。追加は Web の振る舞いそのまま。principal/project でスコープする `/api/me/memories`（リビジョン、共有の許可）は、設定で名義を固定する形で別に出している（下の個人メモリの行を参照）。ここでは bearer トークン1本の方式なので、そのトークンが資格情報そのもの。変更への応答は `/api/memories` と同じ `{"ok": true}` で、エラーは AIP-193 の形式に入れ、文面は Web の窓口にあるものを使う（ストアが読めない場合は 503 で `memory_unavailable`）。

個人メモリ（Memory V3。同じゲートと bearer トークン 認証の下）。`/api/me/memories` とその周辺の窓口を、名義を設定で固定する形で出す。`GET`/`POST /agui/me/memories`、`PUT`/`DELETE /agui/me/memories/{memory_id}`（リビジョン確認つき。`expected_revision` がずれると409）、`GET`/`POST /agui/me/memories/{memory_id}/grants` と `DELETE /agui/me/memories/{memory_id}/grants/{grant_id}`、`GET /agui/me/shared-memories`（と `/{memory_id}`）、`GET /agui/me/projects`。身元はサーバーの設定からだけ決める。この窓口は `UAGENT_A2A_MEMORY_PRINCIPAL` が「このサーバーが名乗る principal」を指しているときだけ登録され（未設定なら窓口自体が無い）、プロジェクトはサーバー側の結び付け（`UAGENT_MEMORY_PROJECT`、無ければサーバーの作業場所のプロジェクト）で、リクエストに principal やプロジェクトの値が入っていても無視する。記録は Web の窓口と同じく `ScopedMemoryStore` を通り、プロジェクトの参加確認（読みは viewer、書きは editor）もポリシーのまま。参加記録はここでは作らないので、設定した principal に対象プロジェクトの参加記録（または `UAGENT_ADMIN_PRINCIPALS` への記載）が無いと、ストアの403がそのまま返る。**注意: 名義を設定すると、bearer トークン が実質その人として振る舞う。** トークンを持つ人はその人の V3 メモリの読み・書き換え・削除・共有が全部でき、共有の記録も本人名義になる。トークンはその人の資格情報として守ること。V3 は SQLite のメモリ保存が前提で、Web 側ストアの失敗がそのまま出る。エラーは Web の分け方（参加できなければ403、リビジョンの競合は409、入力の誤りは400）を AIP-193 の形式に入れて返す。プロジェクト共有メモリと部屋のメモリは次の段落の窓口で出す。A2A のエージェント実行も、名義を設定するとその名義で動く（`a2a/run_identity.py` 参照）。実行のターンは principal とサーバー側の結び付けのプロジェクトを持ち、本人の私用ルームへの私用セッションとして結び付くので、実行中の想起とマーカー保存はこの V3 の個人棚を使い、従来側のローカルのメモリはその実行からは見えない。名義が未設定なら、実行は従来どおりローカルの身元と従来側の棚のまま。実行の準備も Web の私用セッションと同じく fail-closed で、SQLite でない・プロジェクトの結び付けが無い・principal の参加記録が無い場合は、実行は始まる前にその確認の文面で失敗する。

共有メモリ（Memory V3。同じゲートと bearer トークン 認証の下）。プロジェクト共有メモリと部屋のメモリを、個人メモリと同じく名義を設定で固定する形で出す。`GET`/`POST /agui/projects/{project_id}/memories`、`PUT`/`DELETE /agui/projects/{project_id}/memories/{memory_id}`（リビジョン確認つき。`expected_revision` がずれると409）と、`GET`/`POST /agui/rooms/{room_id}/memories`、`PUT`/`DELETE /agui/rooms/{room_id}/memories/{memory_id}`（同じくリビジョン確認つき）。身元はサーバーの設定からだけ決める。この窓口は `UAGENT_A2A_MEMORY_PRINCIPAL` が「このサーバーが名乗る principal」を指しているときだけ登録され（未設定なら窓口自体が無い）、プロジェクトはサーバー側の結び付け（`UAGENT_MEMORY_PROJECT`、無ければサーバーの作業場所のプロジェクト）で、パスのプロジェクトが結び付けと違えば断り、部屋の窓口のプロジェクトは結び付けだけから決める。パスにあるプロジェクトや部屋の ID は資源の識別子で、身元ではない。記録は Web の窓口と同じサービス（`ProjectMemoryService`、`RoomMemoryService`）を通り、確認はポリシー層のまま: プロジェクトの参加確認（読みは viewer、書きは editor、削除は admin が全部・editor は自分の記録だけ）、部屋とプロジェクトの結び付け、部屋の参加確認（参加していれば読み、書きは editor 以上、削除は admin が全部・editor は自分の記録だけ）、私用ルームの持ち主の確認。参加記録や部屋の結び付けはここでは作らないので、設定した principal に対象プロジェクトや部屋への参加記録（または `UAGENT_ADMIN_PRINCIPALS` への記載）が無いと、ポリシー層の403がそのまま返る。**注意: 名義を設定すると、bearer トークン が実質その人として振る舞う。** トークンを持つ人はその principal が届くプロジェクトと部屋のメモリを読み書きでき、記録も本人名義になる。トークンはその人の資格情報として守ること。V3 は SQLite のメモリ保存が前提で、Web 側ストアの失敗がそのまま出る。エラーは Web の分け方（参加できなければ403、リビジョンの競合は409、入力の誤りは400）を AIP-193 の形式に入れて返す。A2A のエージェント実行が読む棚は個人メモリの段落のとおりで、名義を設定した実行は同じ V3 の棚を使う。この窓口はその管理窓口。

プロフィール（同じゲートと bearer 認証の下）。`GET /agui/profile` は現在のユーザープロフィールを返し、`POST /agui/profile/rebuild` は過去のログから作り直し、`DELETE /agui/profile` はプロフィールのファイルを消す。意味は Web UI の `/api/profile` 系（読み、`/api/profile/fromlog`、`/api/profile/clear`）に `/api/me/profile` の名義キーを合わせたもので、すべて `profile_manager` を通る。プロフィールは身元でキーが決まる JSONL のスナップショットで（ローカルの身元は既定の `scheck_profile.jsonl`、名前のある principal は `profiles/` の下のダイジェスト名のファイル）、この窓口が読み書きするのは Web UI、CLI、プロフィール作成ワーカーが使うのとまったく同じプロフィール。身元はサーバーの設定からだけ決める。`UAGENT_A2A_MEMORY_PRINCIPAL` を設定するとその principal のプロフィール（A2A のエージェント実行が使うのと同じ身元）を扱い、未設定ならローカルのプロフィールを扱う。ローカルの身元にもプロフィールがあるので、この窓口は常時登録される。作り直しは `profile_from_logs` を実行の名義の結び付け（`a2a/run_identity.py`）の中で動かす。この関数は身元を結び付けられたターン文脈から取るので、読み直すセッションも書き先のファイルも、その身元の実行自身と同じになる。結び付けの準備の拒否（SQLite でない・プロジェクトの結び付けが無い・principal の参加記録が無い）は409の `FAILED_PRECONDITION` で、作り直す元が無ければ Web の窓口の失敗の文面を AIP-193 の形式に入れて500で返す。**注意: 名義を設定すると、bearer 認証がプロフィールについても実質その人として振る舞う**（個人メモリの窓口と同じ）。
