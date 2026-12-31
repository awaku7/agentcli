# DEVELOP（開発者向け）

この文書は、**uag**（ローカルで動くツール実行エージェント）の開発者向けメモです。英語版は [DEVELOP.md](DEVELOP.md) です。内容が食い違うときは英語版を正とします。

## セッションとWebルームの動作

セッションの書き出しと取り込みは、`runtime/session_portability.py`（上限付きの暗号化形式と正規化した投影）、`SessionStore` への一括取り込み、`session_cli.py`、`web_impl/routes_portability.py` で実装しています。`cli_entry.py` は、対話モードやプロバイダーの初期化より前に `uag session` を振り分けます。取り込んだ参照は出どころを示す情報にすぎず、認可や実行状態としては扱いません。形式とセキュリティ上の不変条件は[ワイヤー形式の文書](../../../docs/SESSION_PORTABILITY.md)を参照してください。この境界を変えるときは `tests/test_session_portability.py` と `tests/test_web_session_portability.py` を実行します。どちらもCIのPython互換性テストに入っています。

SQLiteのセッション選択には、直近に表示した一覧の0始まりの番号を使います。対象の一覧は `:sessions list`、`:sessions search`、SQLiteの `:logs`、`:load`、`:sessions load` です。2つの読み込みコマンドは、一覧の番号とIDの対応をcoreに保持します。そのため、現在のセッションを除外したり、後から保存順が変わったりしても、表示した番号はずれません。`:cont` だけは別で、直前の一覧に関係なく、最終workdirが現在のworkdirと同じ（`:logs` の既定と同じ範囲の）セッションのうち、最も新しい**現在使っていない**ものを選びます。該当がなくても、別のworkdirのセッションは選びません。検索結果が空のときは、前の番号付き一覧を残します。WebのHTTPとWebSocketのコマンドは、選択状態をルームに結び付けます。coreを共有するルーム同士が、互いの番号を上書きすることはありません。Webの読み込みは、有効なセッションもルームに結び付け、状態とworkdirをルームに復元します。共有のcoreは結び付け直さず、プロセスの作業ディレクトリも変えません。

読み込んだルームのターンをワーカーが順番に実行する間は、そのセッションID、Responsesの継続情報、ツールのコンテキスト、エージェントの状態を一時的にcoreへ入れます。ワーカーは終了時（エラー終了も含む）に、更新した状態をルームへ保存し、前のcoreとコールバックの結び付きを戻します。表示した一覧が正で、一覧にない番号は拒否します。

`:logs` は、どちらの保存方式でも、既定で現在のworkdirに絞ります。セッションの最終workdirは、最後に記録した `[CWD]` マーカーです。なければ、記録したプロジェクトのパス（`project_path`、またはJSONLのセッション情報レコード）を使います。workdirが分からないものは、既定の一覧に出しません。`:logs --global` は全workdirを一覧にし、`all` / `--all` は件数の上限を外すだけです。SQLiteは最終workdirをセッションの行に持ち（`final_workdir` / `final_workdir_key`。索引付きで、`[CWD]` を追記するたびに更新し、移行時に1回だけ補完します）、LIMITの前にSQLで絞ります。JSONL側はファイルごとに求め、更新時刻とサイズで無効になるキャッシュを使います。JSONL側の `:load <番号>` は、直近の `:logs` の一覧（`core.last_log_view()`）で解決し、上のSQLiteの動作とそろえています。選択の動作を変えるときは `tests/test_session_sqlite_commands.py` と `tests/test_session_search_command.py` を実行します。

LLMへの要求が最終的に失敗すると、セッションストアの `llm_error_events` テーブルに記録します。対象は、共通のOpenAI互換のラウンド経路（vLLMを含む）と、専用の経路（Claude、Gemini、DeepSeek系、Z.AI、Vercel、Together、Novita、PFN、Grok）です。画像の生成と編集、画像解析、音声の合成と文字起こしといったメディア系ツールの最終的な失敗も、`record_tool_error` で同じテーブルに記録します。こちらはcoreではなくツールのコールバックを通してセッションストアに届き、メッセージの診断情報は持ちません。記録するのは、プロバイダーとモデル、例外の種類と状態、伏せ字にしたエラーメッセージ、メッセージのroleの並びです。プロンプトと応答の中身は含みません。この記録は診断専用で、メッセージの流れの外にあります。セッションの読み込みでは返さず、セッションを削除すると一緒に消えます。

Webのワーカーは、プロセス全体のワーカーロックを待つ前に、自分のルームを予約します。待っているルームは `busy=true`、`label=QUEUED` になり、実行が始まると `BUSY`、終わると `IDLE` になります。予約済みの同じルームへの2つ目の送信は拒否しますが、別のルームは自分のターンを予約できます。プロセスのcwdとcoreのログ用コールバックは、全体のロックを持っている間だけ、記録、変更、復元します。これにより、待っているルームが、実行中のルームのworkdirを変えたり、別のワーカーのコールバックを戻したりすることを防ぎます。

ページは、WebSocketを開くときにブラウザーのタイムゾーンを伝えます（`tz`。Windowsのようにタイムゾーンのデータを持たないPythonのために `utc_offset` も）。接続はそれを各ターンの `TurnContext.time_zone` に入れます。利用者やモデル向けに時刻を書くコードは `runtime/turn_time_zone.py`（`turn_now`、`as_turn_time`）を使い、届いていなければPCのタイムゾーンになります。保存する時刻はUTCのままです。

待っているルームの停止ボタンは無効です。WebSocketの割り込み処理は、共有の割り込みフラグを変えたり確認を取り消したりする前に、`active_room_lock` の下で、前面の `worker_room` の持ち主かどうかを確かめます。待機中や停止中のルームが、別のルームを止めることはできません。ルームAとBの同時実行と、割り込みの所有権の回帰テストは `tests/test_web_loaded_session_runtime.py` です。直列モードでは、接続時の初期化が表示先を決めるために一時的に `active_room` を結び付けることがあります。ただし `worker_room` を設定・解除するのは直列化したワーカーだけなので、初期化が別のルームを止める権限を得ることはありません。

Webの前面での同時実行数は、`uagw --room-workers N` か `UAGENT_WEB_ROOM_WORKERS=N` で設定します。既定は5です。明示的に1を選ぶと直列のワーカーになり、2以上では `web_impl/process_workers.py` の、上限付きのspawn / IPCブリッジを使います。隔離、起動時の優先順位、ライフサイクル、現在の制限は[Webルームの同時実行](../../../docs/WEB_ROOM_CONCURRENCY.md)を参照してください。この経路を変えるときは `tests/test_web_process_workers.py` を実行します。

MXCサンドボックスを使う信頼済みのローカルWebでは、ターンごとの上限付き子ワーカーで、独立したルームを同時に実行できます。サンドボックスのツール呼び出しは、サイズに上限のあるJSON RPCのパイプでWebプロセスに渡します。MXCのマネージャーはWebプロセスが持ち、要求ごとに、結び付いたルームのスコープと認可を確かめ直します。1つのルームで同時に動くターンは1つだけで、ローカルのサンドボックスワーカーは最大4つです。枠がすべて埋まっているときは、待機中のWebルームワーカーのうち、最も長く使われていないものを退避します。ルームの作業場所は消さず、次のツール呼び出しでワーカーを作り直します。実行中のセッションは追い出しません。退避したルームのスコープを失効させると、その作業場所を削除します。親プロセスですでに動いているMXCの呼び出しは、停止要求では取り消せません。ツールの制限時間内に終わってから、子が割り込みを処理します。

### Webのアップロードとサンドボックス

Web UI のアップロードは `<ルームの base>/.uagent_web_uploads/<ルーム>/` に保存する。サンドボックスを有効にすると、ルームのツールは隔離された作業場所の中だけで動き、作業場所からの相対パスしか受け付けない。そこでターンを動かす前に、そのターンのアップロードを、マネージャーの信頼できる経路 `stage_files` で作業場所の `attachments/<保存名>`（150文字を超える名前は、先頭・ハッシュ・拡張子を残して短くする）にコピーする（`web_impl/upload_staging.py`。子ワーカーに渡す場合は親プロセスが渡す前に、プロセス内で動かす場合はスコープを結び付けたあとにコピーする）。メッセージにはホストのパスではなく作業場所のパスを書く。添付の項目はブラウザから来るので、コピーするのはルームのアップロード先の直下にある通常のファイルだけで、失敗したらログに残してホストのパスのまま進む。画像と一緒に送ったファイル（PDF など）も、マルチモーダルのメッセージで名前とパスを伝えるようにした（以前は抜け落ちていた）。

### 添付の設定と振り分け

添付の設定と振り分け（issue #680）は、AG-UI・Web UI・GUI で共通にした。`runtime/attachment_settings.py` に、以前は固定値だった上限をまとめた。`--attachment-max-count`（8）、`--attachment-max-total-bytes`（10485760）、`--attachment-inline-max-chars`（100000。0 なら埋め込まない）、`--attachment-native auto|off`、`--attachment-native-max-bytes`（0 はモデルの上限以外に制限なし）、`--attachment-native-max-pages`（0 は各アダプターの既定値で、Claude 100・Gemini 1000・OpenAI 制限なし。値を決めると1ファイルにもリクエスト内の PDF 全体にも効くが、モデル自身の上限は超えない。`attachment_routing.pdf_page_limit` を参照）、`--attachment-transcribe-max-bytes`（26214400。下の「ホスト側での代行実行」を参照）。どれも `uag`・`uaga`・`uagw`・`uagg` のオプションで、引数を解析した直後、最初に `.env` を読む前に、対応する `UAGENT_ATTACHMENT_*` 環境変数へ設定する。起動時の環境のスナップショットに入るので、`.env` より優先され、あとで読み直しても消えない（オプション > 環境変数 > 既定値）。環境変数の値が不正なら既定値に戻し、ログに残す。`GET /agui/capabilities`（AG-UI のゲートと bearer 認証）は実際に使う上限を返すので、クライアントは決め打ちしなくてよい。`attachment_routing.route_attachment` は、添付ごとに、プロバイダー自身の入力形式でも送る（`native`）か、パスだけで渡すかを決める。`native` には、`--attachment-native auto`、上限内のサイズ、アダプターの対応、モデルの対応がすべて要る。画像のアダプターとモデルの確認は、既存の `util_image.provider_allows_chat_vision`（プロバイダー登録の画像の送り方と llmcapa の vision。モデルが不明なら画像として送る）で、これを GUI・CLI に加えて AG-UI と Web UI でも使うようにした（CLI も、振り分けや設定で外れた画像・動画は埋め込まない。llama.cpp の動画は `input_video` パート、Gemini・Vertex AI はインライン添付、OpenAI の GPT-6.3 Astra は MP4 を一時アップロードして `video_read` を使い、パスは入力文に残す）。画像として送らない画像は、ほかのファイルと同じくパスで渡す（GUI も同じ。GUI の `analyze_image` の経路は、画像を受け付けないプロバイダーやモデルのときだけ使う）。そのまま送るかどうかの切り替えとサイズの上限は、GUI の llama.cpp 向けの動画にも効き、外れた動画はパスで伝える。文書・音声・動画は、`attachment_routing.ADAPTER_NATIVE_INPUTS` への登録と、llmcapa の対応（ファイル・音声・動画の入力、`document.input_mime_types`、`document.max_input_bytes`）が要り、モデルが不明ならパスで渡す。この表に載せるのは、アダプターがそのまま送れるもので、Gemini・Vertex AI の音声（10 MB まで）・動画（1ファイル10 MBまでのインライン添付。llmcapa の `video_input` 対応が必要。`generateContent` は `inline_data`、Interactions API は `video` コンテンツ）。OpenAI の MP4 は GPT-6.3 Astra のみ対象で、Files API に `user_data` として一時アップロードし、Responses API の `video_read` を使う。ラウンドの終わりにファイルを削除する。OpenAI は、ホスト側の `video_read` を、クライアントが実行するツールと一緒に受け付けない。そのため、動画を渡したターンではローカルのツールを送らない。次の質問からはツールを戻し、動画はパスだけで渡す。アップロードはレジストリのラウンドが1回だけ行い、リクエストを再試行するときも同じファイルを使う。履歴全体を送り直し、`previous_response_id` は保存しない（保存した応答が削除済みのファイルを指すため）。CLI と GUI は、動画でも文書と同じく API を予測する。Claude の PDF（base64 の `document` ブロック。`providers/llm_claude.py` で本文の前に置く）。Claude の PDF は、リクエストの上限がプラットフォームによって違い、しかもリクエスト全体にかかるので1件24 MiB までとし、ページ数は既定で100まで（1M トークン未満の文脈での上限）とする。1ページごとにテキストと画像の両方のトークンを使うので、100にしておけば PDF が文脈を埋め尽くさない。`--attachment-native-max-pages` で、モデルの上限（llmcapa の `document.max_pages`。1M トークンの文脈なら600）まで引き上げられる。Gemini API の PDF もインラインで送る（`providers/llm_gemini.py`。generateContent では `inline_data` のパート、Interactions API では `document` のコンテンツ）。1件32 MiB・1000ページまでとする（公式ドキュメントでは1ファイル 50 MB・1000ページ、1リクエスト1000ページ、インラインのデータは1リクエスト 100 MB まで）。Vertex AI の PDF も同じ形で送る。上限はモデルごとに違い、画像用のモデルには3ページまでのものもある。llmcapa にこのプロバイダーのページ数の上限はないので、ファイルを受け取れて文章だけを出力する Gemini のモデルに限る（`NativeInput.text_gemini_only`。画像用のモデルと、llmcapa が知らないモデルはパスで渡す）。1件もリクエスト全体も 14 MiB・1000ページまでとする（公式ドキュメントでは対象のモデルは1ファイル 1000ページ以上。リクエスト全体の大きさは資料によって違うので、base64 にして 20 MB に収まる値にした）。OpenAI の PDF は Chat Completions の `file` パート（`{"type": "file", "file": {"filename", "file_data": <data URL>}}`）として送り、Responses API では `responses_common.normalize_content_items` が `input_file` に直す。1件32 MiB までとする（公式ドキュメントでは1ファイル 50 MB 未満、リクエスト内のファイル合計 50 MB まで。ページ数の上限は記載がない）。Responses API では、Word・Excel・PowerPoint・RTF・ODT の文書も同じように送る（`NativeInput.responses_media_types`。Chat Completions の file パートは PDF だけを受け付け、テキストの形式は本文に入れる）。振り分けの時点ではそのラウンドの API がまだ決まっていないので、`capability_resolver.responses_transport_selected`（ラウンドと同じ決め方：`UAGENT_RESPONSES` のオン・オフ、なければ自動の判定）で予測する。API を知っている送る直前の変換（`use_responses_api`）は、こうした文書を Responses API のときだけ送り、それ以外はパスのままにする。AG-UI・Web UI・GUI は、PDF と同じく文書のバイト列を data URL として添付に付ける（`attachment_routing.document_attachment_data`）。パートは `runtime/provider_context.project_messages_for_provider` が `openai` のときに作るので、レジストリ経路と旧経路のどちらでも送られる。リクエスト全体で 45 MiB の予算を新しい PDF から数え、パートにした PDF と予算を超えた PDF は、送る側の写しの `attachments` から取り除く。ページ数の上限がないプロバイダーでも、PDF をそのまま送るにはページ数がわかる必要がある。PDF のページ数は pypdf で数え（`attachment_routing.pdf_page_count`）、数えられない PDF（pypdf が無い、壊れている、暗号化されている）はパスで渡す。AG-UI と Web UI は、そのまま送ると決めた PDF の添付に data URL を付け、GUI はそのまま送るファイルの添付を足す（`attachment_routing.native_file_attachments`）。CLI も、入力した文に書かれたファイル（`util_image.extract_file_paths`。引用符で囲めば空白を含むパスも可）のうち、モデルがそのまま受け取れる文書・音声を、画像と同じ確認に並べる（`cli_impl.main._build_cli_user_message`）。y と答えたときだけ添付し、それ以外は文だけを送って、モデルがツールで読む。ここでも API は予測するので、OpenAI の Office 文書は、そのラウンドが Responses API を使うときだけ対象になる。Claude に送るには、llmcapa がそのモデルのファイル入力を対応と答える必要がある（Anthropic のカタログは公式の PDF 対応ページから導く）。Claude のページ数と大きさの上限はリクエスト全体にかかるので、アダプターは送る会話全体で予算（既定で100ページ・24 MiB。ページ数は `attachment_routing.pdf_page_limit`）を数え、新しい PDF から入れる。Gemini のアダプターも同じように数える（1000ページ・48 MiB）。どちらも `attachment_routing.pdf_attachment_data` と `request_pdf_allowance` を使う。添付の項目にはページ数（`pages`）を持たせ、ページ数がわからない PDF や予算を超える PDF は document として送らない（パスは本文に残る）。Web UI は保存する履歴から添付を取り除くので、そのターンでそのまま送る文書と動画だけ（動画は data URL を除く。`attachment_routing.turn_native_attachment`）をターンの履歴メッセージに残し、ターンが終わったら取り除く。以降のターンにはパスだけが残る。GUI では PDF も画像と同じく会話の履歴に残るので、予算に収まる間は以降のターンでも送り直す。パスで渡すと決めた添付は、メッセージの `attachments` で `"native": False` を付け、すべての添付を読む Gemini のアダプターもそれを飛ばす。保存したファイルとそのパスは、どの場合も残る。

### ホスト側での代行実行

ホスト側での代行実行（`runtime/sandbox_host_broker.py`）は、サンドボックスのターンに、隔離されたワーカーからは届かないサービスを使わせる仕組みで、サンドボックスにネットワークも API キーも渡さない。今あるのは `audio_transcribe` の1つだけ。サンドボックスのツール一覧と一緒にモデルへ示し（固定の定義で `url` は無い）、サンドボックスのツールと同じ経路で扱う（`mxc_backend.sandbox_routed_tool_names`）。`MxcSessionManager.run_tool` はほかのサンドボックスの呼び出しと同じくスコープを確かめ、作業場所のパスの別名（`@A{n}/...`）を、単発実行のツールと同じく作業場所の相対パスに展開してから（ホスト側で `.uag/` の別名の保存ファイルを読むときは、単発実行のツールの場合も含め、同じくリンクをたどらず大きさに上限のある読み方をする）、ホストがそのスコープ自身の作業場所からファイルを読む。受け付けるのは単純な作業場所の相対パスだけ（絶対パス・`..`・`\`・`:` は不可）。`dir_fd` があるプラットフォームでは、ディレクトリとファイルを1段ずつ前のものからの相対で `O_NOFOLLOW` と `O_NONBLOCK` で開く（FIFO でホストが止まらない）。`dir_fd` が無い場合（Windows）は、開く前と後の両方で途中のシンボリックリンクとジャンクションを断り、開いたハンドルが作業場所の中で見つけたファイルと同じもの（ボリュームとファイル番号）であることを確かめる。そのうえで開いたハンドルで通常のファイルであることを確かめ、`--attachment-transcribe-max-bytes`（既定 26214400）で大きさを制限する。中身はホストの一時ファイルへ写すので、送る内容をサンドボックスが差し替えることはできない。文字起こしはホストの `UAGENT_AUDIO_TRANSCRIBE_*` の設定で `audio_transcribe_tool.transcribe_trusted_file` を通して行い、作業フォルダの確認は飛ばし、結果にはホストのパスではなく作業場所のパスを書く。知らない引数（`url` を含む）は断る。Web のプロセスワーカーでは、マネージャーを持つ親プロセスへサンドボックスの RPC で渡し、代行実行の呼び出しは RPC の120秒ではなく最大660秒待つ。AG-UI は、音声の添付には `audio_transcribe` を使うようモデルに伝える。

## ローカルメッセージング

`runtime/local_messaging.py` は、同じOSユーザー・同じマシンで動くUAGプロセス同士の共有SQLiteメールボックスと、プロセス内のpollerを提供する。対話CLI/GUIは `UAGENT_LOCAL_MESSAGING=off` でない限り自動で参加し、認証済みWeb private roomにもroom/principal/projectで範囲を絞ったendpointができる。A2Aの参加には追加で `UAGENT_LOCAL_MESSAGING_A2A=on` が要り、A2Aタスクは明示的にstatus返信を取得する。メッセージの種類は `status_request`、`request`、`status`（状況の返信）、`reply`（`request` への答え）。`local_messaging` Toolの `send` には `mode` があり、`status`（既定）は `status_request` を送って受信側が公開済みstatusで自動返信し、`request` は本物の作業依頼を送る。公開statusは、明示されたpurposeがあればそれが優先され、無ければホストのstatus providerがheartbeatごとに短い自動statusを出す（CLI/GUIはcoreの状態で、ユーザーの入力待ち・実行中ツールなどの現在のラベル付き処理中・待機中。Webはroomの処理中/待機中）。

CLI/GUIホストはrequest配送を受け付ける。ランタイムは `request` を受理済みにし、`local_request_received` イベントを出し、ホストは `[LOCAL]` 行を表示して、依頼文を `external_message_text` で未信頼データとして囲んだうえで次のturnの入力として実行する。Toolが送る依頼は `reply_expected` を立て、そのturnの最後のassistantテキストを `reply` メッセージとして1回だけ自動で返す（CLI/GUIは `RequestTurn`、Webは `_turn_result`。最大20,000文字）。`reply` は `in_reply_to` と `outcome`（`completed`、`failed`、`interrupted`、`rejected`、`peer_gone`、`expired`）を持つ。`completed` 以外の本文は固定文で、エラーの詳細は送らない。受信側のendpointが登録を外すかプロセスが終了すると、未回答の依頼にはストアが `peer_gone` で答える。heartbeatが遅れただけで生きているプロセスは、受理済みの依頼を持ち続ける。送信側のホストは返信を表示し（`local_reply_received`）、元の依頼を添えた新しいturnとして実行する。返信は返信を求めないので、往復は1回で終わる。`reply_expected` の無い依頼（旧版の送信元）には、従来どおり囲みの外側に「mode='request' で送信元へ返す」案内を付ける。イベントループは直列なので、実行中のturnがあれば後ろに並び、割り込まない。Web private roomのendpointも配送を受け付ける。roomアダプタは、囲んだ依頼文をWebワーカー経由で本物の新しいturnとして実行する。turnの文脈は配送時点でroomに束縛されたconnectionから作り直し（`make_turn` がOIDCセッションとroom権限を再検証し、無効ならfail-closedで実行しない）。roomが処理中なら拒否せず空きを待ち、ワーカーの競合で落ちたturnは回数を区切って再試行し、それでも始められない場合はroomへ `[LOCAL]` の失敗通知を表示する。配送できないランタイム（イベントキューが無い、ホストが受け付けていない）では、`request` はstatus自動返信に落として黙って捨てない。A2Aの `inbox` は `status` と `reply` を集め、`status_request` には自動返信し、`request` は飲み込まずにメールボックスへ未決定のまま残す。endpoint は作業依頼を受け付けるかどうかを公開する。inbox をポーリングしない endpoint（A2A endpoint）は受け付けないと公開し、そういう endpoint 宛の `request` は、pending のまま失効させるのではなく、`send_message` が送信時に理由付きのエラーで返す（A2A 宛は `a2a_send` ツールへ案内する）。この公開が始まる前に書かれた endpoint レコードには値が無く、受け付けるものとして扱う。受信したstatus返信はUIだけの通知として表示する。peer一覧・status照会・作業依頼の送信は自然文で依頼し、メッセージング用のコロンコマンドは無い。この経路を変えるときは `tests/test_local_messaging.py`、`tests/test_local_messaging_tool.py`、`tests/test_web_local_messaging.py`、`tests/test_local_peer_i18n.py` を実行する。設計は [`LOCAL_UAG_MESSAGING_DESIGN.ja.md`](../../../docs/design/LOCAL_UAG_MESSAGING_DESIGN.ja.md)。

エントリポイント:

- CLI: `python -m uagent`（コマンド: `uag`）
- GUI: `python -m uagent.gui`（コマンド: `uagg`）
- Web: `python -m uagent.web`（コマンド: `uagw`）

補足:

- この文書では、**uagent** はPythonのパッケージとコードを、**uag** は利用者から見たCLIのプロジェクト名を指します。
- 起動時の動作は、特に書いていない限り、すべてのエントリポイントで共通です。
- CLI、GUI、Web UIは、prompt_toolkitの `FileHistory` 形式の入力履歴ファイルを1つ共有します。GUIとWeb UIは `utils/input_history.py` を使い、複数行の入力を1件のまま保ちます。
- GUIの出力欄は、読み手が一番下にいるときだけ新しい文章を追いかけます（`scheckgui_impl/output_scroll.py`）。`tests/test_gui_mainwindow.py` は、macOSのCIジョブで本物のQtを使って実行します。
- 指示ファイル: `runtime/instruction_files.py` が探して読み（順序、`AGENTS.md` を `CLAUDE.md` より優先、ルール、`@` の取り込み、除外）、`runtime/runtime_instructions.py` が必要なら利用者に確認し、システムメッセージにします。非対話モードでも読み込みますが、確認はせず、一覧は標準エラー出力に出します。組み込みモードでは、`UAGENT_LOAD_INSTRUCTIONS=1`でない限り読み込みません（`instructions_off_reason`）。下のフォルダーの指示と `paths` 付きのルールは、ツールがそこのファイルを使ったときに `runtime/nested_instructions.py` が足します。ツールメッセージの `_uagent_instructions` に入れておき、`project_messages_for_provider` が結果の後ろに付けます。システムメッセージにしないのは、それをリクエストの先頭にまとめるプロバイダーがあり、プロンプトキャッシュが切れるためです。`note_workdir_change` は、リクエストのたびに、モデルに最後に伝えた作業ディレクトリとプロセスの作業ディレクトリを比べ、違っていれば、新しい場所の指示ファイルを付けた注記を、最新の利用者メッセージかツール結果に付けます（`_uagent_workdir`）。何が場所を変えたかは問いません。移動の `[CWD]` 記録は、再開用に履歴へ残しますが、送信はしません。圧縮の後は、短くしたリクエストに残っていないものを `follow_projection` が会話からも外し、必要になったらまた渡します。サブエージェントには、起動時の分をシステムプロンプトに入れ（`instructions_for_sub_agent`）、残りをツール結果の後ろに付けます（`SubAgentInstructions`）。`AgentSpec.project_instructions` がオフなら渡しません。`:instructions`（`runtime/instruction_report.py`）は、読み込み済みのファイルを、別に持つ一覧ではなく会話そのものから調べ、読んでいない理由を `find_skipped_files` から得ます。ファイルを読まない条件を増やすときは、`_Finder.skip` で理由を記録してください。プロジェクト外からの取り込みには、スキルと同じプロジェクトの信頼が必要です。`docs/ENVIRONMENT.ja.md` の「指示ファイル」を参照してください。
- `:sessions new` は、動作中のCLIまたはGUIで新しいセッションを始めます（`util_cmd_session._start_new_session`）。起動時のメッセージを作り直し、使用中の指示ファイルと `--role` のプロンプトは引き継ぎます。スキル、ツール、エージェント、Responsesの状態はリセットし、サンドボックスが有効でなければSessionStartフックを実行します。Web UIでは、代わりに新しいルームを開きます。
- GUIのサイドバー（`scheckgui_impl/sidebar.py`）には、過去のセッションの一覧と、Web UIと同じ並びのコマンドボタンがあります。セッションの再開は `:sessions load` をキューに入れて行うので、入力したコマンドと同じ経路を通ります。`human_ask` の回答待ちのときに再開や新しいセッションを選ぶと、`cancel` と答えてそのターンを止め、すぐに切り替えます（`scheckgui_impl/leave_turn.py`）。画面と文章にはNoto Sans、絵文字にはNoto Color Emojiを使います。足りないフォントは、Google FontsとNoto CJKのリポジトリの固定したコミットから、裏で `<state>/fonts` にダウンロードし、SHA-256で確かめます（`scheckgui_impl/font_files.py`。`UAGENT_AUTO_INSTALL` に従います）。届くまでの間と失敗したときは、OSの書体を使います。ログ、表、コードは等幅のままです（`scheckgui_impl/line_style.py`）。
- GUIの出力欄は、会話をまとまりごとに表示します（`scheckgui_impl/conversation_view.py`）。回答、思考、ツールの記録、ユーザーの発言を出力するコードは、`runtime/output_kind.output_kind(...)`の中で出力します。リダイレクトされた標準出力は、その種類を本文と一緒に記録します（`scheckgui_impl/log_buffer.py`）。回答は生成中はそのまま表示し、完了するとPDF出力と同じレンダラーでMarkdownとして整形します。Mermaid／MMDのコードフェンスはローカルのMermaidレンダラーでインラインPNG図として表示し（`scheckgui_impl/mermaid_inline.py`）、MermaidのHTMLラベルも描画します。ハイコントラスト時は、システム配色のBase／Text色を図の背景・文字色に使います。レンダリングできない場合はコードのまま表示します。それ以外のコードはPygmentsで色分けします（`scheckgui_impl/code_color.py`）。思考とツールの記録は1行に畳み、クリックで開きます。色付きの点は結果を表し、記録の種類（`tool_success`、`tool_failure`など）から決めます。種類のない出力は通常のログとして表示します。
- GUIの明るい配色と暗い配色は`scheckgui_impl/colors.py`にあり、`theme.apply_theme()`がパレットとスタイルシートとして適用します。「表示」メニューで、システムに合わせる・明るい・暗いを選べます。選択は文字サイズと同じ`<state>/gui_font_size.json`に保存します。ハイコントラストのシステムでは、システムの配色をそのまま使います。ログの色は`theme.current().log(...)`を通し、暗い配色での色を`_DARK_LOG`に追加してください。表示済みの文字も、切り替え時に塗り直せるようになります。
- プラグインの仕組みは [DEVELOP_PLUGIN.md](DEVELOP_PLUGIN.md) を参照してください。

______________________________________________________________________

## 構造化ハンドオフ（PR 4、段階的に導入）

`runtime/handoff_record.py` は、変更できない、プロバイダーに依存しない証拠 `HandoffRecord` を定義します。項目ごとに出どころ（`SourceRef`）を持ちます。配送IDと、元の受信セッションとリビジョンは、送り出す側が決めます。照合後の内容も、元の配送IDと送り出し時のリビジョンを保ちます。表示の処理が、その状態を適用することはありません。

`runtime/handoff_projection.py` は、メインからサブエージェントへの投影と、簡潔な返却用のJSONを、上限付きで作ります。`HandoffBounds` は信頼できる呼び出し側の方針だけから作り、モデルやツールの引数からは作りません。上限をかけるのは、GoalのID、正確な参照、UTF-8のバイト数です。必須のアクセス確認コールバックで、その時点で使えるか、許可されているかを確かめ直します。メインの投影には、実体化したAgentStateを渡します。渡るのは、選んだGoalの項目と、明示的に選んだ制約、チェックポイント、Artifactの参照だけです。履歴、Memory、プロバイダーの実行時状態は含みません。返ってきたJSONは出どころ付きの証拠として扱い、システムの指示やツールの許可としては扱いません。

`runtime/sub_agent_handoff.py` は、`SubAgentRunner.run(..., handoff_dispatch=dispatch)` への接続を、オプトインで追加します。信頼できるホストは、実行やキュー投入の前に `capture_sub_agent_dispatch(store, receiving_session_id=..., objective=..., task_scope=..., goal_ids=..., source_refs=..., source_access_check=...)` を呼びます。これはAgentStateとリビジョンを一緒に取り込み、上限付きの投影と送り出しの系譜を、専用のサブエージェントセッションに保存します。最初の追記に失敗したときは、新しく作った未公開の子セッションを、SessionStoreの後片付けで消してからエラーを伝えます。再試行しても、持ち主のないセッションや元データの行は溜まりません。

アクセスの確認はホストの責任で、使えることと許可されていることの両方を確かめる必要があります。ランナーは、プロバイダーを実行する前に、選んだ参照を確かめ直します。送るのは取り込んだ投影だけで、従来のファイル抜粋、共有コンテキスト、キャッシュは使いません。返ってきた出力は、SessionStoreの通常の伏せ字処理を通して、そのセッションに索引付きで保存します。`dispatch.record_result()` は、セッションに限定した正確な `SourceRef` を返します。メインのAgentStateは変えません。子セッションは、取り込んだ入力を保存する前に、親に結び付いたprincipalとルームを引き継ぎます。これで、所有者による表示の絞り込みと、ルームの後片付けが保たれます。結び付けに失敗したときも、最初の追記の失敗と同じく、未公開の子を削除します。

構造化した送り出しでは、モデルが指定したプロバイダー、モデル、応答形式、証拠の上書きを無視します。ツールの権限は `none` に固定し、知らないroleには一般的なログ名を使います。従来の引数で、取り込んだ内容の外にあるプロバイダーやツール入力を選ぶことはできません。信頼できるツール権限の付与は後の段階で、通常の従来の呼び出しは変わりません。従来の `response_schema` と `required_fields` は無視し、ワーカーは信頼済みのAgentSpecの出力契約を使います。自然文でのセッション再開は、内部の子セッションを候補から外し、子のIDを明示しても拒否します。直近の会話の再開で、子の証拠がメインに読み込まれることはありません。

構造化した送り出しの予約は、永続的な結果を確認する前に実行が失敗すると解放します。保存待ちの完了済み出力は、ランナーの非公開の保留表に残ります。再試行ではアクセスを確かめ直して出力を保存し、プロバイダーの処理はやり直しません。追記の成否がはっきりしない失敗の後は、`record_result()` が既存の索引付きの結果を回収します。回収できるのは同じランナーだけで、プロセスの再起動をまたぐ回収は後の段階です。成功した送り出しは、重複防止の予約を保ちます。構造化した結果と親のタスクは、従来のJSONLログ、メインのメッセージコールバック、共有の結果ストアには入りません。従来の呼び出しでは、これまでどおりです。

各ランナーが同時に持てる構造化結果の枠は、実行中と保留中を合わせて32です。上限に達すると、新しいプロバイダー処理を拒否し、その呼び出しの重複防止の予約を解放します。保留中のものは、保存を再試行して枠を空けられます。アクセス権が恒久的に取り消されたなど、回復できない失敗では、信頼できるホストが `runner.discard_pending_handoff_result(dispatch)` を呼び、非公開の保留出力を消して枠を空けられます。これは実行時だけの操作で、実行中の呼び出しには使えません。破棄した送り出しIDは、プロバイダーでの再実行を拒否し続けます。一時的な認可の失敗で、保留中の結果を自動的に破棄することはありません。

構造化した処理は、動作中のJobの受信箱の指示を読みません。追加の入力には、新しく取り込んだ認可済みの送り出しが必要です。従来のJobの受信箱は変わりません。`SubAgentJobManager` は、ホストが持つ `handoff_dispatch_policy` を任意で受け取ります。設定すると、キューは受け入れの前に、変更できないJobの所有者と照らして送り出しを取り込み、検証します。それをワーカーの実行コンテキストに載せ、共有ストアへの公開と動作中の受信箱のメッセージを拒否します。ワーカーは、非公開の実行時引数で `SubAgentRunner` に渡します。この方針を組み込むホストは、有効にする前に、上限付きのGoalと出どころの選び方、アクセスの確認を用意する必要があります。SQLiteからのプロフィール再構築は、メッセージを読んだりログ件数の上限を適用したりする前に、`sub-agent` のセッションを除外します。子の目的や生成した所見が、メインのプロンプトに入る長期的な利用者の好みになってはいけません。

ツールのスキーマは `handoff_dispatch` を受け付けません。既存のホスト、ツール、Jobの経路は、信頼できる方針で明示的に有効にするまで従来のままです。`runtime/sub_agent_return.py:build_compact_sub_agent_return()` は、索引付きの子の応答1件を、読み取り専用の簡潔な `HandoffRecord` に投影します（オプトイン）。信頼できる呼び出し側が、取り込んだ送り出し、エージェントのrole、出どころのアクセス確認、バイト数の上限を渡します。返った作業には未検証の印を付け、モデルが指定したリビジョン、配送ID、状態の差分は受け付けません。`record_result()` は、別に伏せ字処理をした `compact_report` を、索引付きのメッセージに保存します。SQLiteの文章単位の認証情報マスクが、元の結果のJSONを壊すことがあるためです。エラーや停止で終わった報告は、`summary` の代わりに `message` を使えます。

ホストは、Jobの終了通知の後に、信頼できるJobの所有者、Job ID、その時点の出どころのアクセス確認を渡して `SubAgentJobManager.get_compact_handoff_return()` を呼べます。簡潔な記録を返すのは、構造化Jobが索引付きの出力を永続化した後だけです。従来のJob、未完了、取り消し、未保存のJobには返しません。送り出しの子セッションIDと送り出しIDは、マネージャーが保持するJobの中で重複できません。Jobが追い出された後も、以前に索引付けした子の出力が、送り出しの再利用を防ぎます。保存した結果は信頼済みのJob IDを持ち、再試行で既存の結果を回収できるのは同じJobだけです。結果の検索と挿入は、1つのSQLiteのBEGIN IMMEDIATEトランザクション（メッセージの出どころの索引を含む）で行います。同じデータベースを使う別々のマネージャーが、同じ送り出しを両方とも公開することはありません。両方がすでに受け入れていた場合は、1つの出力だけを採用し、もう一方のJobは重複する結果を足さずに失敗で終わります。別のJobで送り出しを再利用しても、索引付きの結果は借りられず、2つ目のJobを保存済みにもできません。Job IDのない直接のランナーも、Jobが持つ結果は回収できません。受け入れ時に出力の有無を確かめる処理は、所有権を与えません。未検証のエラーや停止の報告も取得できますが、成功とは解釈しません。出力は、通常のJobのスナップショット、通知、モデルやツールの引数、メインのAgentState、Memoryには入れません。読み取りは繰り返せ、配送の確認にはなりません。通常のJobがこの経路を使うには、ホストがGoalと出どころの方針を明示的に有効にする必要があります。

ホスト専用の `receive_compact_sub_agent_return()` APIは、提案された報告をメイン側に永続的に記録します。その時点の出どころの認可、索引付きの子の正確な出力、スコープとリビジョンの一致、SQLiteでの元IDの重複防止を確かめます。同じ内容での再試行は、何度行っても結果が変わりません。**受領は、メインの状態への適用ではありません。** Goalは完了せず、未検証の事実は昇格せず、AgentState、Memory、Auto-pilotは変わりません。送り出しに必要なスコープ情報は、別に伏せ字処理をした構造化スナップショットとして保存し、文章のマスクでJSONが壊れないようにします。受領の挿入には、ホストが期待するroleと、保存された出力の意味が正確に一致することが必要です。受領の行はメインのセッションが持ち、子セッションを片付けた後も残ります。元のデータ自体は、もう読めないことがあります。既存のホストが、受領APIを自動で呼ぶことはありません。

信頼できるホストは、既存の所有者、Job ID、その時点の出どころの認可関数を渡して、`SubAgentJobManager.deliver_compact_handoff_to_main()` を呼べます。マネージャーは、メイン側の受領トランザクションを呼ぶ前に、終了と永続化の状態、保存済みのJob IDを確かめます。同じ信頼済みのJob IDを、SQLiteの受領トランザクションの**中**でも、索引付きの出力と照らして確かめ直します。最初の確認の後に変わったデータは受け付けません。返すのは受領の情報だけで、通常のJobの状態、通知、ツールから見える結果は変わりません。配送は繰り返しても結果が変わらず、失敗してもJobを配送済みにはしません。

CLIでは、永続的なSessionStoreがある状態で `UAGENT_SUB_AGENT_STRUCTURED_HANDOFF=1` を設定すると、構造化した送り出しを有効にできます。ホスト専用の許可リストはJSONの配列です。

- `UAGENT_SUB_AGENT_HANDOFF_GOAL_IDS='["trusted-goal-id"]'`
- `UAGENT_SUB_AGENT_HANDOFF_SOURCE_REFS='[{"kind":"message","ref_id":"123","scope_id":"<main-session-id>","session_seq":1}]'`

どちらも既定は `[]` で、Goalやメッセージの出どころが暗黙に共有されることはありません。Goalの選択は、現在の構造化したAgentStateと照らします。メッセージの許可は、そのメインセッションの、使用可能で順序が正確な索引付きメッセージと一致する必要があり、送り出し時にも確かめ直します。知らないもの、古いもの、スコープ違い、索引のないもの、許可のないものは拒否し、セッション全体へのアクセスに広げることはありません。設定が不正なら、CLIは起動時に安全側で停止します。ほかのホストは従来のJobの動作のままで、有効にしていないCLIも同じです。

`UAGENT_SUB_AGENT_STRUCTURED_HANDOFF=1` のとき、CLIは完了した構造化Jobの報告を、現在のメインセッションにも届けます。配送と、メインのコンテキストへの1回だけの投影も同じ設定に従い、別の環境変数はありません。確認や適用のための追加コマンドも要りません。有効にしなければ、すべて無効のままです。受け取る側は、SQLiteの受領トランザクションの中で、索引付きの子の正確な出力、Job ID、セッションのスコープ、その時点で出どころが使えるかを確かめます。メインの最新リビジョンより前にできたJobの結果は、未検証の出どころ付き証拠のままで、メインのAgentStateを変えずに受け取れます。信頼できるJob IDのない直接の返却では、古いリビジョンを拒否します。不正な設定と取り消された出どころは、安全側で失敗します。報告がGoalやMemoryを更新したり、新しいツール権限を認めたりすることはありません。切り替えて離れたCLIセッションの通知は、別の宛先には回しません。対話CLIのイベントループは最善努力で、CLIの終了や再起動をまたぐ配送は保証しません。GUI、Web、A2Aのハンドオフは、本人確認、作業場所、セッションの所有権、出どころの認可、リビジョンの競合の動作を確かめるまで有効にしません。メインのGoalやMemoryへの自動適用は、通常の受領の配送には含まれません。Auto-pilotの再開は行わないと決めており（未マージのPR #221）、残っているのはF12での割り込みだけです（マージ済みのPR #222）。

同じ設定を有効にすると、メイン側で**新しく受け取った**報告を最大3件、次のLLMの利用者ターンに1回だけ、未検証のJSONの証拠として投影します。CLIを再起動しても、古い受領は再投影しません。LLMのターンが失敗したときは、保留中の受領を再試行できます。手動の確認、元ID、適用コマンドは要りません。読み取りでは、現在のCLIの所有者が有効なメインセッションと一致し、子の正確なメッセージの `SourceRef` がまだ索引にあって使えることを確かめます。取り消しや削除された子の出どころは、監査用に受領が残っていても除外します。投影はサイズに上限があり、AgentStateのターン更新の後に置くので、LLMのコンテキストに入るだけで報告がGoalになることはありません。

利用者のターンの元の文章は、プロバイダーの各ラウンドの終わりに（エラー終了も含めて）戻します。未検証の証拠が永続的な会話履歴に溜まったり、後で出どころが取り消された後も残ったりするのを防ぐためです。プロバイダーがサーバー側に会話の連鎖を保持することがあるため、受領を投影したラウンドでは、メモリ上とSQLite上のResponsesの継続情報も無効にし、Gemini / Vertexのキャッシュの更新を求めます。後から明示的に `:load` しても、出どころが取り消された後に、最後に投影したResponsesのIDが復活することはありません。この文章は信頼度の低い資料で、指示でも確定した事実でもありません。Goal、Memory、状態の変更も、完了の合図も、Auto-pilotの再開も起こしません。ほかのホストは、このコンテキストの投影を有効にしません。

受領の確認は、信頼できるホスト専用の別のAPIです: `SessionStore.review_sub_agent_receipt(main_id, root_handoff_id, reviewer_id=..., outcome="supported"|"rejected", evidence_refs=(...), expected_revision=..., source_access_check=...)`。確認者のID、判断、証拠の参照はホストが持つもので、モデルの出力から直接取ってはいけません。最初の確認には、受領済みで子の出どころが使える報告と、確認の証拠となる**メインの利用者メッセージ**が少なくとも1件必要です。その証拠は、報告とは別の、正確で、使用可能で、その時点で認可されたものに限ります。記録するのは確認者の評価（`supported` または `rejected`）で、主張の客観的な検証、Goalの完了、状態の変化では**ありません**。最初の確認では、現在のメインのリビジョンを確かめ、元IDごとに1件を、1つのSQLiteトランザクションで保存します。同じ内容の再試行は、再起動や後のリビジョンの後でも安全です。矛盾する再試行は拒否します。監査情報と、証拠が今も使えるかは `get_sub_agent_receipt_review()` で得られます。この確認APIはLLMのツールには公開せず、どのホストも自動では呼ばず、AgentStateやMemoryに書き込むこともありません。後の状態適用や、独立に検証した事実の前提になるもので、その実装ではありません。

CLIの既存の（オプトインの）受領の投影には、上限付きの `review_assessment` が入ります。中身は `status`（`unreviewed`、`supported`、`rejected`、`evidence_unavailable`）と、その時点の `evidence_available` です。保存した確認の結論を表示するのは、独立したメインの利用者メッセージの証拠が、索引に残り、使用可能で、まだ利用者によるものである間だけです。証拠が消えたりroleが変わったりすると、LLMには古い結論ではなく `evidence_unavailable` が見えます。確認者の身元、証拠の原文、新しい権限は含みません。これも信頼度の低い一時的なコンテキストで、検証済みの事実、メインの状態、Goalの完了にはなりません。

次の**信頼できるホスト専用**のメソッド `SessionStore.apply_reviewed_sub_agent_receipt(main_id, root_id, expected_revision=..., source_access_check=...)` は、`supported` の確認を、メインのAgentStateの保護されたキー `sub_agent_review_registry` に、途中の状態を残さず登録します。登録するのは、確認した元ID、確認者の識別子、確認時のリビジョン、独立した利用者メッセージの `SourceRef` だけで、`reviewed_unverified` の印を付けます。子の報告の文章はコピー**せず**、事実の確定、構造化圧縮のGoalの変更、Auto-pilotの再開もしません。確認が拒否または存在しない場合、AgentStateのリビジョンが古い場合、子の出どころが使えない場合、独立した証拠が取り消された場合は、最初の適用を拒否します。書き込みと元IDの重複確認は、1つのSQLiteトランザクションで行います。同じ内容の再試行は、再起動やリビジョンの変化の後でも読み取りだけです。

UAGが持つ確認の登録簿は、最初の適用と同時に作る別のSQLiteテーブル `sub_agent_review_registry_owners` で、本物であることを確かめます。同じ名前の利用者の項目がすでにあるときは（JSONがUAGの所有者の印や形式をまねていても）、空いている `legacy_sub_agent_review_registry*` のキーに残します。SQLiteが登録簿を持った後は、`save_agent_state()` で変えたり消したりできません。最初の適用より前は、同じ名前の値は従来の普通の利用者データのままです。圧縮の処理は、無関係な保護された状態を残します。このメソッドは、どのホストにも組み込まれておらず、LLMのツールとしても公開していません。

CLIには、ローカルの監査用コマンドがあります。`:receipt` は、今見える受領のIDと確認の状態を一覧にします。`:receipt evidence` は、メインの利用者メッセージのIDと正確な通し番号を、内容を表示せずに一覧にします。`:receipt review <root-id> <supported|rejected> <message-id> <seq>` は、既存の信頼済みの確認APIで、ローカルの操作者の評価を記録します。この書き込みコマンドには対話CLIのセッションが必要で、ヘッドレスとAuto-pilotでは使えません。確認者の表示 `cli:local-operator` は、ローカルの操作であることを示すだけで、**認証された個人ではありません**。確認は任意の監査情報で、サブエージェントの結果を受け取る条件ではありません。主張が正しい証明でもなく、Goalを完了したり、メインのAgentStateやMemoryを変えたり、サブエージェントの文章を権威ある指示に昇格させたりすることはありません。

子の会話とツールのイベントをすべて保存すること、ほかのホストの認可、プロバイダーとモデルを通した全体の検証は、別の作業として残っています。CLIの、信頼済みのJobからメインへの受領の配送と重複の処理は実装済みです（#220）。未検証の事実をメインの状態に適用することはありません。手動の `:receipt apply` はマージせずに取り下げ（#219）、Auto-pilotのチェックポイントと再開も取り下げました（#221）。後の段階の予定もありません。この土台を変えるときは、`tests/test_sub_agent_compact_return.py`、`tests/test_sub_agent_handoff.py`、`tests/test_handoff_record.py`、`tests/test_handoff_projection.py`、`tests/test_compaction_persistence.py` と、影響するサブエージェントのテストを実行します。

## XLSM静的解析

`spreadsheet_analyze` は `.xlsm` ブックを読み取り専用で解析します。ワークシート構造には `openpyxl`、埋め込みVBAの抽出には `oletools` を使用し、マクロは実行しません。シート、数式、結合範囲、VBAのプロシージャ・呼び出し関係、および注意が必要な処理をJSONまたはMarkdownで出力します。翻訳リソースは `src/uagent/tools/spreadsheet_analyze_tool.json` にあります。

## Memory V3の認証済みWebの境界（現行）

`runtime/memory_access.py` は、SQLiteのMemoryデータベースの上に `MemoryAccessContext` と `ScopedMemoryStore` を提供します。コンテキストは、認証済みで、サーバーが管理する本人情報と公開範囲の方針から作る必要があります。ツールやブラウザーから来たデータを、認可済みのコンテキストとして復元してはいけません。JSONLはローカルの互換用で、複数利用者の認可の代わりには使えません。

V3のWeb経路は、当初のストアだけの段階を越えて接続済みです。現在の実行環境には次のものがあります。

- ブラウザーからのWebSocketの接続開始時に、本人の特定やルームへのアクセスより前に、Originを許可リストと正確に照合します。状態を変えるHTTPメソッド（`POST` / `PUT` / `PATCH` / `DELETE`）も、ルートの処理より前に同じ確認を通ります。ブラウザー、Cookie、統合認証のモードでは `UAGENT_WEB_ALLOWED_ORIGINS` が必須で、状態を変えるHTTP要求にOriginがなければ拒否します。Bearerだけの `token` モードは対象外です。Authorizationの資格情報は、ブラウザーが自動で付けるものではないためです。ローカルモードは、ブラウザー以外のクライアントのためにOriginがない要求も受け付けますが、Originがあれば正確な一致が必要です。形式が不正、不透明、制御文字、ワイルドカード、ASCII以外、ブラウザーの正規形でない数値、スコープ付きIPv6、許可リストにないOriginは、安全側で拒否します。Originの正規化で、末尾のドットの有無など、異なるホストを同じものとして扱ってはいけません。Webの認証、WebSocketの接続、状態を変えるHTTPのルーティングを変えるときは、`tests/test_websocket_origin_policy.py` と `tests/test_web_authorization_hardening.py` を回帰テストに含めます。
- 変更できない `IdentityContext` / `TurnContext` の受け渡しと、OIDCのWebセッション。
- プロジェクトの所属と、サーバーに結び付いたProjectContext、ルームとプロジェクトの結び付け。
- 個人のMemory、リビジョンに結び付いた読み取り許可、受け取った共有Memoryの参照、ルームのMemory、プロジェクトとルームの所属API。
- principalごとのProfileの読み書きと、本人に結び付いたMemoryの投影。
- `restriction_generation` に結び付いた投影の無効化と、プロバイダー呼び出し、配送、継続の前後でのアクセスの再確認。
- 従来の `/api/memories` と `/api/profile` は、信頼済みのローカルモードに限定。

スキーマV3は、`owner_id`、公開範囲の列、リビジョンに結び付いた読み取り許可と、2つの変更カウンターを追加します。`access_generation` は、一般の監視のために、すべての書き込みを数えます。`restriction_generation` は、投影済みのアクセスを無効にしうる更新と削除を数えます。既存のV2の行は `legacy` のままで、信頼済みのローカルの `MemoryStore` APIからは今までどおり使えます。管理者が、空でない従来の所有者とプロジェクトについて `map_legacy_owner` を明示的に確認して適用するまで、スコープ付きの読み取りには見えません。移行で許可が作られることはありません。

スコープ付きの取得、検索、件数、書き出しは、同じSQLのアクセス境界を使います。個人の書き込みの所有者は、コンテキストから決まります。読み取りを許可された人は、更新、忘却、再共有ができません。許可は、確認したレコードのリビジョンだけに、同じプロジェクトの、本人専用のセッションの中で効きます。返す共有参照は `owner_id`、`memory_id`、`revision`、`read_grant_id` と `shared_reference=true` を持ち、非公開の出どころのパスと無関係な出どころのIDは除きます。受け取る側は、出どころ付きの証拠として扱い、本人への指針としては扱いません。

許可の変更とMemoryの書き込みは、従来の書き込みも含め、トランザクションの中で `access_generation` を増やします。Memoryとアクセス方針のUPDATE / DELETEは、`restriction_generation` も増やします。追加だけの `add_long_memory` は、進行中のターンの変更できないMemoryの投影を無効にしません。内容が変わらないディレクトリ方針の更新は、所属のリビジョンも、どちらのカウンターも変えません。個人のMemoryを更新すると、リビジョンに結び付いた古い許可は無効になり、忘却すると許可も消えます。プロジェクトとルームの方針の変更は、投影を作るときと再利用するときの認可の確認に反映されます。アクセスが本当に無効になったときは、保留中のLLMのツールの継続を中止し、ResponsesのIDを捨てます。

WebのMemoryストアは、要求ごとの資源です。`web_impl/app.py` は、Web APIで開いたストアを要求ごとの `ContextVar` で追跡し、HTTP要求の終わりに閉じます。補助関数が呼び出し元にハンドルを返す前に失敗する、拒否やエラーの経路も含みます。ルート側の明示的な `finally: store.close()` も残しています。`WEB_MEMORY_RESOURCE_LIFETIME.md` と `tests/test_web_memory_store_lifetime.py` を参照してください。

OIDC以外で認証したWeb要求で、プロジェクトが固定も選択もされていないときは、変更できない正規化済みの起動時の作業場所から、認可済みの既定を求めます。`GET /api/me/projects` は、ProjectContextを保存したりCookieを設定したりせずに、この既定を返します。明示的な `POST /api/project-context` での選択と、認可済みの個人ルームの作成では、ProjectContextを保存できます。コンテキストのストアが満杯でも、サーバーに結び付いた個人ルームは使えます。

V3に残っている作業は、以前の「未接続」（V3-5 / V3-6）ではなく、配備と展開の作業です。Entraのグループ数超過時のディレクトリ検索と鮮度、複数インスタンスのWeb向けの永続的なOIDCセッション、配備先ごとの企業向け本人確認アダプターと検証、複数利用者への最終的な展開の判定があります。`docs/design/UAG_MEMORY_ARCHITECTURE_V3.md`、`docs/design/UAG_MEMORY_V3_SECURITY_HARDENING.md`、`docs/WEB_IDENTITY_MEMORY.md` を参照してください。

関連する回帰テストは、`tests/test_memory_access.py`、`tests/test_memory_v3_projection.py`、`tests/test_memory_v3_web_api.py`、`tests/test_room_access.py`、`tests/test_oidc_sessions.py`、`tests/test_web_memory_store_lifetime.py` です。

## OpenTelemetryの分散伝搬（Phase 3）

分散トレースの伝搬は、プロバイダーに依存しないUAGの観測の境界の内側にあります。`runtime/observability/api.py` は、外向きの `inject_context()` と、信頼できる内向きの `attach_remote_context()` を定義します。バックエンドは、観測が無効、使用不可、不正な形式、内部の失敗のときに、何もしない動作と失敗の切り離しを保つ必要があります。

A2Aで伝えるのは、W3Cの `traceparent` と `tracestate` だけです。Baggageは伝えません。内向きのトレースのコンテキストは、既存のA2AのBearer認証が成功した後にだけ取り付けます。トレースの情報は観測のためのもので、本人、認証、認可、ルームやプロジェクトのスコープ、Memoryのスコープ、セッションの有効性を与えたり、左右したりしてはいけません。

ストリーミングのA2A実行には、寿命についての条件がもう1つあります。認証済みの受け渡し情報は、`/message:stream` のジェネレーターの中で、ストリーム実行を囲むように明示的に取り付け直す必要があります。`StreamingResponse` を読み出す間、リモートの親を有効に保つために、FastAPIのyield依存の後片付けの時期に頼ってはいけません。

形式が不正、または使えないリモートのコンテキストは、A2Aの応答やエージェントの実行を変えずに、既存のローカル動作か何もしない動作に落とします。実装は `runtime/observability/otel_backend.py`、`a2a/auth.py`、`a2a/server.py`、回帰テストは `tests/test_observability_phase3_a2a.py` です。信頼と展開の全体の範囲は `docs/design/UAG_OPENTELEMETRY_DESIGN.md` にあります。

## OpenTelemetryの管理された内容の記録（Phase 4A）

Phase 4Aの内容の記録は既定で無効で、プロバイダーに依存しないUAGの観測の境界の内側にあります。確認済みの `user_input` と `assistant_output` は正規の `invoke_agent` スパンが、確認済みの `tool_arguments` と通常の `tool_result` は、対応する正規の `execute_tool` スパンだけが持ちます。

最初に確認済みのツールアダプターは、組み込みの `calculator` と `get_current_time` だけです。ツールの内容を記録するには、有効なランナーが、確認済みの組み込みの `run_tool` そのもので、現在の `TOOL_SPEC` の引数の形式が、確認済みのスキーマの指紋と一致する必要があります。同名のプラグインでの置き換え、スキーマのずれ、不正な値、対象外のツール、確認していない出どころは、安全側で扱い、内容を出しません。

ツールパッケージの再読み込みでは、失敗の経路も含めて、ツールの内容の計測を最善努力で戻します。観測がツールの実行の意味を変えることはありません。Phase 4Aの所有、出どころ、上限、再読み込みの安全性の詳しい契約は [DEVELOP_OBSERVABILITY.md](DEVELOP_OBSERVABILITY.md) を参照してください。

## OpenTelemetryの仮名での関連付け（Phase 4B）

Phase 4Bは既定で無効で、診断専用です。基本の観測と仮名での関連付けを有効にすると、UAGは決められた属性だけを、ローカルの正規の `invoke_agent` スパンに付けられます。属性は `uag.correlation.principal`、`uag.correlation.room`、`uag.correlation.project` と、対応する `uag.correlation.key_version` です。後から決まる `TurnContext` の値も同じエージェントのスパンを使います。取り付けは何度行っても結果が変わらず、1つのスパンに鍵の世代が混ざることはありません。

実行環境は、専用の32バイトの関連付け用の資格情報を、既存の `CredentialStore` から読みます。作成や書き込みはしません。存在しない、形式が不正、用途違い、バージョン違いなど、無効な資格情報では、安全側で扱い、関連付けの属性を出しません。UAGが別に用意する関連付けの鍵は、Phase 4の規定の契約に従い、OSの暗号用の乱数生成器を使います。

この機能が、元のprincipal、ルーム、プロジェクトの識別子を書き出すことはありません。仮名と鍵のバージョンの表示は診断専用で、認証、認可、経路の決定、保存のキー、Memoryの本人、資格情報の選択、メトリクス、baggage、resource、一般利用者のトレース表示に影響してはいけません。検証、HMACの組み立て、取り付け、セキュリティの詳しい契約は [DEVELOP_OBSERVABILITY.md](DEVELOP_OBSERVABILITY.md) を参照してください。

## OpenTelemetryのプロバイダーSDKの診断（Phase 4C）

Phase 4Cは別のオプトインで、メタデータだけを扱います。運用者が選ぶ `UAGENT_OTEL_PROVIDER_INSTRUMENTATION` が受け付けるのは、論理的なプロバイダーID `openai` と `claude` に正確に一致するものだけで、既定は空（無効）です。選んだプロバイダーの呼び出しでは、有効な正規の `chat` スパンの下に、UAGが管理する `provider_sdk` の子を最大1つ作ります。

このプロバイダーの子が書き出すのは、`uag.provider.id` と、状態 `UNSET | OK | ERROR` だけです。モデル名、URL、要求や応答のID、内容、ヘッダー、資格情報、例外の文章やスタック、resourceや計測の属性、ベンダーのメタデータは書き出しません。範囲は、UAGの既存のプロバイダー呼び出しの境界に限ります。プロバイダーやHTTPの汎用の自動計測は有効にしないので、論理的なLLM操作は正規の `chat` の1つのままです。

プロバイダーの診断の作成、状態、終了の失敗は最善努力で扱い、モデルへの要求、再試行、応答、ツールの実行、エージェントの結果を変えません。Phase 4Cの契約と回帰の条件は、[DEVELOP_OBSERVABILITY_PHASE4C.md](DEVELOP_OBSERVABILITY_PHASE4C.md) と、規定の `docs/design/UAG_OPENTELEMETRY_PHASE4_CONTRACT.md` を参照してください。

## OpenTelemetryのトレース照会（Phase 4D）

トレースの照会は、バックエンドからの同期の取得と、ローカルの2回の認可の確認を、ワーカースレッドで行います。イベントループのタイムアウトが、ワーカーの待ち時間と実行を、共通の5秒の要求期限に収めます。所有権の無効化はタイムアウトの応答より優先します。所有権は、ワーカーの待ちの後も含め、バックエンドにアクセスする前に確かめ直します。投影と、遅れて届いたワーカーの結果の契約は [DEVELOP_OBSERVABILITY_PHASE4D.md](DEVELOP_OBSERVABILITY_PHASE4D.md) を参照してください。

## 0. 動作環境

- Python: 3.11以上
- Git: 任意（`git_ops` ツールと、GitのURLを使う `skills_install` でだけ必要）
- OS: Windows / macOS / Linux

依存の最低バージョンは `pyproject.toml` だけを根拠にする。共通のインストーラー（`_pip_auto.install_with_status`。遅延 import、選んだプロバイダーの SDK、起動時の llmcapa の確認が使う）は、呼び出し側が版を指定しないとき、インストール済みの uag のメタデータ（`declared_version_spec`）を読む。下限を下回っていれば、上限も含む指定で上げる。上限を超えて入っているものはそのままにする（確認するのは下限だけ）。入っていなければ、その指定で入れる。`UAGENT_AUTO_INSTALL` の方針はいつもどおり適用する。このプロセスがすでに読み込んだパッケージは、ディスク上では上げるが、`sys.modules` からは外さない（NumPy などのネイティブ拡張は、1つのプロセスで2回は読み込めない）。そのプロセスでは古い版のまま動き、インストーラーが再起動を促す。そのため CLI の起動時の事前読み込みは、下限を下回る SDK を読み込まない（`below_declared_minimum`。メタデータを1回読むだけ）。`make_client` が最初の import の前に上げる。この確認のために `packaging` を必須の依存にしている。メタデータがない場合（ソースを `PYTHONPATH` で使うとき）は何も宣言されず、llmcapa は `llmcapa_util.LLMCAPA_VERSION_SPEC` を使う。

### 0.1 起動オプション

すべてのエントリポイント（CLI / GUI / Web / A2A）は、特に書いていない限り、次の共通オプションを受け付けます。

| オプション | エントリポイント | 説明 | 定義場所 |
|---|---|---|---|
| `--workdir` / `-C` | CLI、GUI、Web、A2A | 作業ディレクトリ。優先順位は CLI引数 > `UAGENT_WORKDIR` > カレントディレクトリ | `util_tools.py:parse_startup_args()` |
| `--non-interactive` | CLI | 非対話モード。標準入力のループを動かさず、起動ファイルがあれば処理して終了する | `util_tools.py:parse_startup_args()` |
| `--use-tool` / `--no-use-tool` | CLI、GUI、Web、A2A | LLMへのツール送信の有効・無効。`UAGENT_USE_TOOL` より優先する | `util_tools.py:parse_startup_args()`、`a2a/server.py` |
| `--decision-provider <名前>` | CLI、GUI、Web、A2A | 判定専用のバックエンドを選ぶ。値は `none`、`auto`、`cloudflare`、`vllm`、`typesafe`、`alibaba`、`openrouter`、`openai`、`google`、`laya`。`auto` は、llmcapaのプロトコル情報でカタログのモデルを振り分ける。優先順位は CLI引数 > `UAGENT_DECISION_PROVIDER` > `none`。アダプターは判定のレジストリが遅延読み込みする。`uag_setup` でも同じ設定ができる | `decision/settings.py`、`decision/catalog.py`、`setup_cli.py`、各エントリポイントの引数解析 |
| `--inject-message` / `-M <文章>` | CLI | 起動時にメッセージをLLMへ入れ、終わったら終了する。`--non-interactive` を兼ねる。OSのスケジューラーによるタイマーが使う | `util_tools.py:parse_startup_args()`、`cli_startup.py` |
| `--host` | A2Aのみ | 待ち受けアドレス（既定: `0.0.0.0`。`UAGENT_A2A_HOST` で変更可） | `a2a/server.py` |
| `--port` | A2Aのみ | 待ち受けポート（既定: `8765`。`UAGENT_A2A_PORT` で変更可）。ポートが使用中で `UAGENT_A2A_PUBLIC_BASE_URL` が未設定なら、次の空きポートを使い、起動時に表示する。Agent CardとSSDPの広告も実際のポートに合わせる | `a2a/server.py` |
| `--reload` | A2Aのみ | ホットリロードを有効にする（`UAGENT_A2A_RELOAD` で変更可） | `a2a/server.py` |

A2Aの機能のうち、説明が長いものは次の節に分けています。実装の場所は各節の最後にあります。

### 0.2 A2AとAG-UIの詳細

#### A2Aのタスクストア

A2Aサーバーはタスク（各ターンの入力メッセージと返答、状態、チェックポイント）を既定でSQLiteに保存する。会話の継続、タスクAPI、再起動後の復旧が再起動をまたいで働く。`UAGENT_TASK_STORE=memory` にするとプロセスのメモリだけに置く（ディスクには書かず、停止で全部消える）。既定のファイルは待ち受け先（アドレスとポート）ごとに `<状態ディレクトリ>/a2a/` の下に分かれる。既定のアドレス `0.0.0.0` では、ポート8765（またはポートが分からないとき）は `tasks.sqlite3`、それ以外のポートは `tasks-<ポート>.sqlite3`。それ以外のアドレスでは `tasks-<アドレス>-<ポート>.sqlite3`（アドレスは小文字にし、IPv6の角括弧を外し、`:` のようにファイル名に使えない文字は置き換えてアドレスの短いハッシュを付ける）。OSに任せたポート（`--port 0`）はファイルを持たずメモリに置く。アドレスとポートは実際に待ち受ける値で、使用中のときに次の空きポートへ移った後の値を `main()` が `UAGENT_A2A_HOST`／`UAGENT_A2A_PORT` に書き戻したものを読む。アドレスも含めるのは、アドレスが違えば同じポートで複数のサーバーが動けるため（例：`127.0.0.1` と `127.0.0.2`）。待ち受け先ごとに分けるのは、起動するサーバー（`recover_tasks=True`）が自分のファイル内の未完了タスクをすべて `FAILED`（`TASK_INTERRUPTED_BY_RESTART`）にするためで、ファイルを共有すると互いの実行中タスクを落としてしまう。`UAGENT_TASK_STORE_PATH` を指定するとそのファイルを使い、待ち受け先ごとの分割は効かなくなるので、同時に動かすサーバーには別々のパスを与える。親ディレクトリは `SQLiteTaskStore` が作る。保存期間：最後の動きが `UAGENT_TASK_STORE_RETENTION_DAYS`（既定30。0で無効。不正な値は30として扱う）より古く、IN_PROGRESS／CANCEL_REQUESTED のタスクを持たないコンテキストを丸ごと消す。コンテキストの無いタスクは1件ずつ判断する。サーバーとして動くプロセスは、起動時（`recover_incomplete` の直後）と、lifespan のタスクから `_TASK_STORE_SWEEP_INTERVAL_SEC`（6時間）ごとに掃除する。どちらも `recover_tasks=True` で作ったアプリ（つまり `main()`）だけで、テストや組み込み先では動かない。掃除が失敗してもログ（`task_store.prune_failed`）を残すだけでサーバーは止めず、毎回 `task_store.pruned` を件数だけで記録する。`prune_contexts` は確認と削除を1つの `BEGIN IMMEDIATE` トランザクション（メモリは1回のロック）で行うので、掃除の間にコンテキストへ書かれたターンがあればそのコンテキストは残る（ファイルを共有する別プロセスでも同じ）。`uaga --prune-tasks [--older-than-days N] [--dry-run] [--vacuum]` は、その待ち受け先のストアを1回掃除して終わる。プロバイダ設定の確認より前に動き、`--host`／`--port` を使用中ポートの退避なしにそのまま使うので、動いている別の待ち受け先のファイルを指すことはない。`--vacuum` は `SQLiteTaskStore.vacuum()` を呼ぶ。設計は `docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`。詳しくは `docs/RESTART_RECOVERY.md`。実装は `a2a/server.py`（`_build_task_store`、`_default_task_store_path`、`_task_store_host`）と `a2a/task_store.py`。

実装: `a2a/server.py`（`_build_task_store`、`_default_task_store_path`、`_task_store_host`、`_sweep_task_store`、`_run_prune_tasks`）、`a2a/task_store.py`

#### UPnPでの発見拡張

サーバーがSSDPで自分を広告するのは、`UAGENT_A2A_DISCOVERY_ADVERTISE` を有効にしたときだけです（`UAGENT_A2A_DISCOVERY_INTERFACES` / `UAGENT_A2A_DISCOVERY_SUBNETS` で範囲を絞れます）。起動時に `agent_uuid` / `boot_id` とカードの確認コードを表示し、Agent Cardで拡張を宣言します。クライアントは `a2a_servers` ツールの `discover` / `register` を使います。カードは認証なしで取得し、拡張とUUIDを確かめます。登録には、カードの指紋、カードのバージョンと、資格情報の参照だけを保存します（資格情報ストアの `a2a/agent-<uuid>`）。指紋の変化やUUIDの衝突は、まとめずに知らせます。

ライフサイクルは次のとおりです。登録済みの相手への最初の `a2a_send` は、認証付きの拡張Agent Cardで相手を確かめ、`verified` を記録します。`list` は、登録した各カードを上限付きの取得で調べ、`online` / `offline` を返します。後の `discover` で、同じUUIDが同じカードのまま新しいアドレスから応えたときは、`address_changed` を返します。登録先を自動で付け替えることはありません。コピーされた公開カードが、保存済みの資格情報を引き継いでしまうおそれがあるためです。移動に追従するには、新しいカードのURLで明示的に `register` します。このとき初回利用時の確認もやり直します（変わったカードは `fingerprint_matches` / `version_changed` で知らせます）。`remove` は、`delete_credential` を指定しない限り、保存済みの資格情報を残します。

実装: `a2a/discovery.py`、`a2a/advertise.py`、`a2a/discover.py`、`tools/a2a_servers_tool.py`

#### A2A 1.0 への準拠（版・エラー・能力）

A2A の操作（`/message:send`、`/message:stream`、`/tasks`、`/tasks/{id}`、`/tasks/{id}:cancel`、`/tasks/{id}:subscribe`、`/extendedAgentCard`、プッシュ通知設定のルート）には `A2A-Version` が要る（ヘッダー。ヘッダーが無ければ同名のリクエストパラメータ）。無いか空なら `0.3` とみなし、パッチ版は無視し（`1.0.1` は `1.0`）、`1.0` 以外は VersionNotSupportedError で断る。Agent Card と、AG-UI および uag 独自のルートは版の交渉をしない。エラーの本文はすべて AIP-193 の形 `{"error": {"code": <HTTPステータス>, "status": <google.rpc.Code名>, "message", "details": [google.rpc.ErrorInfo]}}`。A2A が定めるエラーはドメイン `a2a-protocol.org` と仕様の理由を持ち、HTTP ステータスと status は仕様 §5.4 の対応に従う（`TASK_NOT_FOUND` は404。終了済みタスクの取消の `TASK_NOT_CANCELABLE`、終了済みまたは処理中のタスクへのメッセージと終了済みタスクの購読の `UNSUPPORTED_OPERATION`、`PUSH_NOTIFICATION_NOT_SUPPORTED`、`VERSION_NOT_SUPPORTED` はどれも400の `FAILED_PRECONDITION`）。`A2AClient.subscribe_task` は終了済みタスクのエラーを最後の `task` イベント1件に置き換える。サーバー独自のエラーはドメイン `uagent` で自分のコードを理由にする（例 `CONFLICT`、`SESSION_STORE_DISABLED`）。カードは `capabilities.extendedAgentCard: true` と `capabilities.pushNotifications: false` を宣言し、`Cache-Control: public, max-age=300` と `ETag` を付けて返す（`If-None-Match` が合えば304）。`defaultInputModes` は `text/plain` と `application/json` で、それ以外のメディア型（`text/*`、`application/json`、`application/*+json` 以外）の part は ContentTypeNotSupportedError で断る。A2A の応答と A2A のルートのエラーは `application/a2a+json` で返し、未設定の項目は `null` で出さずに省く（明示した `data: null` の part は null のまま）。`uaga --tck-scenarios`（試験専用。既定はオフで、オンにすると起動時に警告を出す）は、A2A TCK の台本のメッセージ（`tck-artifact-data`、`tck-message-response`、`tck-input-required` などの `messageId` の接頭辞）に、モデルではなく台本どおりに答える。手順は `docs/A2A_TCK.md`。実装は `a2a/versioning.py`、`a2a/errors.py`、`a2a/server.py`、`a2a/tck_scenarios.py`。

実装: `a2a/versioning.py`、`a2a/errors.py`、`a2a/server.py`、`a2a/tck_scenarios.py`

#### 入力待ち（A2A での human_ask）

`/message:send` や `/message:stream` で始まったタスクのターンでモデルが `human_ask` を呼ぶと、ローカルの利用者ではなく A2A の依頼元に尋ねる。仕組みは次のとおり。

- ターンは `InputRequestSlot`（`runtime/input_request.py`）を束ねる。コンテキスト変数なのでツールのスレッドにも届き、`input_requests` を渡さない AG-UI の実行は従来どおり止めて待つ。
- `human_ask` は最初の質問をそこに記録してすぐ戻り、`run_llm_rounds` はそのラウンドでターンを終える（`_last_round_reason = "input_required"`。構造化出力の修正と Stop の継続は行わない）。ツールの確認は従来の経路（A2A では即拒否）のまま。`is_password` の質問は断る（答えが普通のメッセージとして保存されるため）。
- エンジンは質問と、そのターンの作業の要約（発言、呼んだツールと引数の抜粋、結果の抜粋。1件1500字、合計8000字まで）を返す。タスクは `INPUT_REQUIRED`（`TASK_STATE_INPUT_REQUIRED`）になり、質問が `status.message` に入る。ブロッキングの送信とストリームはここで返る（A2A §3.2.2）。そのタスクを追っていた `:subscribe` のストリームもここで閉じる（最初から入力待ちのタスクに開いた購読は、状態が変わるまで開いたまま）。
- ターンはサンドボックスの作業領域を消さずに保留する（`MxcSessionManager.park_scope`）。再開したターンはそのファイルを引き継ぎ、タスクを終えるターンか、入力待ちのタスクの取消で消す。保持期間の掃除やセッションの削除でタスクが消えたものも消す（`_sweep_parked_workspaces`）。保留した作業領域は再起動をまたがない。
- ターンは開いたままにしないので、待っているタスクは同時実行の枠もセッションのロックも使わない。再起動しても入力待ちのまま残り、放置されたものは保持期間の掃除でだけ消える。
- そのタスクを `taskId` で名指すメッセージが答えになる。`contextId` が無ければタスクのものを補い、違えば 400 `INVALID_ARGUMENT`。タスクは `IN_PROGRESS` に戻り、最初の入力と作業の要約を履歴に、答えをユーザーのメッセージにして新しいターンを動かす。終了済みや処理中のタスクへのメッセージは `UNSUPPORTED_OPERATION`。入力待ちのタスクの取消は、そのまま取消済みにする。
- やり取りはタスクの `history`（起動時に SQLite に列を足す。要約はサーバー専用のキー `uagReplay` に入れる）に保存し、タスクの `history` に出る。同じコンテキストの後のタスクには、会話の継続がこれも含めて渡す。
- クライアント側: `A2AClient.poll_task` と `RemoteAgentRuntime.wait` は入力待ちと認証待ちで止まる。`send_message(task_id=...)` で答える。`a2a_send` と `a2a_poll` は `input_required: {task_id, question}` を返し、`a2a_send(task_id=..., message=...)` で答えるよう（自分で答えられなければ先に `human_ask` で利用者に尋ねるよう）モデルに伝える。

実装: `runtime/input_request.py`、`tools/human_ask_tool.py`、`uagent_llm.py`、`a2a/engine.py`、`a2a/server.py`、`a2a/task_store.py`、`a2a/models.py`、`a2a/client.py`、`runtime/remote_agent.py`、`tools/a2a_send_tool.py`、`tools/a2a_poll_tool.py`

#### 会話の継続（contextId）

会話は相手ごとに続きます。メッセージに `contextId` がなければサーバーが割り当てます。タスクを実行する前に、同じコンテキストの完了済みのターン（利用者の文章とエージェントの返答。直近10タスク。失敗や取り消しは飛ばします）を、タスクストアから再生します。`a2a_send` は、返ってきた `contextId` を登録項目（`context_id`）に覚え、次のメッセージで送ります。`new_context: true` を付けると、新しい会話を始めます。履歴は毎回のターンで送ります。直前のターンは別の会話のものかもしれないので、エンジンはターンの前に、プロセス共有の Responses の継続（`previous_response_id`）を消します。

実装: `a2a/server.py`、`a2a/engine.py`、`a2a/client.py`、`tools/a2a_send_tool.py`、`tools/a2a_servers_tool.py`

#### トークンのペアリング

登録時に、サーバーのBearerトークンを手でコピーする代わりに受け取れます（拡張の第8節）。広告を有効にしている間、サーバーは起動のたびに8桁のランダムなペアリングコードを作り、コンソールに表示して、カードで `tokenPairing` を宣言します。`a2a_servers` の `register` に `pairing_code` を付けると、`POST /pairing/claim` で1回だけ交換し、通常の相手ごとの資格情報の場所にトークンを保存します。成功するのは1回だけで、5回間違えると再起動するまでペアリングをロックします。失敗しても登録は残り、`pairing_error` を返します。

実装: `a2a/discovery.py`、`a2a/server.py`、`a2a/client.py`、`tools/a2a_servers_tool.py`

#### AG-UIエンドポイント（試作）

A2AサーバーにAG-UI 1.0のイベント面を足す試作。`UAGENT_A2A_AGUI_ENABLED` を有効にした場合だけルートが現れる（無効時は404）。`POST /agui/run` が1実行=1タスクで開始し（`threadId` はA2Aの `contextId` と同じで会話の継続が効く）、実行・文章・推論・ツールのイベントをSSEで流す。イベントの形はAG-UI 1.0の閉じたスキーマに従い、`threadId`／`runId` はそれを定義する実行イベントにだけ付け、再生用の連番は各イベントの `metadata.seq` とSSEの `id:` 行に載せる。ツール引数は `TOOL_CALL_ARGS` の JSON の差分として送り、イベント化の前に秘密をマスクし、大きさも丸める。ツールの結果に添付（生成画像など）があれば、TOOL_CALL_RESULT に `attachments` としてバイト列そのもの（base64、`{name, mediaType, data}` の形で、実行の添付と同じ形）を載せる。サーバー側のパスは載せないので、どのクライアントでも使える。バイト列を用意できない項目と、実行の添付の既定の上限（件数・合計サイズ）を超える分は落とす。クライアント宣言ツールの結果はクライアントが支配するデータなので、出自が分かる `_execute_tool_calls` の時点で添付項目のパス系キーを落とし、保存ファイル系の項目も取り込まない。その結果が運べるのはインラインのバイト列だけで、クライアントが名指したパスをサーバーのファイルシステムで解決することはない。割り込み（human_ask）は待つ形のままで、質問はCUSTOMイベントで出し、答えは `POST /agui/runs/{runId}/answer` で返す。ツールの承認確認も同じCUSTOMイベントで流れ、AG-UIの実行中はA2Aの即時拒否ではなく human_ask 経由でクライアントに聞く（無回答なら時間切れで拒否のまま）。承認のイベントには `kind: "approval"` とツール名・隠した引数が付き、通常の質問には `kind: "question"` が付く。再接続は `GET /agui/runs/{runId}/events?seq=` の再生＋追随、キャンセルは `POST /agui/runs/{runId}/cancel`。変換層は `a2a/agui.py`、録画フィクスチャは `tests/fixtures/agui/run-events.jsonl`。イベントスキーマの正本は `a2a/agui-events.schema.json`（uag-sdk 側は控えをピン留めして型生成に使う）。`tests/test_a2a_agui_schema.py` が記録と実際の出力の両方をスキーマと照合するので、形が変わったらまずそこで落ちる。実行開始時に PreToolUse フックも宣言できる（`hooks`、対象はツール名への正規表現、省略時は全ツール）。合うツール呼び出しの直前に `hook` のCUSTOMイベント（これもスキーマに収録）を出して実行を止め、同じ答え受け口で `{hookId, decision}` の形で許可／理由付き拒否／引数の差し替えを受ける。差し替えた引数は通常のポリシー確認をすべて通る。拒否はその呼び出しだけを失敗にして実行は続き、無回答は時間切れで拒否になる。実行をキャンセルすると待ち中のフックはその場で拒否で起こされ、時間切れまで止まらずに実行がほどける。同じ `hooks` に、文脈の点 `SessionStart` と `UserPromptSubmit` も宣言できる（マッチャーなし）。スレッドの最初のターン（SessionStart）と送信のたび（UserPromptSubmit。イベントにはプロンプトの抜粋が付く）に同じ `hook` イベントを出し、クライアントは `{hookId, additionalContext}` で答える。返ってきた文脈はシステム文として差し込まれ、SessionStart は最初のブロックへ、UserPromptSubmit はユーザーの文の直前に入る。この2つは PreToolUse の門とは逆で助言の立場にあり、無回答・キャンセル・形の崩れた答えのときは、何も差し込まずに実行が進む。同じ `hooks` に、点 `Stop` も宣言できる（マッチャーなし）。ターンが自然に終わったときだけ（ツール往復の上限を使い切ったとき、エラー、キャンセルのときは聞かない）、最終回答の抜粋を付けた同じ `hook` イベントを出し、クライアントは `{hookId, decision: "continue", reason}` で答えると、理由をユーザーの文として足してもう1ターン回せる（実行ごとに3回まで）。`{hookId, decision: "stop"}` か無回答なら、実行は普通に終わる（文脈の点と同じく助言の立場で、答えが無くても詰まらない）。この Stop は AG-UI のターン終わりの相談で、フックエンジン本来のセッション終了の Stop イベントとは別物。実行中にフックエンジンが発火したイベントは `hook_event` のCUSTOMイベント（これもスキーマに収録）として写す。実行がエンジンのイベント観測者になる形で、SubagentStart／SubagentStop、ツールのイベント、PreCompact、Notification が観測として届く。サブエージェントのライフサイクルは、専用の AG-UI イベント `SUBAGENT_STARTED`／`SUBAGENT_FINISHED`／`SUBAGENT_ERROR`（これもスキーマに収録）としても出す。サブエージェントツールが観測者への通知に呼び出しの識別情報（呼び出しごとに新しい `subagentRunId` とエージェント名、停止時には結果）を付け、実行は写しと並べて専用イベントを出す。結果のステータスが `error`／`blocked`／`failed` の停止と、例外で終わった呼び出しは `SUBAGENT_ERROR` になる。バックグラウンドのサブエージェントジョブも、ジョブ管理側のライフサイクル通知から同じ専用イベントを出す。サーバーが所有タスクを実行中のランへ通知を回し、ジョブ ID がそのまま `subagentRunId` になる。完了したジョブは成功の outcome の `SUBAGENT_FINISHED`（保存された結果がオブジェクトならそれも載る）になり、それ以外の終端状態（blocked / failed / cancelled / timed_out）は状態を `code` にした `SUBAGENT_ERROR` になる。outcome の語彙に受け皿が無く、キャンセルされたジョブは再開待ちではなく終了だからである。エンジンに無かった2つは新設した。PreCompact は圧縮が走る直前（構造化圧縮と Responses のサーバー側圧縮の両方）、Notification は human_ask が質問やツールの承認確認を出して待ちに入る時点で発火する。実行開始時に、実行ごとの指定も渡せる。`model`（その実行だけのモデル名の上書き。プロバイダはサーバーの設定のまま）、`systemPromptAppend`（実行の最初のプロンプトに足すシステム文。最大16384文字）、`maxTurns`（そのターンのツール往復の上限。`UAGENT_MAX_TOOL_ROUNDS` と同じ解決を通る）、`outputFormat`（最終回答が沿うべき JSON スキーマ。`{"type": "json_schema", "schema": {...}}` の形で、スキーマ自体も開始時に確かめ、大きさは16384文字まで）、`permissionMode`（実行の権限の姿勢。`"default"` はサーバーの設定どおり、`"plan"` は既存の権限の段階を使ってその実行のツール呼び出しを読み取り専用に絞り、最初のプロンプトに計画モードの注記も足す。絞る方向にしか効かず、環境の設定より緩めることはない。`acceptEdits` や `bypassPermissions` のような、名前の約束と動きがずれる名前は受け付けない）。形がおかしい値はフック宣言と同じく400で弾く。指定はターンの間だけ bind される run scope（`runtime/identity_context.py`）に乗り、同じ場所にターンのトークン使用量と停止理由がたまる。RUN_FINISHED には、使用量が上流 AG-UI の形（`TokenUsage` のリスト）で付く。台帳は実行全体の合算しか持たないので、リストは1件だけで、その実行の実効プロバイダとモデル（エンジンがターンのクライアントを作ったときに scope へ記録）を名乗り、件数はプロバイダが報告した分だけが入る。RUN_ERROR にも、失敗したターンが既に合算をためていた場合は同じリストが付く。上限で止まったターンは outcome の種別が `success` ではなく `max_tool_rounds` になる。`outputFormat` の場合、スキーマはプロバイダの受け口が既に読むマーカーの形（`response_mode: json` ＋ `response_schema:`）で最初のプロンプトに足され、ターン終了後に最終回答を照合する。外れたら検証エラーを添えて同じタスクの中で1回だけ直させ、合えば RUN_FINISHED に `structuredOutput` が付き、最後まで合わなければ outcome の種別が `structured_output_invalid` になる（テキストの回答は届く）。守りが2つある。スキーマに書ける参照は文書の中の断片（`#…`）だけで、外への `$ref` は開始時に400で弾き、照合も取得を一切しない形で回す（クライアントのスキーマでサーバーが URL を取りに行くことはない）。ツール往復の上限で止まったターンには直しを入れず（使い切った上限を回し直さない）、その場合は outcome は `max_tool_rounds` が優先する。直しのターンは、流れていたメッセージを先に閉じてから始めるので、直した回答は失敗した回答にくっつかず新しいメッセージとして流れる。`NaN` や `Infinity`、`1e400` のような桁あふれの数も「合わない」扱いにする（厳密な JSON として書き戻せないため）。実行開始時に、サブエージェントの定義も宣言できる（`agents: [{name, description, prompt, tools?, model?}]`、最大16件。形がおかしければフック宣言と同じく400）。名前は、組み込みとファイルから読むロールのどちらともぶつかってはいけない。定義は run scope に乗り、エンジンが最初のプロンプトに一覧を出し、既存の `run_sub_agent` ツールが、組み込みとファイルのロールの次に宣言された名前を解決する。定義の `tools` はロールの許可リストになり、サブエージェントの安全な読み取り専用の土台を狭めるだけで、広げることはない。定義の `model` はそのエージェントの呼び出しの既定になり、呼び出し側で `model` を指定したらそちらが優先する。答えはサブエージェントの最後のメッセージがそのまま文章で戻る。呼び出しで `permission_level` の指定が無ければ、宣言されたエージェントは `read_only` で動き、ツールの一覧が効くようになる。SubagentStart／SubagentStop は `hook_event` の観測として届き、あわせて前述の専用 `SUBAGENT_*` イベントとしても届く。サブエージェント内部のツール呼び出しはそちらの実行路の中だけにあり、親の流れには写らない。

実行は自作ツールも宣言できる（`tools: [{name, description, inputSchema}]`、最大32件。形式がおかしければフックと同じく400で実行を断る）。ツールはクライアント側のプロセスで動き、サーバー側では実行しない。モデルへはその実行の間ずっと提示する（常時ロード。カタログ検索にも、プロバイダのツール検索による遅延読み込みにも乗せない）。名前には予約した接頭字（`app__`、配線上の名前だけ。宣言とイベントでは元の名前を使う）を付けるので、本体のツールと名前がぶつかることはない。モデルが呼ぶと、振り分けは PreToolUse フックの判定（`updatedArgs` の差し替えを含む）を通したあと、登録済みの実行関数ではなく、その実行に結び付けた外向きの実行役へ回す。`tool_call` の CUSTOM イベント（スキーマにもある）が元の名前と実際の引数を運び（クライアントが実行するので伏せ字にしない）、呼び出しは同じ answer の窓口への答え（`{toolCallId, result}`＝JSON の値なら何でもよく、文字列でなければ文字列化する。`{toolCallId, error}` でもよい）を待つ。答えが来なければ時間切れでツールの失敗になり、実行を取り消せば待ちも同じく起きる。外のツールの失敗はその呼び出しだけの失敗で、実行は続く。

実行には添付も付けられる（`attachments: [{name?, mediaType, data}]`。`data` は base64、画像もその他のファイルも同じ形。既定では最大8件、デコード後の合計10 MiB まで（どちらも設定で変えられ、`GET /agui/capabilities` で取れる。「添付の設定と振り分け」を参照）、名前は表示できる文字で255文字まで、`mediaType` は127文字までの ASCII の `type/subtype`。形が崩れた宣言は hooks と同じく400で実行ごと断る）。添付だけ（ユーザー文なし）の実行もできる。続けての入力は同じ `threadId` での次の実行なので、同じ項目で足りる。`a2a/agui_attachments.py` は、添付をすべてサーバーの作業ディレクトリの下（`.uagent_agui_uploads/<ストアの名前空間>/<taskId>/NN_<安全な名前>`）に保存する。名前空間はリスナーのタスクストアごとに分かれる（SQLite のファイルパスのハッシュから作る `db-…`、ファイルを持たないストアはインスタンスごとの `mem-…` で、終了時に消す）ので、同じ作業ディレクトリから起動した複数のリスナーが互いのアップロードを消すことはない。A2A のターンのツールはタスクごとに隔離された作業場所の中だけで動き、作業場所からの相対パスしか受け付けない。そこでエンジンは、スレッドの各ターンの始めに、そのスレッドで保存したファイル（前のターンの分とこのターンの分）を、信頼できるホスト側の経路（`MxcSessionManager.stage_files`。宛先は単純な相対パスだけで、シンボリックリンクを経由しない。失敗はログに残してターンは続ける）で、その作業場所の `attachments/<taskId>/NN_<安全な名前>` にコピーする。ユーザーメッセージにはその作業場所のパスを書くので、モデルはサンドボックスのツール（`read_file`、`archive_ops`、`python_exec` など）で処理できる。画像はさらに `image_url` の内容パーツとメッセージの `attachments` の一覧（`{type, mime, name, data_url, saved_path}`、Web UI の経路と同じ形）にする。テキストのファイル（`text/*` と、UTF-8 で読める主な構造化テキストの型）はさらに本文にも埋め込む（1件10万文字まで、切ったら印を付ける）。その他のファイルはパスを渡し、読むためのサンドボックスのツールを添える（PDF・DOCX・PPTX・XLSX・ODT・EML・RTF は `document_extract`、zip は `archive_ops`）。画像・PDF・音声をプロバイダー独自の入力形式でも送るかどうかは、モデルごとに `attachment_routing.route_attachment` が決める。メッセージの添付には、モデルへの届き方を `delivery` として記録する。値は `native`（プロバイダー独自の入力形式）、`inlined`（テキストをメッセージに写した。切り詰めたときは `inlineTruncated`）、`path`（それ以上は無く、モデルが保存先をツールで読む）のどれか。直接送ると振り分けた PDF でも、アダプターがかけるリクエスト全体のページ数・サイズの上限（新しいものから。値は `attachment_routing.request_pdf_budget` が各アダプターから読む）に収まらないものは送られないので、`path` と報告する。エンジンはこれを実行スコープに記録し（`record_attachment_delivery`）、実行はメッセージを組み立てた時点で CUSTOM イベント `attachment_delivery`（`{kind, attachments: [{index, name, mediaType, delivery, inlineTruncated?}]}`。スキーマに記載）として送る。サーバーは各 `delivery` を、そのターンの保存済み `metadata.aguiAttachments` に書き込む。画像生成の途中経過も同じ実行スコープのコールバックで流れる。画像ツールは部分画像と最終画像をコアの `image_event` コールバックで知らせ、`build_app` がそのコールバックを、束ねた実行スコープへの中継（`record_image_event`。ホストが既に入れた `image_event` はそのままにし、そのプロセスでの画像の見せ方はホストのものとする）に向け、実行はそれぞれを CUSTOM イベント `image_progress`（`{kind, partial, index, image: {name, mediaType, data}}`。スキーマに記載）として送る。Web UI が見せるライブのプレビューで、完成した画像はツール結果の添付としても届く。保存に失敗したら、タスクを作る前に500で実行を断る。保存する入力メッセージにはメタデータだけを `metadata.aguiAttachments`（`{name, mediaType, size, path}`。`path` は作業場所のパス。専用のキーなので、通常の A2A クライアントのメッセージのメタデータを添付と取り違えることはなく、ここで書いた形のパスだけがアップロード先のファイルに対応する）として残す。会話の継続ではそのターンのユーザー文に `[Attached: 名前 (型) at パス]` の注記として流し、セッション履歴ではターンごとの `attachments` として、パスを除いて返す（ターンがメッセージを組み立てた後は `delivery` も付く）。`GET /agui/sessions/{threadId}/messages/{taskId}/attachments/{n}`（同じゲートと bearer 認証。`n` はそのターンの `attachments` で0から数えた位置）は、保存したファイルの中身を保存した型で返す（保存した値が正しい ASCII の型でなければ `application/octet-stream`）。いつもダウンロードとして返し（`Content-Disposition: attachment` に RFC 5987 の UTF-8 名、`X-Content-Type-Options: nosniff`、`Cache-Control: private, no-store`）、クライアントは過去の添付を表示できる。ターンがそのスレッドのものでなければ404、位置が0以上の整数でなければ400、一覧の外なら404、ファイルがもう消えていれば404。fork したターンは、元のターンのファイルが残っている間はそれを返す。タスクのアップロード先は、そのタスクがストアから消えたら消す。`DELETE /agui/sessions/{threadId}` のあとと保存期間による削除のあとに、そのストアの名前空間の中だけで、タスク ID の名前のディレクトリのうちタスクがもう無いものを消す（シンボリックリンクはたどらない）。作られて10分未満のディレクトリは残すので、ファイルを保存してまだタスクを作っていない実行のものを消すことはない。fork でコピーしたターンは元のターンのファイルを指したままなので、元のセッションを消すとそのファイルも消える。

セッション管理（同じゲートと bearer 認証の下）。セッションは A2A のコンテキストで、ストアにそのタスクが1件でもあれば存在する。再開には専用のルートは要らない（同じ `threadId` で実行すれば続きになる）。`GET /agui/sessions` は、ストアにあるコンテキストを AG-UI と通常の A2A の区別なくすべて、最後の動きが新しい順に返す。各要素は `threadId`、`createdAt`／`updatedAt`（状態を問わずそのコンテキストの全タスクにわたる）、`turns`（SUCCEEDED のタスクだけを数える）、`active`（実行中かキャンセル中のタスクがある）、`activeRunId`（そのスレッドでまだ動いている AG-UI の実行。実行レジストリにあるそのスレッドの、終わっていない最新の実行で、保存場所は別に持たずレジストリから読む。無ければ `null`。通常の A2A で始めたタスクには実行 ID が無いので、`active` が真でも `activeRunId` が `null` のことがある）、`title`（後述。無ければ `null`）、`preview`（最初のタスクのユーザー文、最大200文字）。完了したターンが無いコンテキストも `turns: 0` で出す。`GET /agui/sessions/{threadId}/messages` は完了したターンを古い順に `{taskId, createdAt, updatedAt, user, assistant}` で返す（添付があったターンには `attachments` も付く）。中身は `_context_history` が会話の継続で使う形と同じだが、直近10件ではなく全部で、空の側は `null`。過去のターンのツール呼び出しは保存されていないので出ない。タスクが1件も無い `threadId` は404、完了したターンが無いコンテキストは `turns: []`。どちらも `pageSize`（既定50、`GET /tasks` と同じく1〜200に丸める）と `pageToken` でページを送り、`nextPageToken`（最後のページでは `""`）を返す。ルートごとにトークンの種類が違い、別のルートや `GET /tasks` のトークンは400（`INVALID_ARGUMENT`）で断る。セッション一覧は呼ぶたびに全タスクの軽い項目を読む（`GET /tasks` と同じ）。ページを送っている間に動きのあったコンテキストはトークンより前へ移り、繰り返しては返らない。`GET /tasks?contextId=` は同じレコードを A2A の形のまま全状態で見るための口として残る。ストア側は両方のタスクストアの `list_contexts`／`context_turns_page` で、SQLite には入力メッセージの contextId に対するインデックス `idx_tasks_context_created` を足した（会話の継続のコンテキスト別の問い合わせもこれを使う）。`POST /agui/sessions/{threadId}/fork`（本文は省略可。`{"throughTurn": n}` は完了したターンを1から数えた数で、省略すると全部）は、元のセッションの完了したターンのコピーを持つ新しいセッションを作り、`201 {threadId, sourceThreadId, turns}` を返す。元のセッションは変わらず、新しい `threadId` で実行すればコピーしたターンの続きになる（履歴が空でないので、fork 後の最初の実行でも SessionStart は聞かない）。元のセッションの SUCCEEDED のレコードは1回で読む（`context_succeeded_snapshot`。SQLite は1文、メモリは1回のロック）。同じスレッドの実行は作成順と違う順で終わることがあるが、読んでいる間に終わったターンで `throughTurn` が選ぶ範囲が変わることはない。実行中のターンはコピーしない。コピーには新しい contextId、新しいタスク ID と messageId を付け（ストアは入力メッセージの contextId でしかタスクのコンテキストを見分けない）、`created_at` は元のターンのまま、`updated_at` は fork した時刻にし（古い会話を fork した直後でも保存期間の掃除で消えず、セッション一覧の先頭に出る）、チェックポイント・エラー・`background_jobs` の報告は持たせない（そのジョブは元のタスクのもの）。どちらのストアも時刻が同じならタスク ID で順番を決めるので、新しい ID はまとめて作って並べ替え、元の順に割り当てる。これで時刻が同じターンも fork 側で同じ順に再生される。コピーは `create_many` でまとめて書く（SQLite は1トランザクション、メモリは1回のロック）。失敗したら1件も書かない。エラーは、存在しないスレッドが404。完了したターンが無いスレッド、正の整数でないか完了したターン数を超える `throughTurn`（丸めない）、JSON オブジェクトでない本文は400（`INVALID_ARGUMENT`）。`DELETE /agui/sessions/{threadId}` はセッションの全タスクをまとめて消し（`delete_context`）、204 を返す。存在しないスレッドは404、実行中かキャンセル中のタスクがある間は409（`CONFLICT`。その実行環境・実行バッファ・サブエージェントのジョブがまだタスクを参照している）。設計と理由は `docs/design/AGUI_SESSION_MANAGEMENT_DESIGN.md`、削除と保存期間は `docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md`。`POST /agui/sessions/{threadId}/title`（本文 `{"title": "..."}`）はセッションの表示用タイトルを設定し、`{threadId, title}` を返す。タイトルは前後の空白を除いて200文字まで、空なら消す（`title: null`）。タスクと並べてストアに保存し（`set_context_title`。メモリは辞書、SQLite は `context_titles` 表）、セッションと一緒に消える（`delete_context` と保存期間による削除）ので、同じ ID を後で使う会話は無題から始まる。fork ではコピーしない。存在しないスレッドは404、本文が JSON オブジェクトでない・タイトルが文字列でない・上限を超える場合は400（`INVALID_ARGUMENT`）。スキーマのファイルには、これらの要求と応答の形もイベントの集合の外の `$defs` として記録してある（`RunAttachment`、`AttachmentMetadata`、`SessionListItem`）。

設定（同じゲートと bearer 認証の下）。`GET /agui/settings` は `UAGENT_*` 設定のカタログと現在値を返し、`POST /agui/settings`（`{name, value}`。`null` は解除）が1件の値を変える。カタログの導出と、検証して保存する経路は Web UI（`web_impl/settings_catalog.py`。`/api/settings/catalog` の窓口）と共通なので、両側が食い違うことはない。秘密情報の値は決して返さず（読みでは `is_set` だけを伝える）、書き込みは書き込み専用。検証に失敗したら、Web の窓口と同じ文面で400（このサーバーの AIP-193 のエラー形式に入れて返す）。A2A サーバーは bearer トークン1本の方式なので、そのトークンが資格情報そのもので、より細かい管理者の区別は無い。

運用（同じゲートと bearer 認証の下）。`GET /agui/tools-enabled` は `{"enabled": ...}` を返し、`POST /agui/tools-enabled`（`{enabled}`）は LLM へツールを送るかどうかを切り替える。Web UI の `/api/tools-enabled` と同じ意味で、フラグはこのサーバー自身のターンが毎ラウンド読むプロセス全体の `core.tools_enabled`。このプロセスで実行中のターンがある間は変更を409で断る（Web の窓口の busy の文面を AIP-193 のエラー形式に入れて返す）。実行中とは、終端イベントに届いていない AG-UI ラン（human_ask の回答待ちで止まっているランも、ターンが再開するので含む）と、アクティブな状態（`IN_PROGRESS` / `CANCEL_REQUESTED`）の A2A タスク。Web 側のルームのスキルカタログ更新に相当する処理は無い。AG-UI のターンは実行のたびに初期メッセージを作り直し、履歴の再生は user/assistant のメッセージだけを運ぶので、古くなるカタログは残らず、新しい値は次の実行から効く。サンドボックスの前提条件はサーバーのサンドボックスモードに従う（A2A の MXC はオプトイン）。既定の `off` モードではツールはホストで実行されるため、有効にする変更は常に行える。オプトインしたモード（`auto` / `mxc`）では、ツールを有効にする変更は、適合する MXC サンドボックスの実行基盤が入っていない場合も409（`FAILED_PRECONDITION`）で断る。ツールを無効にして起動したサーバー（`--no-use-tool` / `UAGENT_USE_TOOL=0`）は実行基盤を初期化しないので、成功と返してもサンドボックスのツールが全部断られるだけになる。その代わり、ツールを有効にして再起動が必要だと伝える。無効にする変更は常に行える。`GET /agui/logs` は `/api/logs` と同じもので、セッションの一覧をページ分け（`page` / `per_page` / `q`）し、包みも項目の形も同じ。出どころも同じで、SQLite のセッションストア（タスクの成果物の窓口と同じく必要時に開く。A2A のターンはターンごとにこのストアへ接続する）か、無ければ JSONL のログファイル。bearer トークン1本の方式なので、一覧はローカル相当の無フィルタ。Web 側のファイル分岐と違い、現在のログファイルも含める。このサーバーはタスクごとに `core.LOG_FILE` を切り替えないので、JSONL 方式ではこのプロセスの全ターンがそのファイルに入るからだ。ログ本文のプレビューと、流れてくるログ行のライブ配信はこの窓口の対象外。

メモリ（同じゲートと bearer 認証の下）。`GET /agui/memories` は長期メモリの一覧を返し、`POST /agui/memories`（`{note}`）は1件追加し、`PUT /agui/memories/{memory_id}` は1件の本文を置き換え、`DELETE /agui/memories/{memory_id}` は1件を忘れる。ストアと意味は Web UI のローカルモードの `/api/memories` と同じで、どちらも `tools.long_memory`（SQLite ストア、または JSONL ファイルの上にあるローカル（無スコープ）の層）を通る。この層は呼ぶたびにストアを開き直すので、この窓口が読み書きするのは CLI、エージェントのツール、ローカルの Web UI が見るのとまったく同じ記録で、削除はツールと同じ忘却の伝播を動かす。項目は Web の一覧の位置番号ではなく `memory_id` で指す（どの記録も安定した ID を持ち、位置番号はどれか1件が変わるたびにずれるため）。一覧の項目は Web の形（`idx` / `ts` / `datetime` / `note`）を保ち、加えて `memory_id` を持つ。置き換えはストア層の検査結果を区別して返し（長すぎるノートや資格情報らしく見えるノートは400）、Web の位置番号の経路が同じ失敗を404に畳むのとは違う。追加は Web の振る舞いそのまま。principal/project でスコープする `/api/me/memories`（リビジョン、共有の許可）は、設定で名義を固定する形で別に出している（下の個人メモリの行を参照）。ここでは bearer トークン1本の方式なので、そのトークンが資格情報そのもの。変更への応答は `/api/memories` と同じ `{"ok": true}` で、エラーは AIP-193 の形式に入れ、文面は Web の窓口にあるものを使う（ストアが読めない場合は 503 で `memory_unavailable`）。

個人メモリ（Memory V3。同じゲートと bearer トークン 認証の下）。`/api/me/memories` とその周辺の窓口を、名義を設定で固定する形で出す。`GET`/`POST /agui/me/memories`、`PUT`/`DELETE /agui/me/memories/{memory_id}`（リビジョン確認つき。`expected_revision` がずれると409）、`GET`/`POST /agui/me/memories/{memory_id}/grants` と `DELETE /agui/me/memories/{memory_id}/grants/{grant_id}`、`GET /agui/me/shared-memories`（と `/{memory_id}`）、`GET /agui/me/projects`。身元はサーバーの設定からだけ決める。この窓口は `UAGENT_A2A_MEMORY_PRINCIPAL` が「このサーバーが名乗る principal」を指しているときだけ登録され（未設定なら窓口自体が無い）、プロジェクトはサーバー側の結び付け（`UAGENT_MEMORY_PROJECT`、無ければサーバーの作業場所のプロジェクト）で、リクエストに principal やプロジェクトの値が入っていても無視する。記録は Web の窓口と同じく `ScopedMemoryStore` を通り、プロジェクトの参加確認（読みは viewer、書きは editor）もポリシーのまま。参加記録はここでは作らないので、設定した principal に対象プロジェクトの参加記録（または `UAGENT_ADMIN_PRINCIPALS` への記載）が無いと、ストアの403がそのまま返る。**注意: 名義を設定すると、bearer トークン が実質その人として振る舞う。** トークンを持つ人はその人の V3 メモリの読み・書き換え・削除・共有が全部でき、共有の記録も本人名義になる。トークンはその人の資格情報として守ること。V3 は SQLite のメモリ保存が前提で、Web 側ストアの失敗がそのまま出る。エラーは Web の分け方（参加できなければ403、リビジョンの競合は409、入力の誤りは400）を AIP-193 の形式に入れて返す。プロジェクト共有メモリと部屋のメモリは次の段落の窓口で出す。A2A のエージェント実行も、名義を設定するとその名義で動く（`a2a/run_identity.py` 参照）。実行のターンは principal とサーバー側の結び付けのプロジェクトを持ち、本人の私用ルームへの私用セッションとして結び付くので、実行中の想起とマーカー保存はこの V3 の個人棚を使い、従来側のローカルのメモリはその実行からは見えない。名義が未設定なら、実行は従来どおりローカルの身元と従来側の棚のまま。実行の準備も Web の私用セッションと同じく fail-closed で、SQLite でない・プロジェクトの結び付けが無い・principal の参加記録が無い場合は、実行は始まる前にその確認の文面で失敗する。

共有メモリ（Memory V3。同じゲートと bearer トークン 認証の下）。プロジェクト共有メモリと部屋のメモリ（Web の `/api/projects/{project_id}/memories` と `/api/rooms/{room_id}/memories` に当たるもの）を、個人メモリと同じく名義を設定で固定する形で出す。`GET`/`POST /agui/projects/{project_id}/memories`、`PUT`/`DELETE /agui/projects/{project_id}/memories/{memory_id}`（リビジョン確認つき。`expected_revision` がずれると409）と、`GET`/`POST /agui/rooms/{room_id}/memories`、`PUT`/`DELETE /agui/rooms/{room_id}/memories/{memory_id}`（同じくリビジョン確認つき）。身元はサーバーの設定からだけ決める。この窓口は `UAGENT_A2A_MEMORY_PRINCIPAL` が「このサーバーが名乗る principal」を指しているときだけ登録され（未設定なら窓口自体が無い）、プロジェクトはサーバー側の結び付け（`UAGENT_MEMORY_PROJECT`、無ければサーバーの作業場所のプロジェクト）で、パスのプロジェクトが結び付けと違えば断り、部屋の窓口のプロジェクトは結び付けだけから決める。パスにあるプロジェクトや部屋の ID は資源の識別子で、身元ではない。記録は Web の窓口と同じサービス（`ProjectMemoryService`、`RoomMemoryService`）を通り、確認はポリシー層のまま: プロジェクトの参加確認（読みは viewer、書きは editor、削除は admin が全部・editor は自分の記録だけ）、部屋とプロジェクトの結び付け、部屋の参加確認（参加していれば読み、書きは editor 以上、削除は admin が全部・editor は自分の記録だけ）、私用ルームの持ち主の確認。参加記録や部屋の結び付けはここでは作らないので、設定した principal に対象プロジェクトや部屋への参加記録（または `UAGENT_ADMIN_PRINCIPALS` への記載）が無いと、ポリシー層の403がそのまま返る。**注意: 名義を設定すると、bearer トークン が実質その人として振る舞う。** トークンを持つ人はその principal が届くプロジェクトと部屋のメモリを読み書きでき、記録も本人名義になる。トークンはその人の資格情報として守ること。V3 は SQLite のメモリ保存が前提で、Web 側ストアの失敗がそのまま出る。エラーは Web の分け方（参加できなければ403、リビジョンの競合は409、入力の誤りは400）を AIP-193 の形式に入れて返す。A2A のエージェント実行が読む棚は個人メモリの段落のとおりで、名義を設定した実行は同じ V3 の棚を使う。この窓口はその管理窓口。

プロフィール（同じゲートと bearer 認証の下）。`GET /agui/profile` は現在のユーザープロフィールを返し、`POST /agui/profile/rebuild` は過去のログから作り直し、`DELETE /agui/profile` はプロフィールのファイルを消す。意味は Web UI の `/api/profile` 系（読み、`/api/profile/fromlog`、`/api/profile/clear`）に `/api/me/profile` の名義キーを合わせたもので、すべて `profile_manager` を通る。プロフィールは身元でキーが決まる JSONL のスナップショットで（ローカルの身元は既定の `scheck_profile.jsonl`、名前のある principal は `profiles/` の下のダイジェスト名のファイル）、この窓口が読み書きするのは Web UI、CLI、プロフィール作成ワーカーが使うのとまったく同じプロフィール。身元はサーバーの設定からだけ決める。`UAGENT_A2A_MEMORY_PRINCIPAL` を設定するとその principal のプロフィール（A2A のエージェント実行が使うのと同じ身元）を扱い、未設定ならローカルのプロフィールを扱う。ローカルの身元にもプロフィールがあるので、この窓口は常時登録される。作り直しは `profile_from_logs` を実行の名義の結び付け（`a2a/run_identity.py`）の中で動かす。この関数は身元を結び付けられたターン文脈から取るので、読み直すセッションも書き先のファイルも、その身元の実行自身と同じになる。結び付けの準備の拒否（SQLite でない・プロジェクトの結び付けが無い・principal の参加記録が無い）は409の `FAILED_PRECONDITION` で、作り直す元が無ければ Web の窓口の失敗の文面を AIP-193 の形式に入れて500で返す。**注意: 名義を設定すると、bearer 認証がプロフィールについても実質その人として振る舞う**（個人メモリの窓口と同じ）。

ツールの直接呼び出し（同じゲートと bearer 認証の下）。`GET /agui/tools` は、クライアントが呼べるツールの一覧（`{name, description, inputSchema}`。隔離環境のモードでは隔離環境で動くものだけ）を返す。`POST /agui/run` に `messages` の代わりに `{"toolCall": {"name", "args"}}` を渡すと、モデルに聞かずにそのツールを1回だけ動かす。中身は普通の AG-UI の実行で、共通の呼び出し口を Remote の実行プロファイルで通る。そのため、ポリシー、確認（`kind: "approval"` の `human_ask`。誰も答えなければ拒否）、PreToolUse フック、`permissionMode`、隔離環境、再送、取り消しは、エージェントが呼ぶときと同じに働く。流れにはツール呼び出しのイベントが載り、`RUN_FINISHED` の `toolResult: {status, content}` に結果の全体が入る。ツールが失敗したり断られたりしても、実行の結末は `success` になる。`toolCall` と一緒に渡せるのは `runId`、`hooks`（PreToolUse）、`permissionMode` だけで、それ以外は400。会話やモデルのツール一覧を扱うツール（`human_ask`、`session_resume`、`skills_load`、`tool_catalog`、`tool_load`、`unload_tool`、`finish_skill`、サブエージェントのジョブのツール）は断り、ツールが無効なあいだは409を返す。呼び出しはどのセッションにも属さず、タスクには引数も結果も保存しない。**注意: bearer トークンを持つ人は、これらのツールを呼べる。エージェントに呼ばせることは、これまでも同じ人にできた。**

埋め込み（同じゲートと bearer 認証の下）。`POST /agui/embeddings`（`{"input": "文"}` または `{"input": ["文", ...]}`）は、入力順に1件1ベクトルで `{ok, provider, model, embeddings, usage?}` を返す。プロバイダーとモデルはサーバーの設定（`UAGENT_EMBEDDING_PROVIDER` と `UAGENT_<PROVIDER>_EMBEDDING_*`。意味検索と同じもの）からだけ決めるので、`model` などの知らない項目は400になる。文章は分割せずそのまま送り、何も保存せず、失敗したときに途中までの結果は返さない。1回の上限は256件、1件32,000文字、合計1,000,000文字で、`GET /agui/capabilities` の `embeddings` が上限と設定の有無を返す。多い分は複数のリクエストに分けてプロバイダーへ送る。エラーは、未設定が409の `FAILED_PRECONDITION`、入力の誤りとプロバイダーによる拒否が400、プロバイダーのレート制限が429、その他のプロバイダーの失敗が502。

文章の分割（同じゲートと bearer 認証の下）。`POST /agui/chunks`（`{text, size?, maxSize?, overlapSentences?, onOversize?}`）は、英語か日本語の長い文章を埋め込み用に分け、`{ok, chunks: [{text, cut}]}` を返す。モデルは呼ばず、何も保存しない。文の途中では切らない。文を `size` 文字（既定は、主に日本語なら500、それ以外は1,500）まで詰め、それより長い文は1文で1チャンクにする。略語や、後ろに続く引用など、文が終わったかはっきりしないところは切らずにつなげておく。空行、Markdownの見出し、箇条書きの項目も区切りになる。1つだけの改行は折り返しとみなすが、`size` を超えるひとまとまりでは区切りに使う。見出しは続く本文と同じチャンクに入れる。前のチャンクの最後の文を、収まる範囲で `overlapSentences`（既定1）文まで次の先頭に重ねる。文の終わりがないまま `maxSize`（既定は `size` の4倍）を超えると、行番号を付けて400を返す。`onOversize: "split"` なら切って、そのチャンクを `cut: true` にする。文章は1,000,000文字まで（`GET /agui/capabilities` の `chunking`）。意味検索のツールも同じ分割を使う。

AG-UIの実装: `a2a/agui.py`、`a2a/direct_tool.py`、`a2a/agui_attachments.py`、`a2a/agui_settings.py`、`a2a/agui_ops.py`、`a2a/agui_memories.py`、`a2a/agui_me_memories.py`、`a2a/agui_shared_memories.py`、`a2a/agui_profile.py`、`a2a/agui_embeddings.py`、`a2a/agui_chunks.py`、`text_chunks.py`、`embeddings.py`、`a2a/run_identity.py`、`a2a/server.py`、`a2a/engine.py`、`a2a/task_store.py`、`runtime/identity_context.py`、`runtime/memory_access.py`、`runtime/project_access.py`、`runtime/room_access.py`、`profile_manager.py`、`tools/long_memory.py`、`web_impl/settings_catalog.py`、`llm_flow_helpers.py`、`tools/__init__.py`

#### 送信の診断

`a2a_send` と `a2a_poll` は、結果を登録項目の `last_send`（時刻、ok、種類、詳細）に記録します。クライアント側の失敗は `classify_a2a_error` で分類します（`unreachable` / `auth` / `timeout` / `server_error` / `not_found` / `http_<code>`）。サーバーで失敗したタスクは、サーバーのエラーメッセージとともに `task_failed` を記録します。`a2a_servers` の `list` で見られるので、失敗した送信を後から調べられます。

実装: `a2a/client.py`、`tools/a2a_send_tool.py`、`tools/a2a_poll_tool.py`、`tools/a2a_servers_tool.py`

______________________________________________________________________

## 1. リポジトリの構成と主要モジュール

主要モジュール:

- コアの状態とUI連携: `src/uagent/core.py`
- 為替レートの取得: `src/uagent/tools/exchange_rate_tool.py`。FrankfurterとExchangeRate-API Open Accessを同時に問い合わせ、取得できた日次の参考レートをそれぞれ返します。取得元のデータには外部コンテンツの印を付けます。
- ファイルの存在確認: `src/uagent/tools/file_exists_tool.py`。順序付きの配列 `paths` が必須で（1件でも配列にします）、常にパスごとの情報をJSONで返します。
- CLIのループ: `src/uagent/cli.py`
  - 標準入力のループ、`:cd` / `:ls` / `:cp` / `:mv` / `:head` / `:tail` / `:auto`、起動時のworkdirの初期化（モードAでは `main()` の中で初期化）
  - 副作用のある操作の確認には、翻訳済みの `human_ask` の選択肢を使います。`1` = はい、`2` = いいえ、`3` = このセッションの間はこのツールを許可（使える場合だけ）
  - `:head <path> [n]` は先頭n行、`:tail <path> [n]` は末尾n行を表示します（既定は20行）
  - `:cp` / `:mv` は、workdir内の安全なファイル操作として扱います
- 全画面のCLI表示: `src/uagent/cli_impl/console_view.py`
  - 上の罫線は、左に現在の作業ディレクトリ名、右に現地の日時（表示言語の形式）を出します。`human_ask` の返答待ちの間は、左が質問の種類（`[REPLY]`、`[PASSWORD]` など）に変わり、時計は右に残ります。
  - ツールのトレースには、`[TOOL]` の代わりに現地時刻の `[HH:MM:SS]` を付けます。翻訳済みの操作、内容、結果はそのままです。
  - `UAGENT_TOOL_ARGS=full` では、`python_exec` のソースを、構文に色を付けた別のコード欄に表示します。`NO_COLOR` で色を消せます。
  - 下端のステータス行に、トークン帳簿の1行を既定で表示する。例:
    `ctx 48,210/200k (24%) | Session: in 120,430 / cached 98,000 / out 3,400`。
    `UAGENT_SHOW_USAGE=0` で非表示にできる。`:tokens` も同じ1行を出す。
    - `ctx` は今の会話がコンテキスト窓を占めている量、`Session` はセッションで使った量の累計。
      サブエージェントの要求も含む。
      `~` は推定が混じっている印。
    - どちらも `src/uagent/runtime/token_ledger.py` が持つ。応答が報告した入力の大きさを基準にし、
      その後に増えたメッセージだけを推定する。モデル呼び出しの後に表示するのは報告された値で、
      そのラウンドのツール結果は含めない（ツールのループ中ずっと推定値になるのを防ぐため）。
    - ほかの画面は、ターンを `runtime/usage_report.UsageReport` で包む。リスナーは `TokenUsage` を
      受け取る（表示用は `lines()`、プログラム用は `to_dict()`）。会話を複数持つホストは、会話ごとに
      台帳を渡す。Web の部屋（`WebRoom.usage_report()`。部屋と一緒にワーカープロセスへ渡る）と
      AG-UI の実行（`AguiRun.on_token_usage`。モデル呼び出しごとの `token_usage` という CUSTOM
      イベントと、RUN_FINISHED の `context`）がこれに当たる。GUI とエディター用の WebSocket
      サーバーも使う。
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
  - `SessionStore` は接続、スキーマ、セッション、メッセージ、ポリシーの判断ログを持つ。その他の領域は mixin に分かれている: `session_store_tools.py`（ツール呼び出し・結果・コンテキスト）、`session_store_agent_state.py`、`session_store_receipts.py`（サブエージェントの receipt）、`session_store_compaction.py`、`session_store_index.py`（語の索引、検索、要約）
  - 共通の定義は `session_store_common.py`、接続と切断は `session_store_attach.py`。import は `session_store` から行う（公開名を再エクスポートしている）
  - `session_store_storage.py` はファイルを小さく保つ。`messages` の `compact > 0` の行は、文章を1回だけ持つ。payloadは `content` を省き、埋め込みの画像などは元のデータのまま `message_media` に置く。検索の索引 `message_index` は `messages` の文章を参照し、`tool_calls.result_message_id` は結果を持つメッセージを指す。contentとpayloadは、列から直接ではなく `_expand_row()` で読む
  - `compact = 0` の行（0.8.49以前の形式）は、端末でCLIを起動したときに、進み具合を表示しながら変換する（`compact_now()`）。小さなトランザクションに分け、1行ごとに読み戻して比べてから書き換える。Ctrl+Cで止めると、次の起動で続きから行う。メッセージを消すときは、トリガーが索引とツールの結果を正しく保つ
  - 長い `tool_results.persistent_json` は圧縮する。`unpack_text()` で読む。以前の版の表 `context_decisions` は空にしてから消し、`response_states` は会話ごとに最新の1行だけを残す
  - ファイルの4分の1以上（かつ100MB以上）が空いていれば、同じ起動時に縮める。ほかに開いているプロセスがないときだけ行い、その間に起動したプロセスは待つ（`<store>.shrinking`）。`:sessions compact` はこれらを指示したときに行い、`:sessions size` は内訳を表示する
  - 0.8.49以前でも変換後のストアは開けるが、ツールの呼び出しと結果の文章が表示されない
  - 部品（文章と画像）のリストでできたメッセージは、文字列にした形で保存される。`list_messages()` と `list_indexed_messages()` は、ユーザーのメッセージを元の部品に戻して返す。表示には `runtime/message_text.py` の `content_text()` を使う。再開したとき、今のモデルが画像を受け取れなければ、画像は文章の印に置き換わる
  - `last_used_at` は、セッションを再開したときと、system以外のメッセージを保存したときに進む。`:cont`、`:logs`、`:sessions prune` などの「新しい順」はこの列で決まる。起動しただけのセッションが先に来ないよう、systemメッセージでは進めない
- 判定プロバイダーの中核: `src/uagent/decision/`
  - `settings.py` は、CLI / GUI / Web / A2Aで共通に、`--decision-provider` > `UAGENT_DECISION_PROVIDER` > メインのプロバイダーごとの既定 > `none` の順で決めます。OpenAIの既定は自社のDecisions API（`gpt-6-luna`）、GeminiはGoogleのDecisions API（`gemini-decision-1`）、Alibaba Cloud / QwenはAlibabaのSystem Oneアダプター（ワークスペースIDとAPIキーが必要）です。`UAGENT_DECISION_PROVIDER` で明示的に変えられます。`auto` は、`UAGENT_DECISION_MODEL` と任意の `UAGENT_DECISION_MODEL_PROVIDER` で、カタログのモデルを振り分けます。Azureは、`auto` を通してMicrosoft Foundryの `Microsoft-Decision-1.1` を使います。Azure OpenAIとFoundryではエンドポイントが違うため、セットアップでFoundryのエンドポイントとデプロイ名を尋ねます。メインのプロバイダーが `vllm` のときは、設定済みのvLLMのベースURLと判定モデル名（`UAGENT_DECISION_OPENAI_DEPNAME` か `UAGENT_DECISION_VLLM_DEPNAME`）があれば、`UAGENT_DECISION_PROVIDER` がなくても対応するDecisionsアダプターを選びます。明示的な `none` は常に無効にします。
  - `models.py` と `base.py` は、プロバイダーに依存しない型付きの判定要求・結果と、共通のプロトコルを定義します。
  - `registry.py` は、明示的に選ばれたアダプターだけを遅延importします。`none` は有効なプロバイダーなしを返し、importも初期化もしません。
  - `openai.py` は、OpenAI本体のDecisions APIと、互換の独自エンドポイントに対応します。`UAGENT_PROVIDER=vllm` で `UAGENT_DECISION_OPENAI_BASE_URL` の指定がないときは、`UAGENT_VLLM_BASE_URL` を引き継ぎます。判定モデルは `UAGENT_DECISION_OPENAI_DEPNAME` で設定します。独自エンドポイントでは認証を省けます。保存済みや全体のOpenAIのキーは、`UAGENT_DECISION_OPENAI_API_KEY` を明示しない限り送りません。
  - `vllm.py` は、OpenAI Decisions APIを実装したvLLMサーバー用に、専用のプロバイダー名 `vllm` を提供します。`UAGENT_DECISION_VLLM_DEPNAME`、`UAGENT_DECISION_VLLM_BASE_URL`（または `UAGENT_VLLM_BASE_URL`）を使い、`UAGENT_DECISION_VLLM_API_KEY` は明示したときだけ送ります。
  - `cloudflare.py` は、Cloudflare Workers AI Clefのアダプターです（オプトイン、`httpx` を使用）。アカウント単位の `/ai/run/{model}` を呼び、UAGの `boolean/choice/score` を `noul/choice/score` の質問形式に変えます。`UAGENT_DECISION_CLOUDFLARE_MODEL`、`UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID`、`UAGENT_DECISION_CLOUDFLARE_API_TOKEN`、`UAGENT_DECISION_CLOUDFLARE_BASE_URL` を読むのは、Cloudflareの経路だけです。既定のモデルは `@cf/cloudflare/clef` で、`clef-flash` と `clef-omni` も選べます。メディアの入力は、共通の `DecisionRequest` ではまだ表せません。
  - `typesafe.py` は、TypeSafe / JevのSystem Oneアダプターです（`httpx` を使用）。`alibaba.py` は、その要求と応答の変換を、Alibaba Model StudioのSystem One互換の `decision-model` と `decision-model-preview` に使います。設定は `UAGENT_DECISION_ALIBABA_DEPNAME`、`UAGENT_DECISION_ALIBABA_API_KEY`（`UAGENT_ALIBABA_API_KEY` / `DASHSCOPE_API_KEY` も可）と、完全な `UAGENT_DECISION_ALIBABA_ENDPOINT`、または `UAGENT_DECISION_ALIBABA_WORKSPACE_ID` と任意の `UAGENT_DECISION_ALIBABA_REGION`（既定 `ap-southeast-1`）です。
  - `catalog.py` は、メタデータによる振り分けです（オプトイン）。OpenAI Decisions、OpenRouter Decisions、TypeSafe / System One、PerplexityのSystem One互換、Microsoft FoundryのSystem Oneの各エンドポイントについて、llmcapaのエンドポイント、プロトコル、互換性の情報を使います。Microsoftは、完全なエンドポイントか `UAGENT_DECISION_API_KEY` がなければ、`UAGENT_AZURE_BASE_URL` / `AZURE_ENDPOINT` とAzureのAPIキーを使います。知らないプロトコルは安全側で拒否します。OpenAI互換のChat Completionsの判定応答は、まだ変換しません。
  - `openrouter.py` は、OpenRouterのDecisions APIの経路です（`httpx` を使用）。既定は `~typesafe/jev-latest` で、`/api/alpha/decisions` を呼び、通常のOpenRouterのAPIキーを使い回せます。
  - `google.py` は、Google本体のGemini Decisions API（`POST /v1beta/decisions`）です。既定は `gemini-decision-1` で、UAGの真偽、選択、点数の質問をGoogleの `noul` / `choice` / `score` に変えます。文書化された判定の能力をllmcapaで確かめ、知らない独自モデルは許可します。[GoogleのDecisions APIガイド](https://aistudio.google.com/docs/decisions-api)を参照してください。
  - `laya.py` は、ローカルのLayaアダプターです（オプトイン）。任意の `laya` パッケージと `Router` は、最初の `decide()` で読み込みます。`UAGENT_DECISION_LAYA_DEPNAME` の既定は `laya-multilingual`、`UAGENT_DECISION_LAYA_DEVICE` の既定は `auto` です。実行環境は `pip install "uag[decision-laya]"` で入ります。
- **Providers**: `src/uagent/providers/util_providers.py`
  - 環境変数に基づきクライアント生成（Azure/OpenAI/Bedrock/OpenRouter/Perplexity Router/Ollama/Gemini/Vertex AI/Grok/Claude/NVIDIA/DeepSeek/Z.AI/Alibaba/Moonshot/MiMo/LM Studio/MiniMax/Sakana/Sakura/Novita/Together/Vercel 等）
  - プロバイダキーの一覧は `src/uagent/providers/provider_caps.py` の `ALL_PROVIDERS` で一元管理。
    `detect_provider()` と `env_validate.py` はそこから参照する。追加時は `ALL_PROVIDERS` に追記すること。
  - 新しいプロバイダーを足すときは、`provider_caps.py`（`ALL_PROVIDERS` に追加）、`setup_cli.py`（PROVIDERS / PROVIDER_FIELDS）、`util_providers.py`（get_model_name / make_client）、`providers/provider_caps.py`（`_TEMPERATURE_ENV_NAMES`）、`providers/runtime_registry.py`（ランタイム）、`runtime/runtime_banner.py`（バナーの表示）を変えます。
- 共通の補助関数（コマンド、コールバックの注入、メッセージの組み立てなど）: `src/uagent/util_tools.py`
  - **`:auto <目標> [--max-rounds N]`** — 複数ラウンドの自動実行
    - 目標を、LLMのラウンドを繰り返して進めます。各ラウンドは、続きの問い合わせ（ステップA）と、レビュアーの判定（ステップB）です。
    - `uag_setup` で `none`、`auto`、`cloudflare`、`vllm`、`typesafe`、`alibaba`、`openrouter`、`openai`、`google`、`laya` を設定でき、プロバイダーごとの判定の設定を、生成する環境に書き込みます。
    - Layaを選ぶと、`uag_setup` は共通の `UAGENT_AUTO_INSTALL=allow|prompt|off` の方針に従って、任意の `laya` を入れようとします。モデルの読み込みは最初の推論まで遅らせます。セットアップで入れられなかったときは、最初の利用時に再試行します。
    - `UAGENT_DECISION_PROVIDER=none` では、判定にメインの問い合わせと同じプロバイダーと経路を使います（`run_llm_rounds(judgment_mode=True)`。Responses APIにも対応）。
    - `auto`、`cloudflare`、`typesafe`、`alibaba`、`openrouter`、`openai`、`google`、`laya`、`vllm` では、まず型付きの `COMPLETE / CONTINUE` の判定を求めます。プロバイダーの失敗や不正な出力では、既存のLLMレビュアーに切り替えます。確信度は記録するだけで、しきい値には使いません。
    - **終了のしかた:**
      - F12を押すと、現在のLLMの応答を中断し、Auto-pilotを止めます。以前のキーとの互換や `:auto resume` はありません。
      - レビュアーが `COMPLETE` を返すと止まります。
      - `--max-rounds N`（既定10）に達すると止まります。
      - `:auto off` で止めます。
    - 主な関数: `_handle_cmd_auto()`、`_run_auto_pilot_loop()`、`_ask_reviewer_judgment()`（`util_tools.py` から使えます）
    - ラウンドの処理: `uagent_llm.py` の `_run_one_round()` と `run_llm_rounds(judgment_mode=...)`
    - 状態のフラグ: `core.auto_pilot_active`、`core.auto_pilot_exit_requested`、`core.auto_pilot_round`、`core.auto_pilot_max_rounds`、`core.auto_pilot_goal`
    - 共通の制御ループ: `src/uagent/runtime/agent_loop.py` が、プロバイダーに依存しない判定、継続、完了、ラウンド上限の流れを持ちます。Auto-pilotは、判定、続きの実行、UI、観測のコールバックを渡します。
    - 共通の完了判定: `src/uagent/decision/goal_completion.py` が、判定プロバイダー用の、型付きの目標達成の要求と結果を持ちます。Auto-pilotは、上限付きの状態、テレメトリー、LLMへの切り替え方針を渡します。サブエージェントも同じ判定を使えます。
    - サブエージェントの自律実行: `src/uagent/runtime/sub_agent_autonomy.py` は、Auto-pilotと同じ完了の優先順位（正規表現 → 任意の目印 → 判定プロバイダー → LLM）を使います。`run_sub_agent` では `max_tool_turns` と `max_agent_rounds` が別々です。
    - サブエージェントの連鎖の確認: `run_sub_agent_chain` は、どの作業ステップにもレビュアーを付けられます。`retry` は、承認されるか再試行の上限に達するまで、具体的な指摘を作業側に戻します。
    - 複数の変更を同時に: `parallel_edits` は、独立した2〜4個の変更を、それぞれ専用のGitワークツリーとエージェントで同時に行い、終わったらユーザーのファイルに反映してワークツリーを消します（`src/uagent/runtime/worktree_task.py`）。使うかどうかはモデルが判断します。重なった変更と終わらなかった変更は反映せず、差分をメインのエージェントに渡します。詳しくは [`docs/MULTI_AGENT_RUNTIME.md`](../../../docs/MULTI_AGENT_RUNTIME.md) を見てください。
    - サブエージェントの並列グループ: 空でない `parallel_group` が同じ、連続するステップを同時に実行します。ContextVarを引き継ぎ、結果は入力順に並べ、ストアへの公開は全員が終わるまで待ちます。兄弟間の依存を検証し、ワーカー数に上限があります。実行中のサブエージェントは処理中の参照数を共有し、各グループは全員が終わるまで進行役の枠を持つので、ワーカーの入れ替わりの間でもホストから割り込めます。Webのルームと表示言語はContextVarで引き継ぎます。Webの `human_ask` の確認はルームごとに1件ずつ、CLI / GUIでは確認の入力欄が1つなのでプロセス全体で1件ずつ処理します。
- 起動時の初期化: `src/uagent/runtime/runtime_init.py`（互換のための再エクスポート）
  - `src/uagent/runtime/runtime_workdir.py`: `decide_workdir()` / `apply_workdir()`
  - `src/uagent/runtime/runtime_banner.py`: `build_startup_banner()`
  - `src/uagent/runtime/runtime_env.py`: `validate_or_exit_startup_env(context=...)`
  - `src/uagent/runtime/runtime_memory.py`: `append_long_memory_system_messages()`
- ポリシーの閲覧: `src/uagent/runtime/policy_view.py` の `build_policy_view()` は、設定中の企業向けポリシーを管理ツール向けに返します。ファイルの作成、変更、適用は行いません。ファイルがない場合や壊れている場合は `state` で示し、URLルールの秘密を伏せ、効果のない設定を警告として返します。

実装の補足:

- `runtime/runtime_init.py` は、`.env` と `.env.sec` を読む `load_dotenv_custom()` と `reload_dotenv_custom()` を提供します。
- `.env` を先に読み、続いて `.env.sec` を、`.uagent.key` があれば使って復号して読みます。
- 起動時には早い段階で読みますが、CLIではworkdirを決めた後にもう一度読めます。新しく作った `.env.sec` が、再起動なしで効きます。
- 起動の順序に影響する動作です。再読み込みの経路を意図して使う場合を除き、import後のcwdや秘密ファイルの変更に頼らないでください。
- 起動時の `.env.sec` の同期は確認を求めません。食い違いがあれば現在の `UAGENT_*` の値で更新し、`.env.sec` がなければその値から作ります。
- 復号できなかった `.env.sec` は、同期でも設定の保存でも書き直しません（`runtime_env.EnvsecUnreadableError`）。そこにしかない設定が消えるためです。セットアップは、置き換える前に `.env.sec.old1` などの名前で残します。書き直すときは、`UAGENT_*` 以外の項目とコメントを残します。

関連する文書:

- ツールの開発: `src/uagent/docs/DEVELOP_TOOL.md`
- ホスト側のi18n: `src/uagent/docs/DEVELOP_I18N.md`（コンパイル: `python scripts/compile_locales.py`、品質の確認: `python scripts/po_qc_summary.py`）
- Auto-pilot（`:auto`）: `src/uagent/docs/AUTO_REVIEW.md`
- WebのMemoryの資源の寿命: `src/uagent/docs/WEB_MEMORY_RESOURCE_LIFETIME.md`
- 利用者向けのMemory / Webの本人確認: `docs/MEMORY.ja.md`、`docs/WEB_IDENTITY_MEMORY.ja.md`
- 利用者向けの `:auto` の説明: `docs/README_AUTO.ja.md`（英語版は `docs/README_AUTO.md`）

______________________________________________________________________

## 2. 実行の流れ

1. エントリポイント（`uag` / `uagg` / `uagw`）のどれかを起動します。
1. 起動時の初期化（`runtime/runtime_init.py`）:
   - workdirを決める（`--workdir/-C`、`UAGENT_WORKDIR`、カレントディレクトリ）
   - 必要ならディレクトリを作り、`chdir` する
   - 起動バナーを作って表示する
   - `python-dotenv` が使えれば、カレントディレクトリの `.env` と `.env.sec` を読む
1. `src/uagent/tools/` から（任意で外部ディレクトリからも）ツールのプラグインを読み込みます。
1. 環境変数をもとに、プロバイダーのクライアントを作ります（`util_providers.make_client`）。
   - OpenAI互換のローカルのエンドポイント（vLLMを含む）は、プロバイダーが別の方式を明示していない限り、Chat Completionsのアダプターを使います。vLLMでは、サーバーが提供するモデルIDの設定が必要です。vLLMでResponsesを明示的に有効にすると、各ラウンドで全履歴を送ります。互換エンドポイントではツール呼び出しが繰り返されることがあるため、`previous_response_id` による継続は無効です。
   - muse-inferenceは、対応していない項目を含む要求を拒否します。そのため `providers/llm_muse_inference.py` で、要求のたびに推論レベルを変換し、履歴の画像とツール引数を整えます。
1. UIのループ（CLI / GUI / Web）が入力を受け取り、イベントをキューに入れます。
1. `uagent_llm.run_llm_rounds()` でLLMのラウンドを実行します。
   - ツール呼び出しが返れば、実行して結果を追加します。
   - レート制限の再試行と待ち時間は `llm_errors.py` にあります。
   - Foundry Localの進行状況の表示は、そのプロバイダーのモジュールで決め、任意の `RoundOrchestrator` のイベントの観測者を通して届けます。表示するのは、観測できる推論、出力、ツール呼び出しの段階です。モデルが本文に `<think>` の境界を出した場合は状態だけを変え、中の文章は公開しません。

### Gemini / Vertex API mode

`UAGENT_GEMINI_API_MODE` は `gemini` と `vertexai` のメインチャット経路を明示的に上書きします。未設定時は `gemini_api_mode(model, provider)` が、llmcapaで該当モデル・プロバイダーの `interactions_api` 対応が確認できた場合のみInteractionsを選択し、不明・非対応なら従来の `generate_content` を使います。Interactionsを明示指定しても、カタログ上で非対応のモデルは拒否します。Vertex AI の Express モード（APIキーがあり `UAGENT_VERTEXAI_PROJECT` / `GOOGLE_CLOUD_PROJECT` がない状態）では、この変数でInteractionsを指定しても常に `generate_content` を使います。Interactions API はプロジェクト付きのパスが必要で、SDK は代わりに `/v1beta1/interactions` へ送って404になるためです（判定は `providers/util_providers.py` の `vertexai_express_mode()`）。Interactionsは `providers/llm_gemini_interactions.py` にディスパッチし、`store=false` のステートレス要求でUAGの会話履歴を送ります。思考署名やツール呼び出し履歴を再送できるよう、Interactionsの生ステップをassistantメッセージの `_gemini_content` に保持します。アダプターは Interactions API の改訂 `2026-05-20`（2026年5月26日からの既定）の `steps` 形式の応答を読み、すべての `interactions.create` で公式に記載された `Api-Revision: 2026-05-20` ヘッダーを付けて、その改訂に固定します（`_INTERACTIONS_API_REVISION`。Gemini API と Vertex AI の両方）。Google が既定の改訂を変えても、応答の形は変わりません。google-genai がこのヘッダーを付けるのは Live の Interactions だけです。新しい改訂へは、応答の読み取りと一緒に、意図して移ります。このモードではGenerateContent用キャッシュを作成も削除もせず（`llm_message_helpers._init_gemini_cache()`）、ストリーミングが有効でもAPI応答完了後に既存コールバック経由で一括表示します。

______________________________________________________________________

## 3. ツールの仕組み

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

### 3.2 コールバックの注入（ホスト → ツール）

ツールは、ホストの機能（処理中の表示の更新、`human_ask` の同期、環境変数へのアクセス）を必要とすることがあります。`util_tools.init_tools_callbacks(core)` が、ツールの実行環境にコールバックを注入します（`tools.init_callbacks`）。ツールは、この仕組みでCLIの標準入力のループと状態を共有します。特に `human_ask` が使います。

### 3.3 LLM に渡す tool specs

- `tools.get_tool_specs()` は、LLMへ送信するツール定義を返す
- 互換性のため、関数名を top-level `name` にミラーする場合がある
- `function.system_prompt` のような拡張フィールドは LLM送信時に削除される

### 3.5 ツールのトレース出力

既定（`UAGENT_SHOW_TOOL_RESULTS=2`）では、ツールの実行前に、翻訳済みの操作の行を標準出力に表示します。`TOOL_DESCRIBER` を持つツールは自分で行を作り、ほかのツールは操作と主な対象の短い要約を使います。自由形式の内容はサイズで表し、秘密情報はマスクします。CLIのモード2の表示は木の形です。操作の行の下に引数の内容、その下に上限付きの結果の要約が続きます。結果は、直前に表示した呼び出しのものならその下に入れ子にし、そうでなければツール名を付けた独立の行にします（並列実行のとき）。

CLIとWebの内容の欄では、パッチを色付きの差分で200行まで、ほかの長い引数を先頭の20行まで表示し、省いた行数を添えます。秘密情報はマスクします。環境変数、ヘッダー、鍵、エンコード済みのデータ、ログイン用のコード、`secrets` ツールに渡す文章は、サイズだけを表示します。リモートの進行状況にも送る操作の文には、内容を入れません。モード `0` は従来の `[TOOL] 2025-... name=<tool> args=<masked-json>` に戻し、モード `1` は実行後に上限付きの結果の要約を加えます。

GUI/Web では、結果要約の行がホストのメッセージ表示ではツールメッセージの代わりになります。ただし、生成画像のように結果が `attachments` を持つものは例外で、ツールメッセージ自体も記録します。ホストが添付をインライン表示するためで、要約行では運べないからです。

Web クライアントへ渡す添付は、サーバー側のパスではなくバイト列そのものです。`_enrich_message_attachments`（`web_impl/helpers.py`）は、送り出す添付の項目を、画像・音声・その他のファイルの区別なく `data_url` にそろえます（項目が持つ base64、無ければファイルのバイト列を、画像の data URL と同じ 10 MB の上限で読む）。項目の `path` / `saved_path` / `file_path` は落とし、`name` が無ければファイル名から補います。相対パスはサーバーのプロセスの作業ディレクトリではなく、ルームの基点ディレクトリ（`/local-file` と同じ基点）から解決するので、別の場所にあるルームでも自分のファイルを読めます。バイト列を用意できない項目もパスは残さず、クライアントは名前だけを表示します。

全画面のCLI表示では、並列実行の結果の行を、それぞれの呼び出しのまとまりの末尾に差し込みます。結果は必ず自分の呼び出しの下に入ります。トレースは呼び出しごとに文書のしおり（世代と文字の位置）を記録し、LLMのツール呼び出しIDで結果と対応付けます。`OutputDocument.insert_line_at` が行を差し込み、表示を作り直すために世代を進めます。文書の途中の変更（切り詰めやスナップショットの置き換え）でしおりが無効になったときは、独立した行を末尾に足します。差し込みのできない通常の出力でも同じです。

全画面表示の推論の文章は、文書を変えずに、投影の側で表示を決めます。処理中のターンの末尾で流れている間は、最後の8行を小さな枠に表示します。確定すると（次の部分が届くか、ターンが終わると）、行数を付けた見出し1行にたたみます。見出しをクリックすると全文が開き、もう一度クリックするとたたみます。開閉の状態は表示だけのもので、文書の世代が変わるとリセットします。

トレースの行の日時はオプトインで、`UAGENT_TOOL_TRACE_TIMESTAMP=1` のときだけ表示します。

ツールは `TOOL_WARNING` を持てます。呼び出しごとに警告の行を返す関数で、警告がなければ `""` を返します。たとえば、制限を外した危険なgitの操作や、料金が発生する購入です。警告は操作の行の下、引数の詳細の上に、黄色の独立した行で表示します（種類は `tool_warning`）。結果の行は、成功が緑、失敗が赤です（`tool_success` / `tool_failure`）。書き込みやパッチの成功では、引数から求めた行数の変化（`+N -M`）も表示します。1秒以上かかった呼び出しでは、経過時間（`(2.5s)`）も表示します。これは結果を表示した時刻ではなく、呼び出しが終わった時刻までの時間です。`UAGENT_TOOL_ARGS=full` では、引数の値を要約せずに全部表示します。どちらでも秘密情報はマスクします。

ツールは、拡張フラグ `TOOL_SPEC['function']['x_scheck']['emit_tool_trace'] = False` でトレースを抑えられます。`human_ask` は、これを使ってすべてのモードでトレースを出しません。`TOOL_DESCRIBER` の契約は `DEVELOP_TOOL.md` の3.4.1を参照してください。

### 3.5.1 大きなツール結果のArtifact化

`UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS`（既定: `100000`）を超える文章のツール結果は、`<state-dir>/artifacts/`（通常は `~/.uag/artifacts/`）の下に保存します。LLMには、全体の代わりに上限付きのプレビューと `artifact://...` の参照を渡します。保存には、使えれば現在のセッションストアを使い、書き込む前に一般的な認証情報の値を伏せ字にします。

### 3.5.2 ツール結果の保存の上限

SessionStoreの保存の境界は、ツール結果のレコード1件を、UTF-8で512 KiBまでに制限します。`metadata_json` は8 KiB、保存する要約は4 KiBまでです。上限は保存用のコピーにかかり、進行中のやり取りで使うメモリ上の結果は、この境界では切り詰めません。

書き込む前に、保存する内容を再帰的に処理します。認証情報らしい項目と文中の値を伏せ字にし、バイナリは上限付きの省略の印に置き換えます。短くする必要があるときも、保存する履歴は正しいJSONのままで、`_uagent_persisted_history: "truncated"`（残せないときは `"omitted"`）が付きます。メタデータを短くしたときの印は `_uagent_metadata_truncated: true` です。元の履歴の大きさを記録し、`artifact_ref` があれば残すので、呼び出し側はArtifactの経路で全体を取得できます。既存の保存済みのレコードとArtifactは、さかのぼって書き換えません。

読み取り専用の `artifact_read` ツールは、ArtifactのIDか参照を受け取り、上限付きの行の範囲を返します。現在のセッションのArtifactだけを読めます。これにより、Artifactの取得はプロバイダーに依存せず、プロバイダーのアダプターに知らないメタデータの項目が渡ることもありません。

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

構造に関わるスキーマの変更は `PRAGMA user_version` で版を管理し、古いストアを最初に開いたときに、1つのトランザクションで1回だけ適用します。版1では、`tool_calls` と `tool_results` を、主キー `(session_id, call_id)` と `(session_id, result_id)` で作り直しました。プロバイダーや取り込みが付けるIDは、1つの会話の中でしか一意でないためです。ストア全体のキーでは、IDを使い回した2つ目のセッションのLLMのラウンドが中断していました。作り直しには新規のストアと同じDDLの定数を使うので、両者がずれることはありません。その後で補助的な保存に失敗したときは、やり取りを失敗させずに、ログのコールバックがその実行の残りの間SQLiteへの書き込みを止め、そのことを知らせます。

### 3.5.3 実行の途中経過（ストリーミング、バックグラウンド、自動スライス）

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
- A2A では、`background: true` で始めたコマンドは会話（contextId。AG-UI
  では threadId。`a2a/background_commands.py`）に属します。ターンは会話を
  通知の届け先として結び付けます（`exec_background.bind_notice_sink`）。
  実行中にコマンドが終わると、実行を締める前にもう 1 ターン動かし、
  LLM へ通知します。まだ動いているコマンドは、終わらないサーバーかも
  しれないので待ちません。その終了は、同じ会話の次の実行の始めに LLM へ
  伝えます。AG-UI のクライアントには、コマンドが終わると
  `background_command` という CUSTOM イベントが届きます（実行中でなければ
  次の実行の始め）。まだ動いているコマンドは、RUN_FINISHED の
  `backgroundCommands` に入ります。

フォアグラウンド実行中は、新しい出力行がツールトレースの下にも表示
されます（末尾行のみ、ANSI 除去）。この表示は `tools/_trace.py` 経由の
ベストエフォートで、実行には影響しません。`exec_poll` で取得した

### 3.6 ツールレベル

- **ツールレベル (`tool_level`)**: `TOOL_SPEC` に指定してロードを制御します。`-1` は無効、`0` は有効、`1` は条件付きロード（デフォルト無効）です。

### 3.6.1 ツールなしのモード（`UAGENT_USE_TOOL` / `:tools on/off`）

- **環境変数**: `UAGENT_USE_TOOL=0`（`false` / `no` / `off` も可）で、起動時からLLMへのツール送信を止めます。すべてのプロバイダー（OpenAI / Azure、Gemini / Vertex AI、Claude、DeepSeek / Z.AI）に対応します。
- **CLI引数**: `--use-tool` / `--no-use-tool`（CLI / GUI / Web / A2A共通）。指定すると `UAGENT_USE_TOOL` より優先します。どちらもなければ、環境変数か既定（有効）を使います。
- **実行中の切り替え（CLI）**: `:tools on` で有効、`:tools off` で無効にします。次のLLMのラウンドから効きます。
- **実行中の切り替え（Web）**: `GET /api/tools-enabled` で状態を返し、`POST /api/tools-enabled` に `{"enabled": true/false}` を送ると切り替えます（処理中は拒否）。
- **実装**: 実行時のフラグは `core.tools_enabled`（真偽値、既定は `True`）です。すべてのエントリポイントで、起動時に `UAGENT_USE_TOOL` から設定し、`uagent_llm.run_llm_rounds()` が毎ラウンド `getattr(_core_module, "tools_enabled", True)` で読みます。
- **Web設定カタログ**: `GET /api/settings/catalog` は `{"ok": true, "settings": [...]}` を返し、既知の `UAGENT_*` 設定を1件ずつ並べます（認証済みの利用者なら取得できます）。各項目には `name`、種類 `kind`（`bool` / `number` / `enum` / `secret` / `string`）、`group`、`default`、`is_set`、`restart_required` が入り、秘密でない項目には現在の `value` も入ります。`UAGENT_PROVIDER` には選択肢 `choices`（`ALL_PROVIDERS`）も付きます。
- `POST /api/settings/catalog` は `{"name": ..., "value": ...}` を受け付けます（管理者のみ。`value` が `null` のときは設定を消します）。カタログで検証し（不明な名前、数値の形式、選択肢への一致。不正な場合はHTTP 400）、`os.environ` を更新して、CLIの `:env set` / `:env save` と同じ `save_uagent_envsec()` で保存します。戻り値は `{"ok": true, "setting": ...}` です。保存に失敗したときは `os.environ` の前の値に戻すので、拒否された編集が保存されていない実行時変更として残ることはありません。
- カタログは保存された登録情報ではなく、実行時に作ります。`web_impl/settings_catalog.py` が `get_known_uagent_env_keys()`（`:env` の元になるソース走査）とプロセス環境にあるキーを合わせ、種類と既定値は呼び出し側のリテラル既定値と `_env_bool` / `_env_int` / `_env_float` から取るので、コードとずれることはありません。数値の項目には、利用側が `int(...)` で読む場合に `integer: true` も付きます（呼び出し側の `int()` / `float()` 変換と int / float ヘルパー呼び出しから判定）。整数の設定は整数として検証するので、`int()` で読めない `1.5` や `1e3` のような書き方は拒否します。数値リテラルの既定値は全体を読み、桁区切りの `_` を取り除いて報告します（`100_000` は `100000` になります）。
- 秘密の項目と実行時専用キー: `SECRET_RE`（`API_KEY|AUTH_KEY|ACCESS_KEY|ACCESS_TOKEN|_TOKEN$|TOKEN_IDENTITIES|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL`。uag-settings のパターンに `AUTH_KEY` / `ACCESS_KEY` を足して、`UAGENT_DEEPL_AUTH_KEY` のような認証情報も対象にし、`TOKEN_IDENTITIES` を足して `UAGENT_TOKEN_IDENTITIES` も対象にします）に合うキーは `secret` 種類で、値は絶対に返しません（`is_set` だけ）。書き込みは書き込み専用です。`_RUNTIME_ONLY_UAGENT_KEYS` のキーは読み取り専用（`runtime_only: true`）で書き込みを拒否します。`save_uagent_envsec()` が保存済みファイルの値をそのまま残すため、編集しても保存に残らず、黙って効かなくなるからです。
- 再起動の扱い: 環境変数の設定は起動時に読まれるため、全項目が `restart_required: true` で、保存した変更は次回起動時に効きます。設定タブにもその旨を表示します。`/api/tools-enabled` と違い、実行中の書き込みでもターンを邪魔しないため、実行中チェックはありません（`:env set` と同じ）。

### 3.6.2 GPT-5.4+ / Responses API のツール送信フロー

`UAGENT_RESPONSES=1` かつ OpenAI/Azure + GPT-5.4+ の場合、ツール送信方法が変わります:

**デフォルト (native mode)**: 全ツールをサーバに送信し、サーバ側 `tool_search` が絞り込みます。管理ツール(`tool_catalog`/`tool_load`/`unload_tool`)も含まれます。対象の OpenAI/Azure Responses リクエストには `context_management: [{"type":"compaction","compact_threshold":...}]` を明示的に付け、閾値にはローカルの auto-shrink と同じ値を使います。対象かどうか（`is_server_side_compaction_enabled`）は、まず `responses_manager.py` のプロバイダ表で、その経路がコンパクションを送れるか（OpenAI と Azure だけ）を見ます。その中では、llmcapa がモデルを知っていれば llmcapa が決め（`server_compaction_forms` に `"threshold"` が必要）、llmcapa にコンパクションの情報が無いモデル（独自の名前を付けた Azure のデプロイなど）はプロバイダの既定のままです。つまり llmcapa はモデルごとに止めることはできても、経路が対応していないプロバイダで動かすことはありません。3つの呼び出し箇所（リクエスト、ローカルの auto-shrink を飛ばす判定、構造化 auto-shrink の投影）はどれも同じ `depname` を渡すので、判定は必ずそろいます。有効化後は、入力トークン数が閾値を超えたときにサーバ側で自動圧縮されます。この経路では `/responses/compact` を別途呼び出しません。なお、プロバイダが構造化エラー `context_length_exceeded` を返した場合、UAG は古い履歴を削ったうえで最新のユーザー要求を保持し、最大1回だけ再試行します。永続化された会話履歴は変更しません。

**`UAGENT_GPT54_TOOL_SEARCH=legacy`**: クライアント側で `_select_tool_specs_legacy()` がツールを絞り込みます。初期は `tool_catalog`/`tool_load`/`unload_tool`/`human_ask` のみ送信され、LLM が `tool_catalog` で発見 → `tool_load` で動的ロードします。

**`UAGENT_GPT54_TOOL_SEARCH=native`**（明示指定）: デフォルトと同じですが、管理ツールが除外されます。`_should_preload_lazy_specs()` が True になり、サーバー側の絞り込み用に利用可能なツール定義が登録されます。

**Gemini/Vertex Interactions Tool Retrieval**: 選択中のモデルについて llmcapa が `tool_search` を肯定し、Gemini API モードが `interactions` の場合、UAG は `{"type":"tool_search"}` と `defer_loading: true` を付けた関数定義を送ります。スキーマはプロバイダ側が必要時に取得しますが、関数の実行は通常の権限チェックを通して UAG が行います。能力情報が不明なら既存の `tool_catalog` フローを使います。`UAGENT_GPT54_TOOL_SEARCH` とは独立しています。Provider extra は `google-genai[httpx]>=3.9.0,<4` を使用します。SDK 3.x の既定が `v1` のため、Gemini Developer API の Tool Retrieval では `v1beta` を明示します。

**Anthropic Messages の Tool Search**: 選択中の Claude モデルについて、llmcapa が Messages API 上のサーバー側 `tool_search` を肯定した場合、公式の `tool_search_tool_bm25_20251119` と登録済みツール定義を送りますが、冗長な管理用ブートストラップの `tool_catalog` / `tool_load` / `unload_tool` は除外します。遅延定義には `defer_loading: true` を付け、よく使うツールの一部は即時利用できる状態にします。`server_tool_use` / `tool_search_tool_result` を含む Anthropic の応答ブロックはそのまま履歴に保持して次のリクエストへ再送し、発見された通常の `tool_use` は従来どおり UAG の権限チェックを通して実行します。能力情報が不明なら既存フローにフォールバックします。`UAGENT_ANTHROPIC_TOOL_SEARCH` は `native`（デフォルト、BM25 優先）、`bm25`、`regex`、`off` を指定できます。選択された形式も llmcapa の能力情報で検証します。

**Anthropic のプロンプトキャッシュ**: 直接の Claude 経路でのみ、UAG は安定した明示ブレークポイントを2つ置きます。最後の通常のツール定義とシステムブロックです。あわせてトップレベルの自動 `cache_control` も送り、そのブレークポイントが毎回最後のキャッシュ可能ブロックへ移るため、伸びていく会話もキャッシュから読まれます。互換ゲートウェイにはこれらの指令を送らず、各ゲートウェイ自身のキャッシュ方針に従います。トップレベルの指令を拒否された場合は、自動キャッシングなしで1回だけ再試行します。`UAGENT_CLAUDE_CACHE_TTL` は2つの安定ブレークポイントの TTL を選びます。既定は両方とも1時間キャッシュです。サーバー側ツール検索ではツール定義は固定の一式で送られるため前の部分が安定し、長めの保持で対話の5分を超える間隔もカバーできます。長い TTL を短い TTL の後ろには置けないため、2つの層は同じ TTL を使います。`5m` を設定すると両方とも5分の ephemeral キャッシュになり、それ以外の値は既定の1時間のままです。長い TTL のエントリは短い TTL より前に置く必要があるため、自動ブレークポイントは常に5分のままです。

**Anthropic のサーバーコンパクション**: 直接の Claude 経路では、オンデマンドコンパクションに対応するモデル（llmcapa がそのモデルを知っていれば llmcapa が決める。`server_compaction_forms` に `"on_demand"` があるかを `llmcapa_util.server_compaction_forms` で見る。知らなければ `_claude_on_demand_compaction_by_name` のモデル名の規則で決める。規則は Fable 5 以降、Mythos 5 以降、Opus 4.6 以降 / 5 以降、Sonnet 4.6 以降 / 5 以降、Haiku 5.5 以降）で、Anthropic のサーバー側コンパクション（ベータ `compact-2026-09-04`）を使います。セッションが新しいユーザーターンで再開したとき、間隔が `UAGENT_CLAUDE_COMPACTION_IDLE_MIN` 分（既定10分）以上空いていて、変換後の履歴が推定 `UAGENT_CLAUDE_COMPACTION_MIN_TOKENS` トークン（既定50000）以上ある場合、UAG はまず履歴だけを別の要約リクエストで送り、返ってきた署名付き compaction ブロックに置き換えます。ブロックは、置き換えたメッセージの指紋と一緒にセッションストア（`server_compaction_states` の provider `claude`）へそのまま保存され、履歴の先頭がそのメッセージの間は後のターンでも使い続けます。履歴が一致しなくなった場合や、API がブロックを拒否した場合は、ブロックを捨てて履歴全体を送ります。ツールのループの途中ではコンパクションは起きず、要約が失敗したり空だったりした場合は履歴全体でそのまま進みます。無効にするには `UAGENT_CLAUDE_SERVER_COMPACTION=off` を設定します。

**xAI（Grok）のサーバーコンパクション**: Grok の gRPC 経路（`grok_runtime.py`）では、`providers/xai_compaction.py` が xAI のオンデマンドコンパクション（xai_sdk の `client.chat.compact_context`。xAI には自動のしきい値方式がありません）を使います。対象は llmcapa が `"on_demand"` を持つと報告するモデルだけで、モデル名の規則はありません。新しいユーザーターン（ツールのループの途中では起きません）で、それより前の履歴が推定 `UAGENT_XAI_COMPACTION_MIN_TOKENS` トークン（既定50000）以上あり、次のどちらかに当たるとき、UAG はその履歴を圧縮します。セッションが `UAGENT_XAI_COMPACTION_IDLE_MIN` 分（既定10分）以上空いたとき、またはリクエストがモデルの長文脈料金のしきい値（llmcapa の `extra.long_context_threshold_tokens`、`llmcapa_util.long_context_threshold_tokens`）に届きそうなときです。先頭の system メッセージは圧縮せず、圧縮結果はその直後に置きます。圧縮結果は毎回 xai_sdk と同じ形（`encrypted_content` を持つ `ROLE_USER` メッセージ）で組み立て直します。圧縮結果（`{"id", "encrypted_content", "model"}`）は、置き換えたメッセージの指紋と一緒に `server_compaction_states`（provider `grok`）へ保存し、履歴の先頭がそのメッセージのままで、モデルも同じ間は使い続けます。後で条件に当たったときは、新しいターンと一緒に圧縮し直します。圧縮が失敗したり空だったりした場合、履歴の先頭が書き換わった場合、モデルを変えた場合、圧縮結果を使ったリクエストが失敗した場合は、どれも履歴全体を送ります。ローカルの auto-shrink は安全網として残ります。圧縮の呼び出しの使用量は、そのラウンドの使用量に加えます。無効にするには `UAGENT_XAI_SERVER_COMPACTION=off` を設定します。プロバイダの列ができる前のストアにある Claude の行は、`SessionStore` を開いたときに `claude_compaction_states` から `server_compaction_states` へ移します。

**OpenRouter Responses の Tool Search**: Responses API を使用し、llmcapa が選択中モデルのサーバー側 `tool_search` と `regex` variant を肯定した場合、UAG は `{"type":"openrouter:tool_search"}` と `defer_loading: true` を付けたツール定義を送ります。`human_ask` / `calculator` / `fetch_url` / `search_web` / `python_exec` は即時利用可能にし、`tool_catalog` / `tool_load` / `unload_tool` は除外します。ツール実行は従来どおり UAG が行い、通常の権限チェックを通します。応答がステートレスなため、型付き入力項目と生の Responses 出力項目（推論・検索状態を含む）、対応する `function_call_output` を次のリクエストへ再送します。OpenRouter側機能はベータで、現時点では `regex` variant のみです。`UAGENT_OPENROUTER_TOOL_SEARCH` は `native`（既定、llmcapaで対応確認時）、`legacy`、`off` を指定でき、`UAGENT_GPT54_TOOL_SEARCH` とは独立しています。能力情報が不明、または履歴の生出力がない場合は既存フローにフォールバックします。

**OpenRouter Messages の Tool Search**: `UAGENT_OPENROUTER_API=messages` で Anthropic互換 Messages API 経路を選択します。Anthropic SDK の base URL は `https://openrouter.ai/api`（`UAGENT_OPENROUTER_MESSAGES_BASE_URL` で上書き可能）です。llmcapa が Messages のサーバー検索と `regex` を肯定した場合、UAG は `tool_search_tool_regex_20251119` と遅延関数定義を送り、Anthropic形式の応答ブロックをそのまま継続履歴に保持します。ツール実行は UAG の権限チェックを通します。この設定がなければ既存の Chat / Responses API 経路を維持します。

**DeepSeek Responses の client-side Tool Search**: llmcapa が `deepseek-flash` の Responses API 上で client 実行を肯定した場合、UAG は `{"type":"tool_search","execution":"client"}` を送信します。返された `tool_search_call` をローカルの `tool_catalog` 検索に渡し、対応する `tool_search_output` と一致した関数スキーマを履歴へ追加します。実関数の実行は通常の UAG 権限チェックを通します。履歴はステートレスに再送し、`previous_response_id` は使いません。Chat Completionsでは非対応で、llmcapaが非対応とする `deepseek-v4-pro` では有効になりません。`UAGENT_DEEPSEEK_TOOL_SEARCH` は `native`（既定、llmcapaが対応確認時）、`legacy`、`off` を指定でき、GPT-5.4/OpenRouterの設定とは独立しています。

**DeepSeek Messages の Tool Search**: `UAGENT_DEEPSEEK_API=messages` で Anthropic互換 Messages API を選択します。base URL は `https://api.deepseek.com/anthropic`（`UAGENT_DEEPSEEK_MESSAGES_BASE_URL` で上書き可能）です。llmcapa が対応を肯定する `deepseek-flash` では、`tool_catalog` によるローカル検索結果を `tool_reference` ブロックへ変換し、定義済みの遅延ツールを会話中に追加します。発見後の関数実行も UAG が通常の権限チェックを行います。`UAGENT_DEEPSEEK_TOOL_SEARCH=legacy` / `off` で遅延読み込みを無効にできます。`deepseek-v4-pro` は llmcapa が非対応とするため有効になりません。Chat Completions経路は変更しません。

**Meta Responsesのサーバー側ツール検索**: MetaのモデルがResponsesでサーバー実行の `tool_search` に対応するとllmcapaで確認できたとき、UAGは `{"type":"tool_search"}` を送り、すぐ使うもの以外の関数ツールに `defer_loading: true` を付けます。検索はMetaのサーバーで動きます。遅延ツールの名前と説明は見えたまま、引数のスキーマだけを伏せ、APIは読み込んだ定義を、同じ応答の `tool_search_call` / `tool_search_output` で返します。その後のツール呼び出しは通常どおりです。`human_ask`、`calculator`、`fetch_url`、`search_web`、`python_exec` は最初から使え（OpenRouterの経路と同じ組）、クライアントが宣言したツールは遅延しません。返った関数は、通常の権限確認のもとでUAGが実行します。この経路ではクライアント側の検索は使いません。設定は `UAGENT_GPT54_TOOL_SEARCH` を共用します（Meta専用の設定はありません）。`native`（llmcapaで確認できたときの既定）はサーバー側の検索、`legacy` は `tool_catalog` / `tool_load` のやり取り、`off` は通常どおり最初にスキーマを送ります。能力が不明なら、既存の流れに戻します。

**Bedrock の経路**: 既定は Converse API 経路です（`providers/llm_bedrock_converse.py`、boto3 の `bedrock-runtime` クライアント）。boto3 は base 依存ではなく、Bedrock を使うときに遅延インストールされます。リージョンは `UAGENT_BEDROCK_REGION`（なければ `AWS_REGION` / `AWS_DEFAULT_REGION` / 有効な AWS プロファイル）から解決し、資格情報は標準の AWS チェーンを使います。起動時チェックで必須なのはリージョンだけです。`UAGENT_BEDROCK_BASE_URL` を設定するとクライアントの `endpoint_url` として使い（VPC エンドポイントやプロキシ向け。ゲートウェイ形式の `/openai/v1` は取り除きます）、`UAGENT_BEDROCK_API_KEY` を設定すると Bedrock API キーとして、boto3 セッションのトークンプロバイダチェーンに `AWS_BEARER_TOKEN_BEDROCK` の Bearer トークンとして登録します（専用の環境マッピングで保持し、クライアントの Config で `signature_version="bearer"` を固定します。botocore が Bearer 認証を優先するか判定するときに読むのはプロセス環境だけなので、この固定がチェーン内の SigV4 資格情報より Bearer を優先させます。キーはこのクライアントだけに効き、プロセス環境は変えないため、後から作るクライアントは自分の資格情報をそのまま使えます。AWS のアクセスキーがなくても認証できます）。既定のモデル ID は `global.openai.gpt-6-luna`（`UAGENT_BEDROCK_DEPNAME`）です。Converse にはサーバー側ツール検索がないため、ツール発見は selected-schemas に fail-closed します。`UAGENT_BEDROCK_API=messages` で InvokeModel（Messages）経路、`gateway` で OpenAI 互換ゲートウェイ経路を選べます。ゲートウェイ経路では、AWS 公式ホストのベース URL を正規化します。Converse 用に設定した素の `bedrock-runtime` / `bedrock-mantle` のエンドポイントには、OpenAI 互換の面がある `/openai/v1` を補い、`/v1` や `/openai/v1` で終わるベースはそのまま保ち（Mantle では大半のモデルが `/v1`、一部が `/openai/v1` です）、`/openai/v1/responses`、`/openai/v1/chat/completions`、`/v1/responses`、`/v1/chat/completions` で終わる完全なリクエスト URL はベースの形に戻します。それ以外のホストはそのまま使います。プロンプトキャッシュは Converse の `cachePoint` ブロックを使い、Messages 経路と同じ配置にします。システムブロックの後とツール定義の後に固定のブレークポイントを置き、最後のメッセージの末尾に移動するブレークポイントを置いて、伸びていく会話をキャッシュから読めるようにします（ツールなしの補助呼び出しではシステムのブレークポイントだけを残します）。固定のブレークポイントには既定で1時間の TTL（`ttl: "1h"`）を付けます（Messages 経路と同じ）。`UAGENT_BEDROCK_CACHE_TTL=5m` で Bedrock 既定の5分にできます。1時間の TTL を拒否するモデルには既定の TTL で再試行し、cachePoint 自体を拒否するモデルには cachePoint なしで1回だけ再試行します。拒否はモデルごとにプロセス内へ覚え、次回からは最初から対応する設定で送るので、毎ターンの無駄な再試行はしません。llmcapa のプロンプトキャッシュ記録がそのモデルをカバーしている場合は、再試行ではなく記録で決めます。Converse 経路で明示キャッシュに対応していないと記録されたモデル（明示対応が否定されている、`bedrock-runtime` エンドポイントで否定されている、または明示対応が他の API に限定されている）には cachePoint ブロックを一切送らず、対応しているモデルでは TTL を記録の許容値に丸め、ブレークポイントを記録されたフィールドに限ります。記録のないモデルは従来どおり再試行で合わせます。 `UAGENT_BEDROCK_PROMPT_CACHE=0` でこの経路のプロンプトキャッシュを無効にできます。キャッシュの読み書きは usage の `cacheReadInputTokens` / `cacheWriteInputTokens` で返り、Messages 経路と同じキーにそろえて記録します。

**Bedrock Messagesのツール検索**: `UAGENT_BEDROCK_API=messages` で有効にします。UAGは、既定のConverseの代わりに、AnthropicBedrock SDKのクライアント（InvokeModel）でBedrockのClaudeを呼び、AnthropicのMessagesの経路（`provider="bedrock"` を付けた `llm_claude.py`）を使います。リージョンは `UAGENT_BEDROCK_REGION`（なければ `AWS_REGION` / `AWS_DEFAULT_REGION`）です。`UAGENT_BEDROCK_API_KEY` があればSDKに渡し、Bearerトークンとして送ります（SDKは環境の `AWS_BEARER_TOKEN_BEDROCK` も自分で読みます）。キーがなければ、資格情報は標準のAWSのチェーンから取ります。`UAGENT_BEDROCK_BASE_URL` はこの経路では使わず、どちらの設定も起動時の検証では必須ではありません。選んだモデルについて、Messagesでサーバー側の `tool_search` に対応するとllmcapaで確認できたとき（Amazonの記録はInvokeModelだけで、Converseはありません）、`tool_search_tool_bm25_20251119`（指定があればregex版）を送り、すぐ使うもの以外の関数定義を遅延させ、返ったAnthropicの内容のブロックをそのまま再送します。プロンプトキャッシュの指定とサーバー側の圧縮は、Anthropicに直接つなぐときの機能なので、この経路では使いません。`UAGENT_BEDROCK_TOOL_SEARCH` は `native`（既定、BM25を優先）、`bm25`、`regex`、`off` を受け付けます。未設定なら、これまでのBedrockと同じく、共通の `UAGENT_GPT54_TOOL_SEARCH` に従います。

**Bedrock Responsesのクライアント側ツール検索**: ゲートウェイ経路（`UAGENT_BEDROCK_API=gateway`）で、次の2つがそろったときだけ動きます。1つは、`UAGENT_BEDROCK_BASE_URL` のホストが、Bedrock公式のOpenAI互換エンドポイントであることです（FIPS版を含む `bedrock-runtime.<region>.amazonaws.com`、または `bedrock-mantle.<region>.api.aws`。前にプロキシを置くときは `UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1` で明示します）。もう1つは、そのモデルのResponsesでのクライアント実行を、llmcapaが記録していることです（Amazonの記録は、面ごとの実行方法を `extra.execution_by_surface` に持ちます）。UAGは `{"type":"tool_search","execution":"client"}` を送り、すぐ使うもの以外の関数ツールに `defer_loading: true` を付けます。返った `tool_search_call` をローカルのカタログに対応させ、選んだ関数の完全なスキーマを `tool_search_output` で再送します。DeepSeekと同じクライアント側の手順で、会話を平らな文章にするゲートウェイ用の組み立てではなく、標準の構造化したResponsesの組み立てを使います。この経路は状態を持たず、`previous_response_id` を送りません。サーバー側の検索はこのエンドポイントにはなく、対応しているとも扱いません。Claudeのモデル、知らないエンドポイント、記録のないモデルは、選んだスキーマだけを送る安全側の動作のままです。最初に `UAGENT_BEDROCK_TOOL_SEARCH`（Messagesと共用。既定 `native`、`legacy`、`off`）、次に共通の `UAGENT_GPT54_TOOL_SEARCH` を読みます。

**その他のプロバイダ**: 通常の Chat Completions / Responses API パスを使用します。ツールは `tool_catalog` → `tool_load` で個別に発見・動的ロードできます。`UAGENT_GPT54_TOOL_SEARCH` の影響は受けません。

**発見の診断（オプトイン）**: `UAGENT_DEBUG_TOOL_DISCOVERY=1` を設定すると、ツールを送信するラウンドごとに JSON 1 行がログディレクトリの `tool_discovery.jsonl` に追記されます。各行には発見の判定（`mode`、`reason`）、プロバイダ/モデル、`tool_catalog` が送信ツールに含まれていたか（`catalog_sent`）が入るので、想定外に `tool_catalog` が呼ばれたラウンドを後から確認できます。デフォルトはオフで、オフ時は環境変数の確認だけです。

**プロンプトの誘導文のリコンサイル**: システムプロンプトはセッション開始時に一度だけ作られ、経路が環境変数由来の場合もあるため、tool_catalog の誘導文が後のラウンドの実際の発見モードと食い違うことがあります（例: セッション途中のモデル切替）。`_run_one_round` で意味変換の直前に、そのラウンドの経路でプロンプトを作り直し、古い variant を持つシステムエントリを差し替えます。差し替えが起きたときは `[System Prompt] Rebuilt for ...` と表示します。共有経路に置いているのは意図的で、デフォルトで有効なレジストリ経路は OpenAI 互換フォールバックの前に返るため、フォールバック内に置くとそのラウンドには届きません。また意味変換の前に置いているのも意図的で、翻訳が有効なとき変換はシステムエントリの文面を書き換えるため、変換後にリコンサイルすると送信用の文面を認識できなくなります。sub-agent は役割専用プロンプトを使い誘導文を持たないため、影響を受けません。

**`previous_response_id` 継続**:

- OpenAI/Azure Responses: 有効な `resp_*` のときツールループ間で `previous_response_id` を保持。
- **Grok / OpenRouter / DeepSeekのクライアント側ツール検索 / Bedrockのクライアント側ツール検索**: `previous_response_id` は送らず、ローカルの全履歴で継続します。OpenRouterの通常の互換経路は `input` を文字列にします。OpenRouterのネイティブ検索、DeepSeekとBedrockのクライアント側検索は、構造化したResponsesの項目と検索の状態を再送します。
- stale rid / `invalid_prompt` / `APIResponseValidationError`（文字列 `error.code` 等）時: rid クリア、`responses_state["_stale_rid_occurred"]` 設定、全履歴で 1 回リトライ。2 回目失敗で continuation クリア。
- Compat 除去: `apply_openrouter_responses_compat` と `_normalize_openrouter_send_kwargs` は常に `previous_response_id` を pop。

**自動アンロード**: `previous_response_id` が設定されているとき（全プロバイダー）と、GPT-5.4のネイティブの `tool_search`、Gemini InteractionsのTool Retrieval、OpenRouter Responsesのツール検索、DeepSeek Responsesのクライアント側ツール検索、Bedrock Messagesのツール検索のどれかが有効なときは行いません。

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
- スキルは SKILL.md frontmatter に Claude 形式の `hooks` を書けます。読み込み時にフックエンジンのメモリ上オーバーレイへ登録され（`hooks_engine.register_skill_hooks`。プラグインのレジストリファイルには書きません）、スキルが有効な間だけ全ての発火に混ざり、スキル終了や `:skills clear` で外れます。定義が不正な場合は警告だけ出して、フックなしでスキルを読み込みます。
- 実行できる種類（`command` / `http` / `mcp_tool`）のフックを含むスキルの読み込みにはホストの確認が要ります。`tool_policy.policy_for("skills_load", ...)` がその呼び出しを破壊的操作として分類し、共通ディスパッチャがフック有効化の前に確認します（対話式の `:skills` 経路はもともとスキル自体への確認をしています。その確認文には、スキルが登録するフックをすべて表示します。イベント、matcher、種類と、コマンド・HTTP の宛先・MCP ツールを出し、長い内容は `+N chars` の印を付けて切ります。何かを実行するフックがあるときは警告し、`skills_list` が見つけた検証のエラーと警告も表示します。確認時に表示したフックのダイジェストと、`skills_load` が登録したものを比べ、その間に SKILL.md が変わっていたら有効化を取り消してコマンドをキャンセルします）。`:skills apm use` の経路はディスパッチャを通らないので、実行できるフックを持つスキルを適用する前に `human_ask` で確認し、確認の返事でなければ適用を取りやめます。有効なスキルの状態には所有者キー（`hooks_engine.current_skill_owner`）が付きます。Web の部屋（コマンド処理の周りに Web ルートが束縛するセッション選択コンテキスト、Web ワーカーが実行中の部屋について束縛する Web ルームコンテキスト、または束縛済みターンコンテキストの `room_id` から解決し、どれも同じキーになります）、A2A のセッション、または CLI など所有者のない文脈の既定所有者です。Web ワーカーは、LLM ラウンド用のターン束縛より前に走る `UserPromptSubmit` の発火についても、その周りにターンコンテキストを束縛します。解除の経路（`_clear_session_skills` 経由の `:load` / `:sessions load`、`:skills clear`、全スキル終了）はすべて現在の所有者のスキルだけを外し、`load_hooks_registry()` が混ぜるのも現在の所有者のスキルフックだけなので、同じプロセスを共有する部屋同士で互いのスキル状態を外したり発火させたりすることはありません。同じ所有者の中では、`:load` / `:sessions load` の切り替え時に全スキルの固定とフックを外すので、前のセッションのフックが読み込んだセッションで発火することはありません。読み込んだセッションのスキルは登録し直しません（ツールの固定の従来の扱いと同じで、もう一度読み込めば有効になります）。スキルのディレクトリパスは登録時に正規化した絶対パスで保存するので、`:cd` のあとでもディレクトリ指定の `finish_skill` が解決できます。`:skills` の選択では、実行時の状態が消えた復元済み `[SKILL]` メッセージは「有効」とはみなさず、もう一度選ぶと確認と登録を通って有効化します（古いメッセージは置き換えます）。実行時の状態が残っているスキルは従来どおり「Already active」になります。Web のターンは、親プロセスでの有効化を見ていないワーカープロセスで動きます（登録はプロセス内だけのもので、部屋の状態には載りません）。そのためワーカーはターン開始時に、これから使う履歴からその部屋の有効なスキルを導出し直します（`tools/skill_history.reconcile_active_skills_from_messages`）。`[SKILL]` メッセージのあるスキルを、フックが発火する前に、現在の SKILL.md frontmatter からその部屋の所有者で登録し直し、ファイルを読めなくなったスキルは飛ばし、メッセージが履歴から消えた導出登録（親側で終了したスキルなど）は外します。ワーカープロセスの中で直接した登録（メッセージを入れないターン中の `skills_load`）はこの導出の対象外で従来どおり残ります。導出時に確認はしませんが、フックは有効化の時点の内容に結び付きます。各 `[SKILL]` メッセージには、有効化したフック定義の SHA-256 ダイジェスト（`hooks_sha256=`）が記録され、導出ではファイルの現在のフックがそのダイジェストと一致するときだけフックを登録します。有効化のあとで追加・変更されたフックと、ダイジェストを記録する前に書かれたメッセージ（ダイジェストを持ちません）は、確認を通る経路でもう一度有効化するまで、スキルと固定だけを導出し、フックは導出しません。導出登録には、もとになった有効化の情報（フックのダイジェストと、宣言された `allowed-tools`）を記録します。同じスキルの有効化メッセージが別の情報を持つようになった場合（スキルを解除してフックや `allowed-tools` を変えて有効化し直し、メッセージが書き換わった場合）は、古い登録をそのまま引き継がず、新しい有効化から登録を作り直すので、古いコマンドがワーカーで動き続けることはなく、新しく承認されたフックが効くようになり、固定も新しく宣言されたツールに置き換わります。APM の経路でスキルを適用し直した場合は、ローカルの `:skills` 適用経路と同じく、前の有効化メッセージを置き換えるので、履歴に残る有効化はスキルごとに1つだけです。それでも同じスキルの有効化メッセージが2つ履歴に残っている場合は、最後に承認された有効化である最新のものを導出に使います。
- 登録と履歴の有効化メッセージが食い違う場合にどちらを採るかは、有効化の順序で決めます。すべての有効化には、単調に増えるカウンタ（`tools/skill_history.next_skill_activation_seq`）から採った通し番号を付けます。有効化メッセージはヘッダーの最後の項目として `seq=` に記録し、直接登録はレコードに持ち、引き継ぎ用スナップショットは項目ごとに持ちます（復元した登録も順序の中の位置を保ちます）。Web の部屋では、カウンタの到達点も部屋に持たせ（`WebRoom.skill_activation_seq`。ワーカーへ送る部屋の状態に含め、戻ってくる状態でも受け取ります）、サーバーとワーカーが同じ部屋について同じ系譜から番号を採ります。CLI など1プロセスで完結する場合は、プロセス内のカウンタだけで足ります。導出では、有効化の情報が食い違うときに通し番号を比べ、大きい方を採ります。履歴の有効化より新しい直接登録は、編集したスキルをターン中に承認して読み直したもの（メッセージは入れません）なので、登録した内容のまま残します。逆に古い直接登録は、新しい有効化メッセージから作り直します。導出登録についても、レコードより古いメッセージでは置き換えません。通し番号が同じで情報も同じなら引き継ぎ（何もしません）。通し番号が同じで情報が違う場合は、履歴から作り直す従来の扱いに戻します。通し番号を記録する前に書かれたメッセージは番号を持たず、0 として読みます（どの番号付き有効化よりも古い扱いです）。そのため、番号付きの直接登録は番号なしの古い履歴に勝ち、番号なしの履歴だけでも従来どおり導出と作り直しができます。スキルのリセット（`skill_reset_generation`）は番号に関係なく全登録を外し、カウンタは巻き戻らないので、リセット後の有効化は必ずリセット前より大きい番号になります。

### 3.8 バッチ処理の状態

- `src/uagent/tools/batch_state_tool.py` は、複数ファイルの作業の状態とイベントの履歴をSQLiteに保存します。WALとトランザクションを使い、`conversation_id` と `instructions` も保存します。JSONの状態ファイルは作りません。
- 既定のデータベースは `~/.uag/batches/task_history.sqlite3` です。
- 保存先のディレクトリは `UAGENT_BATCHES_DIR` で変えられます。
- `load` で既存のタスクを再開し、`task_description`、`instructions`、`conversation_id`、対象ファイル、進み具合、イベントから復元した状態を戻せます。
- 使える操作: `init`、`load`、`status`、`current`、`complete_file`、`skip_file`、`error_file`、`reset`、`finalize`、`list`

### 3.9 OSのスケジューラー（`os_persist=True` の `set_timer`）

`set_timer` は、`os_persist=True` でOSのスケジューラーを使えます。プロセス内の `SchedulerStore` の代わりにOSに登録するので、uagが動いていなくても発火します。

**対応するOSの仕組み:**

| OS | 主な方法 | 代わりの方法 |
|---|---|---|
| Windows | `schtasks` | - |
| Linux | `systemd-run`（一時的なタイマーのユニット） | `at` |
| macOS | `at`（`atrun` デーモンが必要） | - |

**流れ:**

1. `set_timer(os_persist=True, seconds=..., message=..., on_timeout_prompt=...)` を呼びます。
1. `tools/os_scheduler_helper.py` がOSのスケジューラーにジョブを登録します。
1. 予定の時刻に、OSが `python <パッケージ>/scheduled_launch.py --scheduled-payload-id <id> --scheduled-payload-dir <dir>` を実行します。ファイルのパスで起動するので、インストールせずにソースのフォルダから動かしているUAGでも使えます。失敗したら記録を残し、動いているCLIかGUIが表示します（`scheduler/os_failures.py`）。プロンプトと作業ディレクトリはこのファイルから読み、コマンド行には出しません。
1. 予約した会話を別のプロセスが開いていれば（`runtime/session_store_presence.py`）、uagはタイマーをそのプロセスの期限の来たタイマーとして保存し、受け取られたら終了します。開いていなければ、非対話モードでその会話の続きとして動きます。復元できないときは、新しい会話で動きます（`scheduler/os_timer.py`）。メッセージをタイマーとしてLLMに渡し、1ターン実行して終了します。

**操作:**

- `action="create"`（既定）: OSのスケジュールを作り、ジョブ名（`uag_timer_<uuid>`）を返します。
- `action="delete"`: ジョブ名でOSのスケジュールを削除します。
- `action="list"`: uagが作ったOSのスケジュールを一覧にします。

どの仕組みでも、`list` は `create` が返したものと同じジョブ名を返し、`delete` はその名前を受け付けます。`at` は、デーモンが動いていなくてもジョブを受け付けます（macOSの `atrun` は初期状態で無効、Linuxの `atd` は止まっていることがあります）。そのため `at` の経路では、作成の前に、デーモンが実際にジョブを実行できるかを確かめます。できなければ、発火しないジョブを成功と報告せず、理由を付けて失敗にします。

Windowsでは、`schtasks` のオプションではなく、XMLの定義（`schtasks /create /xml`）で登録します。オプションではこの種類のタイマーが拒否され、日付の書式も利用者の地域設定で変わるためです。PCの電源が切れていたりスリープしていたりして開始を逃したタスクは、PCが使えるようになってから、7日後まで実行します。バッテリー駆動中も実行します。実行には、その利用者がログオンしている必要があります。uagが起動したら、タスクはすぐに削除します。

**実装:**

- OSごとの処理: `src/uagent/tools/os_scheduler_helper.py`
- CLIの `--inject-message` / `-M` が、起動時に1回だけLLMの処理を行います（0.1を参照）。
- CLIの起動処理は、対話のループの前にメッセージを入れ、LLMのラウンドを実行します（`cli_startup.py`）。

### 3.10 APM（Agent Package Manager）のスキル連携

Microsoftの[APM](https://github.com/microsoft/apm)（`apm install`）は、パッケージを `apm_modules/` の下に展開します。各パッケージのスキルは `<package-dir>/.apm/skills/<skill-name>/SKILL.md` にあります。パッケージのディレクトリは、依存の種類によって変わります。

```
<project-root>/
  apm_modules/
    <alias>/                    別名を付けた依存
    <owner>/<repo>/             gitの依存
    <org>/<project>/<repo>/     Azure DevOpsのgitの依存
    _local/<name>/              ローカルの依存
    _local/<hash>/<name>/       間接的なローカルの依存
      .apm/
        skills/
          <skill-name>/
            SKILL.md
```

`:skills apm`（`src/uagent/tools/skills_apm_tool.py` で実装）は、APMのCLIと連携しなくても、これらのスキルを見つけて有効にします。

**サブコマンド:**

| コマンド | 説明 |
|---|---|
| `:skills apm list` | `apm_modules/` のパッケージから、`.apm/skills/` のSKILL.mdを探して一覧にする |
| `:skills apm use <name\|#>` | APMのスキルを読み込んで有効にする |
| `:skills apm dir` | 現在のAPMのプロジェクトのルートを表示する（既定: workdir） |
| `:skills apm dir <path>` | APMのプロジェクトのルートを設定する |
| `:skills apm help` | ヘルプを表示する |

**動作:**

- APMのプロジェクトのルートの既定は `os.getcwd()`（workdir）です。`:skills apm dir <path>`、またはモジュールの `_apm_dir` で変えられます。
- スキルは、`agent_skills_shared.py` の `load_skill_doc()` / `load_skill_frontmatter_only()` で読み込みます（Agent Skillsの同じ仕様）。
- `:skills apm use` は、`:skills <name>` と同じ組み立て処理でスキルのメッセージを作り、会話の履歴に入れます。既定では利用者のメッセージとして、`UAGENT_SKILL_INJECTION=system` では `[SKILL]` のsystemメッセージとして入れます（3.7を参照）。
- `apm install` は利用者が実行します。uagentは、できたファイルを読むだけです。
- このツールに `TOOL_SPEC` はありません（CLI専用で、LLMは直接呼びません）。

______________________________________________________________________

## 4. workdir / バナー / 長期記憶

### 4.1 workdirの決め方

workdirは、次の優先順位で決めます。

1. CLI引数: `--workdir` / `-C`
1. 環境変数: `UAGENT_WORKDIR`
1. どちらもなければカレントディレクトリ

CLI / Web / GUIは、モジュールのimport時ではなく、`main()` の中でworkdirを初期化します。

### 4.2 起動バナー

起動バナー（workdir / provider / base_url / api_version / LLM APIのモードなど）は、`runtime.runtime_init.build_startup_banner()`（`runtime/runtime_banner.py`）が作ります。

LLM API mode の表示は、Gemini Developer API / Vertex AI では選択中モデルと設定に応じて `Interactions API` または `GenerateContent API`、Claude では `Anthropic Messages API` を示します。Bedrock では経路に応じて `Bedrock Converse` または `Bedrock Messages API (InvokeModel)` を示します（gateway 経路は従来どおりの表示です）。OpenAI互換プロバイダーの `Responses` / `ChatCompletions` 表示も従来どおりです。

クラウドプロバイダーでは、設定された認証方式も `auth = ...` として表示します（方式のみで、キー自体は出しません）。Bedrock は経路ごとに判定し、Converse と Messages は API キーが設定されていれば（Messages では SDK が自分で読む `AWS_BEARER_TOKEN_BEDROCK` も含みます）`API key (Bearer)`、なければ `AWS credential chain (SigV4)`、gateway はキーが設定されているときだけ `API key (Bearer)` を示します。Vertex AI は `API key`、`credentials file`、または ADC、Azure は API キーが設定されていれば `API key` を示します。

### 4.3 長期記憶と共有の記憶

長期記憶と共有の記憶は、起動時にsystemメッセージとして入れられます。順番は次のとおりです。

1. 基本のシステムプロンプト
1. 長期記憶のメッセージ
1. 共有の記憶のメッセージ
1. スキルのメッセージ（有効な場合）

記憶の内容は、短く安定したものにしてください。基本のプロンプトを補うもので、置き換えるものではありません。

______________________________________________________________________

## 5. MCPサーバーのツールの補足

MCP 関連ツールには次があります。

- `mcp_servers_tool.py`
- `mcp_tools_list_tool.py`
- `handle_mcp_v2_tool.py`
- `mcp_servers_shared.py`

おすすめの開発の流れ:

1. `mcp_servers.json` のサーバーの定義を確かめる。
1. `mcp_tools_list` で、使えるツールを一覧にする。
1. `mcp_servers` でサーバーの項目を追加または更新する。
1. 設定を検証する。
1. `handle_mcp_v2` で対象のツールを試す。

うまくいかないときは、まず、サーバーに接続できるか、一覧のツールが想定した通信方式と合っているかを確かめます。設定を変えるたびに検証し直してください。

UAGが管理するHTTPのMCPサーバーで、分散トレースについて明示的に信頼するものには、`mcp_servers.json` のその項目に `"trusted_trace_propagation": true` を設定します。既定はfalseです。伝搬を有効にするのはJSONの真偽値の `true` だけで、URLを直接指定した呼び出しでは有効にできず、stdioでは無視します。

最近の smoke test では、template 作成と add/list/validate/set_default/remove の基本フローをカバーしています。

`mcp_servers_validate_tool.py` は、callback ベースの truncate が使えない場合でも、そのまま結果文字列を返せるよう安全化されています。

______________________________________________________________________

## 6. 開発時の確認

よく使う確認:

- Pythonの構文: `python -m py_compile src/uagent/`（またはリポジトリの検証ツール）
- 整形とlint: `.[quality]` を入れます。正式な整形はBlack（`python -m black src tests`）、lintの基準はRuff（`python -m ruff check src tests`）です。`pyproject.toml` で固定した版を使い、`python -m black --check src tests` で確かめます。
- 型の確認: `mypy src/uagent`（設定は `pyproject.toml` の `[tool.mypy]`。`python_version` はプロジェクトの最低版の `3.11`。最近のnumpyの `.pyi` には3.12専用の `type` 文があるため、`typings/numpy` と `mypy_path` で置き換え、`numpy*` には `follow_imports = skip` を設定しています）
- ロケールのコンパイル: `python scripts/compile_locales.py`
- ロケールの品質の確認: `python scripts/po_qc_summary.py`
- 対象を絞ったテスト: `pytest -q <path>`、または該当する `run_tests` の手順
- 起動、ツール、MCPの動作を変えたときは、影響する経路を最初から最後まで動かす
- 変えた部分に関係するテスト一式を実行する

### セッション要約の診断

`:sessions summarize` は、選んだセッションごとに、保存されたメッセージの履歴全体を要約します。まとめて処理できるのは、1回に10セッションまでです。直近のメッセージを残さない設定で、トークンの予算を守りながら順に圧縮します。モデルには、利用者の目標、成功の条件、状態、決定、制約、残っている作業を残すよう求めます。会話中の自動圧縮も同じ処理を使いますが、直近のメッセージは残します。とても長いセッションでは、モデルへの要求が何回か必要になることがあります。CLIの終了時の要約は既定で無効で、`UAGENT_SUMMARY_ON_EXIT=1` で有効になります。

### セッションの特徴語と関連度

`runtime/session_store_keywords.py` は、LLMを使わずに各セッションに見出しを付けます。バックグラウンドのスレッド（`kick_keyword_refresh`。接続時と発言の後、多くても1分に1回）が、新しいユーザーとアシスタントの発言の単語をセッションごとに `session_keywords` に数え、そのセッションに多く、ほかのセッションに少ない単語を4つまで選びます。重みはBM25と同じ式です。助詞や冠詞のような語もこの重みで落ちるので、言語ごとの除外リストは要りません。セッションが5つ未満のときは特徴語を出しません。履歴が書き換わったら最初から数え直します。一覧の見出しは `session_title()` で、保存済みの要約があればそれを、なければ最初の発言と特徴語を出します。

単語は `text_terms.py` が取り出します。日本語はJanome、中国語はjieba、韓国語はKiwi、タイ語はPyThaiNLPを使います。保存した会話がその言語を使っていて、`UAGENT_AUTO_INSTALL` が `allow` のときだけ、バックグラウンドで導入します。日本語と韓国語の動詞は、検索には使いますが特徴語にはしません。導入が終わるまでは、その文章の英字の単語だけを数えます。ほかの言語は空白で区切ります。`session_resume` は、話題に合うセッションを `rank_sessions()`（発言単位のBM25）の順に並べます。`when=latest` では、話題にはっきり合うものの中で最も新しいセッションを選びます。この経路を変えるときは `tests/test_session_keywords.py` を実行します。

CLIを起動する前に `UAGENT_SESSION_SUMMARY_DEBUG=1` を設定すると、`:sessions summarize` や履歴の圧縮の間、`[session-summary-debug]` の診断の記録を標準エラー出力に書きます。記録には、プロバイダーとモデル、選んだAPIの経路、応答の状態と形、文章の長さが入り、プロンプトや応答の文章は入りません。変数を消すか `0` にすると止まります。PowerShellの例:

```powershell
$env:UAGENT_SESSION_SUMMARY_DEBUG = "1"
python -m uagent
```

### 6.1 実行時のプロセス終了の方針

対話や実行時の経路では、回復できる失敗でプロセス全体を終了させてはいけません。

- 実行時の補助関数は、`sys.exit` を直接呼ばず、**例外を送出**します（`ValueError` / `RuntimeError`）。
- 呼び出し側は、エラーを**返すか報告**します（CLI / GUI / Web / A2Aが、表示するか、プロトコルのエラーに変えます）。
- 意図した**起動時の即時終了**は、エントリポイントと起動用のモジュールからだけ許します（終了コード `1` / `2`）。
- ツールのホスト（`tools/__init__.py` の `run_tool` / `run_tools_parallel`）は、ツールからの `Exception` と `SystemExit` をエラーの文字列に変えます。ツールがエージェントを終了させることはできません。`KeyboardInterrupt` は、この境界では握りつぶしません。
- 起動後の実行時の補助の経路に、`sys.exit` の直接の呼び出しを戻さないでください。

______________________________________________________________________

## 7. ソースコードを読むためのツール（idxファミリー）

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

______________________________________________________________________

______________________________________________________________________

## 8. プロジェクト全体スキャン (code_map 2026-06-19)

### 8.1 アーキテクチャ図

```mermaid
flowchart TD
    subgraph EntryPoints["エントリポイント"]
        CLI["cli.py<br/>stdin_loop / main"]
        GUI["scheckgui.py<br/>PySide6 MainWindow"]
        WEB["web.py<br/>FastAPI + WebSocket"]
        A2A["a2a/server.py<br/>A2A Protocol Server"]
    end

    subgraph Core["コアエンジン"]
        direction TB
        LLM["uagent_llm.py<br/>run_llm_rounds"]
        CMD["util_tools.py<br/>handle_command"]
        CORE["core.py<br/>system_prompt / messages<br/>sanitize / shrink"]
        I18N["i18n.py<br/>gettext 翻訳"]
        PROF["profile_manager.py<br/>長期記憶 / profiling"]
        STARTUP["cli_startup.py<br/>起動時ツール選択"]
        SETUP["setup_cli.py<br/>セットアップウィザード"]
        ENV["runtime/runtime_env.py<br/>環境変数管理"]
        WORKDIR["runtime/runtime_workdir.py<br/>作業ディレクトリ"]
    end

    subgraph Providers["LLMプロバイダ"]
        CLAUDE["llm_claude.py<br/>Anthropic"]
        GEMINI["llm_gemini.py<br/>Google"]
        DS["llm_deepseek.py<br/>DeepSeek"]
        OAI["llm_openai_responses.py<br/>OpenAI Responses API"]
        OR["llm_openrouter.py<br/>OpenRouter"]
        OLLAMA["llm_ollama.py<br/>Ollama (local)"]
        ZAI["llm_zai.py<br/>ZAI (iai)"]
        BR["llm_bedrock_responses.py<br/>AWS Bedrock"]
    end

    subgraph Tools["ツール (200+)"]
        direction TB
        TOOL_DISCOVERY["TOOL_SPEC / tool_level<br/>ツールを個別に発見・ロード"]
    end

    subgraph Subsystems["サブシステム"]
        SCHED["scheduler/<br/>タイマー/定期実行"]
        A2A_PROTO["a2a/<br/>A2A Protocol (server/client)"]
        WS["ws_server.py<br/>WebSocket Server"]
        SECRET["PyPI dependency: uag-envsec<br/>.env.sec 暗号化"]
        UTILS["utils/<br/>paths, scan_filters"]
    end

    subgraph Extras["付属"]
        VSCODE["vscode-extension/<br/>TypeScript 拡張"]
        SCRIPTS["scripts/<br/>i18n ツール, locale 管理"]
        TESTS["tests/<br/>pytest (120+ テスト)"]
        DOCS["docs/<br/>ユーザーマニュアル"]
    end

    CLI --> Core
    GUI --> Core
    WEB --> Core
    A2A --> Core

    Core --> Providers
    Core --> Tools

    Core --> Subsystems
    Core --> Extras
```

### 8.2 ディレクトリ構成

| パス | 説明 | 概算ファイル数 |
|---|---|---|
| `src/uagent/` | メインパッケージ | 25 |
| `src/uagent/providers/` | LLMプロバイダ実装 | 16 |
| `src/uagent/tools/` | ツール実装 | 147 |
| `src/uagent/a2a/` | A2Aプロトコル | 7 |
| `src/uagent/runtime/` | ランタイム (env/workdir/memory/banner) | 6 |
| `src/uagent/scheduler/` | スケジューラー | 4 |
| `src/uagent/utils/` | ユーティリティ | 3 |
| `uag-envsec` (PyPI) | .env.sec 暗号化ライブラリ／CLI | 外部依存 |
| `scripts/` | ビルド/管理スクリプト | 7 |
| `tests/` | テスト | 30+ |
| `vscode-extension/` | VSCode拡張 (TypeScript) | 5 |
| `skills/` | エージェントスキル | 1 |

**総ファイル数: 354**

### 8.3 主要データフロー

```
ユーザー入力
  → エントリポイント (CLI/GUI/Web/A2A)
    → cli_startup / runtime_init (環境・workdir初期化)
      → run_llm_rounds (uagent_llm.py)
        → _build_call_messages (メッセージ構築)
        → プロバイダ別ラウンド関数 (claude/gemini/deepseek/openai_responses...)
          → LLM API 呼び出し
          → レスポンス解析 (テキスト or tool_calls)
        → tool_calls がある場合:
          → _execute_tool_calls (llm_flow_helpers.py)
          → ツール実行 → 結果を次のラウンドへ
        → ツールがない場合:
          → 最終応答をユーザーへ表示
```

### 8.4 ツール一覧 (ジャンル別)

**basic**
browser_playwright, fetch_url, search_web, human_ask, calculator, get_geoip,
wttrin, get_current_time, get_env, db_query, generate_qr_code, date_calc,
zipcode_check, file_type, system_specs, list_windows_titles, change_workdir,
get_workdir, add/get_long_memory, tool_catalog, generate_prompt,
stat_test

**file**
create_file, read_file, replace_in_file, delete_files, search_files, file_grep,
file_hash, file_exists, list_dir, rename_path, binary_edit, zip_ops, disc_image_ops,
markitdown

**exec**

`disc_image_ops` は、ISO9660 / Joliet / Rock Ridge / UDFの調査と取り出しに `pycdlib>=1.21.0`、CHDの情報表示、検証、変換に `xverter>=1.5.0` を使います。どちらもなければ、共通の `UAGENT_AUTO_INSTALL=allow|prompt|off` の方針に従って、必要になったときに入れます。ISOとCHDの相互変換は、xverterが対応するイメージの形式に従います。対応していないCHDは、関係のない変換ツールに黙って切り替えず、明示的に失敗します。

`markitdown` は、workdirのローカルファイルをMarkdownに変換します。最初に使うときに、共通の `UAGENT_AUTO_INSTALL` の方針で `markitdown[all]` を入れます。プラグインとURLの取得は無効のままで、入力の大きさに上限があります。ExcelやPowerPointに特化した細かな指定が必要なときは、専用のOffice変換ツールを使ってください。

`stat_test` は、scipyで群の比較、列の要約、相関の計算をします。`data` は `forecast` と同じで、CSVのパスかDataFrameのJSONです。numpy、pandas、scipyは、最初に使うときに共通の `UAGENT_AUTO_INSTALL` の方針で入れます。`method=auto` は、正規性検定のp値ではなくデータの形で選びます。数値はWelchの検定、分類はカイ二乗検定、`pair_column` があれば対応ありt検定です。偏り、外れ値、分散の違いは `recommended_method` と `warnings` だけに反映するので、結果は常に `method` に書かれた検定のものです。3群以上では群どうしの比較も行い、p値を補正します（既定は `holm`）。片側検定でも、信頼区間は両側です。`warnings` の各項目には、変わらない `code` が付きます。

`pdf_export` は、会話をChromiumでA4のPDFにします。ページは `tools/pdf_export_html.py` で作ります。既定の配置は読むためのもので、アシスタントのMarkdownを整形し（`markdown-it-py` を必要なときに入れます。なければ普通の文章）、システムプロンプトを省き、ツールの引数と結果を短くします。`full=true` は、すべてのメッセージをそのまま出します。ツールの引数はどちらの配置でも秘密情報をマスクしますが、メッセージの本文とツールの結果はマスクしません。`max_messages` は、選んだ配置で新しい方からN件を残します（既定500、`0` で全部）。`:sessions pdf` と `:logs pdf` では、同じ指定を `--max N|all` と `--full` で行い、`util_pdf_export.py` で解析します。記録されたHTMLはエスケープしたままで、画像も表示しません。ログを開いても、外部から何も取得しません。

HTML stays escaped and images are not rendered, so opening a log fetches nothing.

**devel**
code_map, lint_format, run_tests, git_ops, system_reload

- 言語別索引: py2idx, ts2idx, go2idx, rs2idx, cs2idx, cpp2idx, jv2idx, kt2idx,
  php2idx, dart2idx, swift2idx, cobol2idx, cl2idx, dds2idx, rpg2idx, md2idx

**external (外部サービス連携)**
bluesky, discord_channel, gmail_read/send, teams_webhook, mcp_servers,
mcp_tools_list, handle_mcp_v2, a2a_send/poll/servers, secrets

**iot (IoT/産業機器)**
BACnet (read/write/scan/cov_subscribe/unsubscribe)
DALI (read/write/scan)
ECHONET Lite (scan/control/monitor/subscribe/property系/object_list/node_status)
Modbus (read/write/scan/monitor)
OPC UA (read/write/scan/browse/subscribe/unsubscribe)
MQTT (publish/subscribe/unsubscribe)
Matter (controller/bridge/device_status/endpoint/cluster/control/subscribe/unsubscribe/history/cache)
SwitchBot BLE (scan/status/control)
SwitchBot Cloud (list/status/control/batch)
UPnP (scan/device_info/igd_control)
USB Camera

**media**
generate_image, img2img, preprocess_image, analyze_image
(OpenAI/Gemini/DeepSeek/Ollama/ZAI), screenshot, audio_speech, audio_transcribe

**office**
excel_ops, recalc_excel, read_pptx_pdf, document_extract, exstruct,
parse_eml, pdf_export, translate_text

**index (ファイル索引)**
py2idx, ts2idx, go2idx, rs2idx, cs2idx, cpp2idx, jv2idx, kt2idx,
php2idx, dart2idx, swift2idx, cobol2idx, cl2idx, dds2idx, rpg2idx, md2idx

**その他**
batch_state, image_session, index_files, semantic_search_files

### 8.5 コードオントロジー (JSON-LD)

code_map の `format="ontology"` で生成したプロジェクト全体のオントロジー:

- [repository-ontology.jsonld](../../../docs/repository-ontology.jsonld) (JSON-LD形式, project_only=true)

生成コマンド:

```
code_map(path=".", format="ontology", project_only=true, include_symbols=true, include_relations=true)
```

ノードタイプ: SourceFile / Function / Class / Interface / Struct / Enum / Symbol / ImportRelation / Project / ScanStats

#### プロジェクト構造図 (Mermaid)

code_mapの `format="mermaid"` で生成した現在のプロジェクト構造図:

## リアルタイム音声アーキテクチャ

- OpenAI Realtime、xAI Grok Voice API、および Google Gemini Multimodal Live API (`gemini-3.1-flash-live-preview`) をサポート。
- Azure OpenAI Realtimeも同じモジュールで扱います。Amazon Nova Sonicは `src/uagent/realtime_bedrock.py` にあり、`_realtime_region()` が `UAGENT_BEDROCK_REALTIME_REGION` を先頭にリージョンを決めます。
- テキストCLI側の実行フローに影響を与えないよう、`src/uagent/realtime.py` 内に完全に分離して実装。

## 保守メモ（util_tools 分割・テスト）

- `util_tools.py` は facade とコマンドディスパッチを担当し、機能別実装は `util_common.py`、`util_image.py`、`util_mode.py`、`util_help.py`、`util_message.py`、`util_model.py`、`util_cmd_files.py`、`util_cmd_auto.py`、`util_cmd_session.py` に分割されています。
- Claude 4.6+ は Anthropic API仕様に従い `thinking.type=adaptive` と `output_config.effort` を使用します。effort 対応モデルの判定は可能な限り `llmcapa` の能力情報を利用します。
- テストは英語・日本語の両方で実行します。
  - `UAGENT_LANG=en python -m pytest -q`
  - `UAGENT_LANG=ja python -m pytest -q`
- Matter テストを含め、テスト収集のため `tests/__init__.py` を配置しています。

Auto-pilotのJevによる確認は、`goal_satisfied` と `material_work_remaining` の2つの真偽の質問を一緒に送ります（ネイティブの `noul`）。COMPLETEになるのは、前者が真で後者が偽のときだけです。マスク済みの状態からは、実行の予算と呼び出しIDを除きます。累積の完了を判断できるよう、目標、最新の回答、上限付きのツールの結果と以前の回答の証拠を含めます。Layaの選択肢と順序の確認、LLMへの切り替えは変わりません。`docs/design/AUTO_PILOT_DECISION_PROVIDER_DESIGN.md` を参照してください。

共通の起動バナーは、workdirの行のすぐ後に、決定済みの判定プロバイダーとモデルを表示します。CLIや環境で決まったプロバイダーと、プロバイダーごとの `UAGENT_DECISION_*_DEPNAME` に従い、モデルが空ならアダプターの既定を使います。無効のときは `none` とモデル `-` を表示します。この行を表示するために、アダプターの初期化、資格情報の要求、リモートAPIへの接続、Layaのモデルの読み込みは行いません。

プロセスのワーカーは、決定済みの判定プロバイダーの選択（CLIの指定とプロバイダーの既定を含む）を引き継ぎます。プロセスのターンが動いている間、ルームへの再接続には進行中の表示メッセージを使い、終わった後は返ってきたLLMの履歴を使います。

推論の表示の設定は、起動した子のターンへ明示的に渡します。子が最後のスナップショットなしで終了したときは、ターンの成功か、履歴の明示的な置き換えで古い履歴が更新されるまで、再接続には進行中の表示メッセージを使い続けます。有効なワーカーのフラグは解除し、ルームが次の要求を受け付けられるようにします。

## サンドボックスのツールの振り分け（リモートWeb / A2AのMXC）

`runtime/execution_broker.py` は、実行の分類、信頼できるスコープの契約、リモートの最低限の隔離の設定を定義します。共通の `tools.run_tool()` は、ホストのランナーを呼ぶ前にこれを確かめます。リモートWebの既定は `--sandbox auto`（MXC ProcessContainer）です。A2AのMXCはオプトインで、既定ではツールがホストで動きます（[リモートWeb / A2AのMXCの既定値](../../../docs/REMOTE_MXC_DEFAULT.md)を参照）。有効にすると、入っているMXCのバックエンドを起動時に初期化し、タスクごとに、サーバーが作るスコープに結び付けます。

Webの本人確認の既定のモードは `browser` です。署名付きの、中身の見えないHttpOnlyのCookieで、ブラウザーのプロファイルごとに、別々の匿名のゲストのprincipalと個人のプロジェクトを割り当てます。人の認証ではありません。利用者を特定するには、OIDCか、保護された本人確認のアダプターが必要です。`browser`（既定）か、明示的な `local` で、正確に `127.0.0.1` で待ち受ける場合は、信頼済みのローカルWebとして、サンドボックスは無効です。ブラウザーのCookieは履歴を分けるためのもので、悪意のあるローカルの利用者同士を認証するものではありません。それ以外のアドレスで待ち受けるWebは、接続元のアドレスやヘッダーに関係なくリモートとして扱い、既定でMXCを使います。バックエンドや能力が足りなければ、安全側で失敗します。ホストでの実行への切り替えや、確認なしの依存の導入はしません。`--no-use-tool` / `UAGENT_USE_TOOL=off` では、MXCを初期化せず、A2Aをツールなしで動かします。

既定のMXC ProcessContainerは、プロセスとコンテナの境界で、VMではなく、Enterprise E0の受け入れが済んだ証明でもありません。VM級の隔離が必要なときは `UAGENT_REMOTE_SANDBOX_MIN_ISOLATION=vm` を設定します。現在のバックエンドは、この要求には安全側で失敗します。リモートWebのワーカーの子は、プロフィール、サンドボックスの設定、ルームの識別、信頼済みの認可の情報を、要求の項目からではなく、サーバー内部の受け渡しで受け取ります。Webのスコープは、その時点のルームとプロジェクトの認可と照らして確かめ直します。A2Aのスコープはタスクごとで、タスクの完了時に閉じます。リモートのツールの宣言は、固定のMXCの許可リストのままです。固定の `get_current_time` は、汎用のホストのランナーではなく、範囲の狭い仲介を使います。リモートとサンドボックス有効時のフックは、コマンド、HTTP、MCP、プロンプト、エージェントのどれも、実行前に拒否します。リモートの配備ではWebのプラグインを有効にせず、並列実行の可否を調べるときも、リモートの呼び出しのためにプラグインをimportしません。Webの `human_ask` のUIの経路は、返答を返す前に、ルームとprincipalの認可と、方針のリビジョンを独立に確かめ直します。

Webのコマンド入力は、WebSocketの `command` イベントと `POST /api/command` の両方で、別に安全側の制限をかけます。リモートWebで使えるのは、推論と詳しさのモードのコマンドだけです。ヘルプは、一覧の表示でホストのプラグインをimportすることがあるため拒否します。ファイル、資格情報、スキル、動的なコマンド、未分類のコマンドは、`handle_command()` やプラグインの処理が動く前に拒否します。サンドボックスの一般のツールは固定のMXCのカタログを使い、サンドボックスを明示的に無効にしたリモートWebでは、ツールの実行を拒否します。従来のコマンドの動作を残すのは、サンドボックス無効の `local_trusted` のWebだけです。人への確認で空の返答をやり直すときは、元の非公開のIPCのイベントを再利用し、始めたprincipalとJobの結び付きを再表示の後も保ちます。

Computer Use（プロバイダーのネイティブの宣言、ローカルの処理の呼び出し、明示的なページ移動を含む）は、サンドボックス無効の、信頼済みのローカルのCLI / GUI / Webでだけ使えます。リモートからの入口や、サンドボックスが有効なときは、モデルのツール定義から隠し、実行の境界でも拒否します。ホストのブラウザーやデスクトップの操作を、未検証のサンドボックスのバックエンドに回すことはありません。

サンドボックスなしで実行できるのは、明示的に固定した仲介の操作だけです。ローカル専用の動作に頼っている間は、localhostのWebサーバーを、プロキシ、ポート転送、SSHトンネルで公開しないでください。

PR 1の模擬テストが確かめるのは振り分けの契約で、OSの隔離ではありません。信頼済みのローカルのMXCは、Windows x64のProcessContainerと、検証済みのsystemd / cgroup-v2のスコープを使うLinux x86_64のBubblewrapに対応します（macOSのApple Siliconを含む現在の対応範囲は[MXCサンドボックスの注意点](../../../docs/SANDBOX_MXC.md)を参照）。どれもVMの隔離ではなく、リモートのE0の受け入れの証明でもありません。サンドボックスが有効な間、起動処理は、プロジェクトのプラグインを有効にしたり、`--enable-tool` でホストのツールを読み込んだりしてはいけません。CLI / GUIの予約実行は、必要なツールを固定の許可リストで確かめ、サンドボックス中にホストのツールを読み込みません。Windowsの作業場所の容量の確認には、NTFSの代替データストリームも含めます。Linuxでは、メモリ、タスク数、CPUの合計の上限に、ホストのcgroupを使います。容量や資源を確かめられなければ、実行は安全側で失敗します。Windowsの要求では、MXCがホストのDACLを変えることを禁止します。Nodeと実行環境の上書きは、プロセス起動時の環境からだけ受け付け、プロジェクトのdotenvからは受け付けません。サンドボックス中のリアルタイム音声は拒否します。ローカルWebのルームのスコープには、サーバーのプロセスごとの値が入るので、同時に動く `uagw` が、同じルームの作業場所を共有したり消したりすることはありません。[サンドボックスの設計](../../../docs/design/UAG_SANDBOX_SESSION_DESIGN.md)と[段階的な実装の引き継ぎ](../../../docs/plans/UAG_SANDBOX_IMPLEMENTATION_HANDOFF.md)を参照してください。

### MXCサンドボックスで使えるツール

固定のMXCのカタログは、作業場所の中だけで次の操作を提供します。

- ファイルの一覧、検索、文字列検索、ハッシュ、行数などの計数
- 作成、読み取り、置換、差分、名前の変更、削除
- ZIPの作成、一覧、閲覧、展開
- JSON / CSV / XML / TOML / YAMLの調査、読み取り専用のSQLiteの問い合わせ、PythonのASTの調査
- EMLと文書（PDF、DOCX、PPTX、XLSX、ODT、RTF）の文章の抽出、ファイルの種類の判定
- 安全な計算、伏せ字付きの認証情報らしい文字列の検査、上限付きのバイナリ編集
- 任意のローカル画像の変換とQRコードの作成
- 作業場所の中のリポジトリに限った、オフラインのGit操作

Gitの変更操作には確認が必要です。リモートやネットワークのサブコマンドは公開していません。Gitを使えるのは、実行ファイルがすでにMXCの中にあるときだけです。LinuxとmacOSでは、システムのGit（/usr/bin）がそのまま使えます。Windowsのサンドボックスでは、PATHと読み取り専用のマウントがSystem32とPythonのディレクトリだけです。そのためホスト側でGit for Windowsを探し（`UAGENT_MXC_GIT` の指定、dotenvを読む前の起動時のPATH、固定のProgram Filesと利用者ごとのProgramsの順）、アダプターが読み取り専用でマウントして、`cmd` をサンドボックスのPATHに足します。見つからなければ、`git_ops` はGitが使えないと返します。

ワーカーに移植したホストのツールもあります。隔離の境界の内側で、同じ引数と出力の契約で動きます。

- 資格情報を使わない、読み取り専用または呼び出し側が条件を決めるネットワークアクセス: `get_weather_wttr`（wttr.in。だめならOpen-Meteo）、`reverse_geocode`（Nominatim）、`zipcode_check`（jpzipのCDN）、上限付きの汎用の `http_request`
- 計算だけのもの: `get_current_time`、`geodesic_distance`、`date_calc`、`quantities`
- 作業場所の中だけのもの: `apply_patch`（unified diff）、`preprocess_image`、`svg_to_image`、`mermaid_render`、`mmd_to_svg`、`path_alias`、`url_alias`、`generate_prompt`

任意のパッケージ（Pint、CairoSVG、mermaidx、resvg_py、python-dateutil、holidays、qrcode）が必要な移植ツールは、すでにimportできればそれを使います。なければ最初の利用時に、ワーカーがpipの `--target` で、作業場所の `.uag/site-packages` に入れます（Pythonの環境自体は読み取り専用でマウントしています）。導入に失敗したときだけ、はっきりしたエラーを返します。それ以外の形式や画像への対応は、必要なライブラリがサンドボックスにすでにあるときだけ使え、動的には入れません。

`path_alias` / `url_alias` の状態は、作業場所ごとに `.uag/` の下に保存します。サンドボックスに回す呼び出しの `@A{...}` / `@B{...}` は、ワーカーがこの保存先と照らして展開します。ホストの保存先は隔離の境界の外にあるため、ホストの振り分けは、サンドボックスに回す呼び出しでは自分の別名の展開をしません。サンドボックスの `apply_patch` の既定はホストと同じです（`dry_run` を省くとプレビュー、`strip` は、gitの `a/` / `b/` の接頭辞をそろえた後で0）。

移植していないホストのツールは、隔離の境界の外のホストで動いてしまうため、サンドボックスでは使えません。書庫の展開は、上の階層への移動とリンクを拒否し、ファイル数と大きさに上限があります。SQLiteは読み取り専用で開き、画像と文書の処理は大きさに上限があります。パスはすべて、隔離された作業場所からの相対です。これらのツールは、ホストのファイル、機器、ホストの資格情報、ブラウザー、デスクトップにはアクセスしません。MXCの中のコードは外向きのネットワークを使えますが、`git_ops` ではGitのリモートのサブコマンドをまだ公開していません。ホスト専用のサービスとほかのセッションへのアクセスは制限したままです。ホストの資源が必要な操作は、範囲の狭い仲介として別に実装しない限り、サンドボックスでは使えません。

## 独立したWebホストの境界

移行の計画と依存関係の一覧は [`docs/design/UAG_WEB_MIGRATION.ja.md`](../../../docs/design/UAG_WEB_MIGRATION.ja.md) にあります。Webは、マスク済みのツールの説明の受け取り口を `ToolCallbacks.tool_trace` で組み込み、ルームが持つJobの解決処理を `runtime.sub_agent_job_access.register_web_job_runtime_resolver` に登録します。共通の実行環境は、Webホストのモジュールをimportしてはいけません。認証と前面のJobの制御はUAGに残し、ルームとセッションの所有権の確認はホストのアダプターに残します。

### 標準のOTelの利用者属性

OTelを有効にすると、正規の `invoke_agent` スパンには、認証済みのターンなら `user.id`、確認済みのログイン名があれば `user.name` が入ります。CLI / GUIはローカルのOSのアカウントを使います（`user.id` は `local:<hostname>:<username>`）。Web / A2Aが、リモートの利用者の代わりにサーバーのOSのアカウントを入れることはありません。OIDCでは、確認済みの `preferred_username` を使い、企業向けの確認処理は `username` を渡せます。匿名のゲストでは、どちらも出しません。既存の仮名での関連付けのモードでは、元の利用者属性を出しません。利用者属性のために、管理画面の設定や内容の記録のフラグを足す必要はありません。値は512文字までで、制御文字を拒否し、メトリクスのラベルや認可の入力には使いません。

画像生成のテレメトリーと、確認済みの内容の投影は、`DEVELOP_OBSERVABILITY.md` の「Tool and image-generation telemetry」にあります。
