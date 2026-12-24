## [0.8.36] - 2026-12-24

### 変更

- `llmcapa` の最低バージョンを `0.6.29` に上げ、ソースチェックアウト時の下限も同期しました。

## [0.8.35] - 2026-12-23

### 追加

- MXCサンドボックスSDKを1.3.0に更新し、Windows向けの簡易チェックとLinux／Windowsの統合テストを追加しました。

### 変更

- 日常的なコマンド、HTTPS通信、デスクトップ制限、ワーカー起動、タスクリストの扱いを確認するサンドボックス受け入れテストを拡充しました。MXC SDKのデータ取り扱いを文書化し、Unixソケットのパスを短縮しました。

### 修正

- Windowsサンドボックスワーカーの起動を改善し、時間のかかるWindowsプローブが完了するまでの待機時間を延ばしました。

## [0.8.34] - 2026-12-23

### 変更

- `llmcapa` の最低バージョンを `0.6.28` に上げ、ソースチェックアウト時の下限も同期しました。
- 天気取得ではOpen-Meteoを優先し、利用できない場合はwttr.inへフォールバックします。Open-Meteoで都市を検索できない場合は、Nominatimでも検索します。

## [0.8.33] - 2026-12-21

### 追加

- A2AサーバーのMXCサンドボックスをオプトイン方式にしました。

### 変更

- MXCヘルパーパッケージに `seatbelt_smoke.mjs` を含めました。

### 修正

- A2Aのホスト実行モードで外部コンテンツを隔離し、ツールを公開して添付ファイルを準備するようにしました。
- ローカルメッセージングで作業依頼を受け取った側が返信する方法を明確にしました。

## [0.8.32] - 2026-12-21

### 追加

- 設定、ログ、ツール有効化、メモリ CRUD、プロファイル、プロジェクト／ルームメモリを操作する A2A `/agui` エンドポイントを追加しました。設定済みプリンシパル専用の `/agui/me/memories` も含みます。
- AG-UI の `image_progress` イベントで画像生成の進捗を配信します。
- ローカルメッセージングの状態照会を追加し、ホストの状態ハンドラーや Web のプライベートルームへ作業依頼を届けられるようにしました。

### 変更

- A2A の実行を設定済みメモリプリンシパルの下で行い、プロジェクトロールを保持し、ワークスペース用プロジェクトの代替判定に起動時の作業ディレクトリを使います。
- `llmcapa` の最低バージョンを `0.6.26` に上げ、ソースチェックアウト時の下限も同期しました。
- Bedrock のセットアップ、認証情報、ツール検索の説明を拡充し、リリース手順で `mdformat` を必須にしました。

### 修正

- JSONL メモリへの書き込みを同期し、旧形式メモリの安定 ID を解決します。グループを検証できないIDではディレクトリ再照合を行いません。
- プロファイル再構築用のセッションストアを分離し、設定変更を直列化しました。サンドボックスがない場合にツール有効化を拒否します。
- GUI、Web、A2A 間のローカル作業依頼を修正し、指示ファイル入力欄に入力されたコマンドを正しく実行します。

## [0.8.31] - 2026-12-20

### 変更

- `llmcapa` の最低バージョンを `0.6.25` に上げました。
- リリース手順スキルを更新し、ユーザーが承認した既存変更を安全に先行コミットして続行できるようにしました。

## [0.8.30] - 2026-12-20

### 追加

- Bedrockの既定経路をConverse APIにし、既定モデルを `global.openai.gpt-6-luna` にしました。
- `exec` ツールの出力をストリーミングし、バックグラウンド実行と自動分割を追加しました。実行完了の通知もLLMに届けます。

### 変更

- `llmcapa` の最低バージョンを `0.6.24` に上げ、起動時のバージョン確認も合わせました。
- Bedrock Converse のプロンプトキャッシュが llmcapa のモデルごとのプロンプトキャッシュ記録に従うようになりました。Converse 経路で明示キャッシュに対応していないと記録されたモデルには cachePoint を送らず、TTL とブレークポイントの配置場所は記録の許容値に丸めます。記録のないモデルは従来どおり再試行で合わせます。

### 修正

- 起動バナーに解決済みのBedrockルートと認証方式を表示し、BedrockのAPIキーをクライアント単位に限定して、Messagesルートでも使うようにしました。
- `bash_exec` と `pwsh_exec` を動的に読み込めるようにしました。
- Modbusのクライアント呼び出しをpymodbus 3.16に、OPC UAのスキャン読み取りをasyncua 2.xに合わせました。
- OSスケジュールで `at` デーモンの前提条件を確認し、終了時に保留中のタイマーを警告するようにしました。
- UCPクライアントを2026-04-08仕様に合わせました（支払い、受け渡し、チェックアウト行ID、Idempotency-Key）。

## [0.8.28] - 2026-12-17

### 追加

- Meta ResponsesモデルとBedrock Responses／Messages APIで、クライアント側のツール検索に対応しました。Bedrock MessagesのInvokeModelルートはオプトインで利用できます。
- surfaceごとの `llmcapa` ツール検索レコードと、Bedrock向けのツール検出に対応しました。

### 変更

- `llmcapa` の最低バージョンを `0.6.22` に上げ、起動時のバージョン確認も合わせました。
- computer-useの検出を先行して行い、ツール検索とcomputer-useが混在する場合の処理を調整しました。Bedrock Messagesの補助呼び出しでは、選択したリージョンとSDK依存関係を使います。

### 修正

- Bedrockのツール検索検出が利用できない場合や対象外の場合は、検索を実行しないようにしました。ストリーミングResponsesでのクライアント側検索呼び出しにも対応しました。
- Bedrockのオプトインを含むMessagesルートで画像添付を扱い、補助Messages呼び出しでは未対応のtemperature設定を送らないようにしました。
- Geminiテレメトリー用 `env_get` テストスタブがデフォルト引数を受け取れるようにしました。

## [0.8.27] - 2026-12-16

### 追加

- `git_ops` に安全なGitLab CLI連携を追加し、対応するGitLab操作で `glab` を使用します。
- `UAGENT_VERBOSITY` に共通の出力トークン上限を連動させました。`low` は2,048、`medium` は4,096、`high` は8,192です。

### 変更

- `llmcapa` の最低バージョンを `0.6.21` に上げ、起動時のバージョン確認も合わせました。

### 修正

- BitChatの起動状態管理とニックネームのエンコードを強化しました。
- vLLMの推論予算を出力上限内に収め、回答用トークンを確保します。未確認のResponses API verbosity項目は送信しません。

## [0.8.26] - 2026-12-16

### 追加

- 実行境界とアイドル時間経過後に長期記憶を統合し、自然文による明示的な記憶要求を即時保存します。
- 記憶の保存通知をユーザーに表示し、セッション終了時の統合条件をユーザー発話1回まで引き下げます。

### 変更

- プロジェクトを考慮した順位付け、重複候補の扱い、検索内容に応じたn-gram証拠の適用により、長期記憶の検索と投影を改善します。
- 保存通知を発生元のユーザーID・ルーム／セッションに限定し、有界キューで直列処理します。通知を翻訳し、実装済みの3層記憶システムに合わせて設計・受け入れテスト資料を更新します。
- GitHub固有の操作では、インストール済みかつ認証済みなら `gh` CLI を優先し、ローカルGit操作には `git_ops` を使います。

### 修正

- 記憶の検索・通知で所有者とプロジェクトの境界を保持します。プロバイダーエラーやユーザー中断後の統合を抑止し、無効化設定を尊重し、状態をアトミックに保存して、リモートターンを対象から除外します。

## [0.8.25] - 2026-12-15

### 追加

- `:skills <名前> [依頼]` で、名前を指定してスキルを実行できるようにしました（プラグインのスキルは `<プラグイン>:<スキル>`）。その名前のコマンドがなければ、`:<名前> [依頼]` でも実行できます。コマンドが常に優先され、近道がコマンドと重なるスキルは `:skills` に実行方法を表示します。CLI のタブ補完と Web のコマンド選択で、スキル名と `:skills trust` / `untrust` / `trusted` を選べます。
- Claude Code と同じく、スキルの frontmatter の `disable-model-invocation: true`（ユーザーだけが実行。モデルに渡す一覧に入らず、モデルは読み込めない）と `user-invocable: false`（モデルだけが使う）に対応しました。

### 変更

- `llmcapa` の最低バージョンを最新公開版の `0.6.20` に上げ、起動時のバージョン確認も合わせました。
- 組み込みモード（`--embedded`）では、現在のプロジェクトを信頼済みとして扱います。0.8.24 より前と同じく、`:skills trust` なしでプロジェクトのスキルを読み込みます。
- スキルの一覧をモデルに伝えるときは、`skills_load` と `skills_read_file` を自動で読み込みます（`--enable-tool` で指定したツールの後ろに並びます）。`tool_load` が隠れている組み込みモードでも、スキルを使えます。
- モデルが `skills_load` で読み込んだスキルを、`:skills` で選んだスキルと同じように扱います。指示を途中で切らず、有効な間は履歴の縮約や圧縮でも残し、同じスキルを二度読み込んでも指示を二重に送りません。

## [0.8.24] - 2026-12-15

### 追加

- Agent Skills：プロジェクトとホームディレクトリの `.agents/skills` を探すようにしました。セッション開始時に、使えるスキルの名前・説明・場所をモデルに伝えます（`UAGENT_SKILLS_CATALOG=0` で無効）。
- どのプロジェクトのスキルを読み込むかを決める `:skills trust`、`:skills untrust`、`:skills trusted` を追加しました。

### 変更

- プロジェクトのスキルは、信頼したプロジェクトからだけ読み込みます。プロジェクトの `./skills`、`./.uag/skills` などを使い続けるには、そのプロジェクトで `:skills trust` を実行してください。
- 同じ名前のスキルは、ユーザーのものよりプロジェクトのものを優先します。
- `skills_load` は、コロンを含む frontmatter の値を受け付け、スキルに同梱されたファイルを一覧にします。スキルの探索には深さと数の上限を設けました。

### 修正

- Agent Skills：スキルカタログを解決済みのツール設定に合わせ、ツール無効時やSandboxモードでは表示しないようにしました。
- Webルーム：スキルカタログの更新にルーム自身のセッションを使い、Sandboxルームでホスト側のスキルが公開されないようにしました。また、`:skills trust` ではルームのディレクトリを信頼対象にします。
- Anthropic HTTPX 2 クライアントのテストで、import 順序に依存しないよう、モジュール名ではなく型で httpx オブジェクトを判定するようにしました。

## [0.8.22] - 2026-12-15

### 変更

- メンテナンスリリースです。0.8.21 からユーザー向けの変更はありません。

## [0.8.21] - 2026-12-14

### 追加

- ツールトレースに Python ソースファイルとテスト対象を表示するようにしました。

### 変更

- `llmcapa` の最低バージョンを最新公開版の `0.6.19` に上げ、起動時のバージョン確認も合わせました。

### 修正

- 依存関係のインストールを直列化し、import の競合を避けるようにしました。
- キューに入っていた入力を、実行時に再表示するようにしました。

## [0.8.20] - 2026-12-14

### 追加

- SBOM生成で依存関係のスコープとグループを報告し、Pythonの任意依存関係を認識するようにしました。requirementsのバージョン制約と、認識できる依存パッケージのライセンス宣言も保持します。

### 変更

- Vertex AI Expressモードでは、プロジェクトが必要なInteractions APIではなくGenerateContentを使うようにしました。プロバイダーのエラーを読みやすいテキストに整形して長さを制限し、LLMラウンドの失敗をスピナーの状態に反映します。
- 英語のメッセージカタログと翻訳テンプレートを再生成し、翻訳プレースホルダーを検証するCIチェックを強化しました。

### 修正

- SBOMの依存関係解析でnpm lockfileのメタデータを扱い、CycloneDX／SPDX出力にスコープとライセンス情報を含めるようにしました。

## [0.8.19] - 2026-12-13

### 変更

- 構造化コンパクション：検証で却下された項目・理由を記録し、booking decision の表現もマトリクス結果に表示するなど、診断情報を改善しました。

### 修正

- 構造化コンパクション：文章やコードフェンス内に埋め込まれたJSONオブジェクトを読み取り、JSON解析エラーの位置を示すようにしました。fact・decision status・quote・source reference の要件を明確にし、不要な修復ラウンドを減らしました。
- 構造化コンパクション：モデル上限の範囲内で応答予算を32k tokenへ引き上げ、文字列形式の caveat／revisit phrase を受け入れ、delta の参照元がない場合は項目の参照元から補うようにしました。
- 履歴のコンパクション：プロバイダーやホストUIに要約時の推論を表示・転送しないようにしました。
- 割り込み処理：プロバイダーのリクエスト／キャッシュの後処理は維持しつつ、会話履歴へ合成の「Stop」ユーザーメッセージを追加しないようにしました。
- MCP：処理開始時点ですでにキャンセルされている場合、stale ではなく cancelled として一貫して報告するようにしました。

## [0.8.18] - 2026-12-13

### 修正

- OpenAI Responses：前回の応答以降に追加されたユーザーメッセージを、最新の1件だけでなくすべて次のリクエストへ送るようにしました。スキルの指示と実行プロンプトなど、複数メッセージからなるターンが欠落しません。履歴全体のサニタイズを回帰テストに追加しました。

## [0.8.17] - 2026-12-13

### 追加

- 添付：PDF を Claude にそのまま `document` ブロックで渡せるようにしました（AG-UI・Web UI・GUI）。llmcapa がそのモデルのファイル入力を対応と答え、ファイルが24 MiB・100ページ以内で、`--attachment-native` が `auto` のときに限ります。それ以外は、これまでどおりパスで渡します。
- 添付：PDF を Gemini API のモデルにそのままインラインで渡せるようにしました（generateContent と Interactions API。AG-UI・Web UI・GUI）。llmcapa がそのモデルのファイル入力を対応と答え、ファイルが32 MiB・1000ページ以内で、`--attachment-native` が `auto` のときに限ります。会話全体では、新しい PDF から合計1000ページまで送ります。Vertex AI には、これまでどおりパスで渡します。
- 添付：PDF を OpenAI のモデルにそのまま渡せるようにしました（Chat Completions の `file` パート、または Responses API の `input_file`。AG-UI・Web UI・GUI）。llmcapa がそのモデルのファイル入力を対応と答え、ファイルが32 MiB 以内でページ数を数えられ、`--attachment-native` が `auto` のときに限ります。会話全体では、新しい PDF から合計 45 MiB まで送ります。Azure OpenAI には、これまでどおりパスで渡します。
- 添付：Word・Excel・PowerPoint・RTF・ODT の文書を、OpenAI のモデルにそのまま渡せるようにしました（Responses API の `input_file`。AG-UI・Web UI・GUI）。そのラウンドが Responses API を使い、llmcapa がそのモデルでその形式を受け付けると答え、ファイルが32 MiB 以内で、`--attachment-native` が `auto` のときに限ります。Chat Completions は PDF しか受け付けないので、その場合はこれまでどおりパスで渡します。リクエスト内の 45 MiB の予算は PDF と共有します。
- 添付：`--attachment-native-max-pages`／`UAGENT_ATTACHMENT_NATIVE_MAX_PAGES` で、1リクエストでそのまま送る PDF のページ数（1ファイルにも、リクエスト内の PDF 全体にも効く）を決められるようにしました。既定の 0 では各プロバイダーの上限のまま（Claude 100、Gemini 1000、OpenAI 制限なし）です。値は llmcapa にあるモデル自身の上限を超えないので、1M トークンの文脈を持つ Claude のモデルは、引き上げれば600ページまで送れます。1ページごとにテキストと画像のトークンを使うため、Claude は引き上げない限り100ページのままです。
- サンドボックス：サンドボックスで動くターン（AG-UI/A2A、サンドボックスを有効にした Web・GUI・CLI）でも `audio_transcribe` を使えるようにしました。ターン自身の作業場所にあるファイルを、ホストが代わりに文字起こしするので、API キーとネットワークはサンドボックスに渡りません。受け付けるのは作業場所の相対パスだけで、リンクは断り、ファイルの大きさは `--attachment-transcribe-max-bytes`（既定 25 MiB）で制限します。AG-UI は、音声の添付にはこのツールを使うようモデルに伝えます。

### 変更

- 依存：共通の自動インストーラーが扱う依存パッケージ（遅延 import、選んだプロバイダーの SDK、llmcapa）を、`pyproject.toml` が宣言する最低バージョンに保つようにしました。最低バージョンは、インストール済みの uag のメタデータから読みます。古ければ `UAGENT_AUTO_INSTALL` の方針に従って上げます。上限より新しいものを下げることはありません。入っていなければ、宣言どおりの指定で入れます。動いているプロセスがすでに読み込んだパッケージは、ディスク上で上げ、再起動後に新しい版を使います（インストーラーがそう表示します）。CLI の起動時の事前読み込みは、下限を下回る SDK を読み込まないので、最初の import の前に上がります。`packaging` を必須の依存に加えました。起動時の llmcapa の確認もこの最低バージョンを使うので、別の定数をそろえておく必要がなくなりました。
- 依存：プロバイダー SDK の最低バージョンを、CI で試している版に上げました。`openai>=3.66.0`、`anthropic>=2.20.0`、`google-genai[httpx]>=3.9.0,<4`、`xai-sdk>=1.21.0` です。下限のなかった `openrouter>=1.3.277`、`zai-sdk>=0.2.3`、`together>=3.6.0` にも下限を付けました（`test` エクストラの `openai`・`anthropic` も同じです）。これより古い SDK は試していませんでした。
- Gemini・Vertex AI の Interactions API：UAG が読む応答の形を、すべてのリクエストで `Api-Revision: 2026-05-20` ヘッダー（現在の既定）により固定するようにしました。Google が既定の改訂を変えても、応答の形が知らないうちに変わることはありません。
- 添付（AG-UI・Web UI・GUI）：上限をオプションで変えられるようにしました。`uag`・`uaga`・`uagw`・`uagg` の `--attachment-max-count`、`--attachment-max-total-bytes`、`--attachment-inline-max-chars`、`--attachment-native auto|off`、`--attachment-native-max-bytes`、または対応する `UAGENT_ATTACHMENT_*` 環境変数で指定します。`GET /agui/capabilities` で AG-UI の実際の上限を取れます。添付をモデル自身の入力形式でも送るか、パスだけで渡すかを、1つの共通の判断で決めます。AG-UI と Web UI は、プロバイダーとモデルが画像を受け付けるときだけ画像として送るようになりました（GUI と CLI が使っていた確認と同じです）。受け付けないときはパスで渡します。

## [0.8.16] - 2026-12-11

### 修正

- Web UI：サンドボックスを有効にしているとき、アップロードしたファイルをターンの前にルームのサンドボックスの作業場所へコピーし、モデルにそのパスを渡すようにしました。ツールから読めるようになります（ホストのパスはサンドボックスから読めませんでした）。画像と一緒に送ったファイルも、メッセージで伝えるようにしました。

### 追加

- AG-UI：`GET /agui/sessions/{threadId}/messages/{taskId}/attachments/{n}`で、過去のターンで保存した添付をダウンロードできるようにしました（保存した型で、いつもダウンロードとして返します）。クライアントは履歴の添付を表示できます。
- AG-UI：添付をサーバーの作業ディレクトリの下（`.uagent_agui_uploads/<ストアの名前空間>/<taskId>/`。タスクストアごとに分けるので、作業ディレクトリを共有するリスナー同士でも混ざりません）に保存し、ターンごとに隔離されたツールの作業場所（`attachments/<taskId>/…`）へコピーして、モデルにそのパスを渡すようにしました。PDF・Officeファイル・圧縮ファイルなどをサンドボックスのツールで処理できます。メッセージでは、PDF・Office・EML・RTFには`document_extract`、zipには`archive_ops`を案内します。ファイルはセッションの削除や保存期間による削除のときに消えます。
- AG-UI：`POST /agui/run`で`attachments`（`[{name?, mediaType, data}]`、base64。最大8件・合計10 MiB）を受け付けるようにしました。画像は画像入力としてモデルに渡し、テキストのファイルは本文にも埋め込みます。タスクの記録には名前・型・大きさ・保存先だけを残し、以降のターンとセッション履歴にその記録が残ります。
- AG-UI：セッション一覧に`activeRunId`（そのスレッドで動いている実行。無ければ`null`）と`title`を加え、`POST /agui/sessions/{threadId}/title`でセッションのタイトル（200文字まで）を設定・消去できるようにしました。タイトルは両方のタスクストアに保存します。

### 変更

- `:skills apm use`：`:skills`と同じく`UAGENT_SKILL_INJECTION`に従うようにしました。既定では、APMのスキルをそのターンのユーザーメッセージとして追加します（実行の指示と付属ファイルの案内は`:skills`と同じです）。`system`にすると、以前の`[SKILL]`のsystemメッセージになります。
- `:skills`：明示的に呼び出したスキルを、会話全体より前に入れるsystemメッセージではなく、そのターンのユーザーメッセージとして履歴の末尾に追加するようにしました。セッションの途中でスキルを適用しても、履歴全体をキャッシュなしで送り直すことがなくなります。有効なスキルのメッセージは、ローカルの縮約やClaude・xAIのサーバー側コンパクションでも残します。スキルを終えるときは、メッセージを消さずに終了の印を付けます。`UAGENT_SKILL_INJECTION=system`で以前の動きに戻せます。
- スキル：スキルをfrontmatterの名前ではなくディレクトリで区別するようにしました。探す場所が違う同じ名前のスキル（たとえば`~/.claude/skills`と`./skills`）が、互いのpinやフックを上書きしなくなります。同じ名前の有効なスキルが複数あるときに`finish_skill`へ名前を渡すと、どれかを勝手に終わらせず、パスの一覧を付けたエラーを返します。
- スキル：`allowed-tools`に、文字列のほか文字列のリストも書けるようにしました。Claude Codeのツール名（`Read`、`Bash(git log:*)`、`Grep`など）は、対応するuagのツールにします。uagに相当するもののないClaude Codeのツールは、黙って捨てずに、検証と`skills_load`の`allowed_tools_ignored`で知らせます。
- スキル：スキルメッセージで、付属ファイルの場所と、必要なときだけ`skills_read_file`で読むことを伝えるようにしました。`skills_read_file`はファイル全体ではなく行の範囲（`start_line`／`max_lines`、既定500行）を返し、続きを読むための`total_lines`と`next_start_line`を付けます。スキルの一覧では、SKILL.mdをfrontmatterの終わりまでしか読まないようにしました。
- `:skills`：確認文に、スキルが登録するフック（それぞれが実行するコマンド、HTTPの宛先、MCPツール）を表示し、何かを実行するフックがあるときは警告し、スキルの検証のエラーと警告も表示するようにしました。確認から読み込みまでの間にSKILL.mdのフックが変わった場合は、有効化を取り消してキャンセルします。

## [0.8.15] - 2026-12-11

### 追加

- AG-UI：`GET /agui/sessions`でセッション（A2Aのコンテキスト）を最後の動きが新しい順に、ターン数・`active`フラグ・冒頭の文とともに一覧できるようにし、`GET /agui/sessions/{threadId}/messages`でセッションのユーザーとアシスタントの履歴を全部取れるようにしました。どちらも`UAGENT_A2A_AGUI_ENABLED`とbearer認証の下にあり、`pageSize`／`pageToken`でページを送ります。SQLiteタスクストアには、コンテキスト別の問い合わせ用にcontextIdのインデックスを追加しました。
- AG-UI：`POST /agui/sessions/{threadId}/fork`で、セッションの完了したターン（全部、または先頭から`throughTurn`件）を新しいセッションにコピーし、元とは別に続けられるようにしました。元のセッションは変わりません。
- A2A：動きのない状態が30日続いた会話を自動で削除するようにしました（`UAGENT_TASK_STORE_RETENTION_DAYS`、`0`で無効）。会話は丸ごと消し、実行中のタスクがある会話は消しません。サーバーの起動時と6時間ごとに動きます。`uaga --prune-tasks [--older-than-days N] [--dry-run] [--vacuum]`で1回だけ掃除して終了できます。
- AG-UI：`DELETE /agui/sessions/{threadId}`でセッションを削除できるようにしました（タスクの実行中は409）。
- Grok：llmcapaが`"on_demand"`方式を持つと報告するモデルで、xAIのオンデマンドのサーバー側コンパクションを使うようにしました。新しいユーザーターンで、それより前の履歴が`UAGENT_XAI_COMPACTION_MIN_TOKENS`（50000）以上あるとき、`UAGENT_XAI_COMPACTION_IDLE_MIN`（10）分以上空いた後か、リクエストがモデルの長文脈料金のしきい値に届く前に圧縮し、履歴とモデルが変わらない間は圧縮結果を使い続けます。失敗したときは履歴全体を送ります。`UAGENT_XAI_SERVER_COMPACTION=off`で無効にできます。

### 変更

- `llmcapa`の最低バージョンを`0.6.18`へ引き上げ、起動時のバージョン確認も統一。確認では、uag が宣言する下限と、組み込みの下限の両方を求めます。開発用のインストール（`pip install -e .`）では宣言の下限がインストール時のまま残りますが、`git pull` で下限が上がった直後でも llmcapa を更新します。0.6.18 ではファイル入力のデータが直ったため、受け付ける OpenAI のモデル（gpt-5.2、gpt-5.4）と Gemini 2.5 Flash にも PDF を直接送るようになった。
- サーバー側コンパクションに対応するかを、llmcapaがそのモデルを知っていればllmcapaの`server_compaction_forms`で決めるようにしました（Claudeはオンデマンド方式、OpenAI/AzureのResponsesはthreshold方式）。llmcapaにコンパクションの情報が無いモデルは、これまでの規則のままです（Claudeはモデル名の規則、OpenAI/Azureは有効）。llmcapaはモデルごとにコンパクションを止めることはできますが、経路が対応していないプロバイダで動かすことはありません。
- セッションストア：サーバー側コンパクションの状態を、プロバイダごとに`server_compaction_states`へ保存するようにしました。既存のClaudeの行は、開いたときに`claude_compaction_states`から移します。
- AG-UI：forkしたレコードの`updated_at`をfork時刻にしました（`created_at`は元のターンのまま）。新しいforkは保存期間の判断で最近の動きとして扱われ、セッション一覧の先頭に出ます。
- A2A：タスクの保存先を既定でSQLiteに変更し、会話の継続と再起動後の復旧がサーバー再起動後も働くようにしました。保存ファイルは待ち受け先（アドレスとポート）ごとに`<状態ディレクトリ>/a2a/`の下に分かれます（既定の`0.0.0.0:8765`は`tasks.sqlite3`、`0.0.0.0`のそれ以外のポートは`tasks-<ポート>.sqlite3`、それ以外のアドレスは`tasks-<アドレス>-<ポート>.sqlite3`）。そのため、同時に動く複数のサーバーが（同じポートでアドレスが違う場合も含めて）互いの実行中タスクを中断扱いにすることはありません。OSに任せたポート（`--port 0`）ではメモリに保存します。従来のメモリ保存に戻すには`UAGENT_TASK_STORE=memory`、保存ファイルを指定するには`UAGENT_TASK_STORE_PATH`を設定します。

### 修正

- A2A：SQLiteタスクストアで、データベースの親ディレクトリがない場合に失敗せず作成するようにしました。

## [0.8.14] - 2026-12-09

### 追加

- Anthropicのサーバー側コンパクションをアイドル状態からの再開時に追加。コンパクション要求の使用量をターン合計に含め、要約が空の結果は拒否するようにしました。
- Claudeのツール用プロンプトキャッシュ境界を追加。安定版のシステム境界は既定で1時間、ツール境界は5分とし、遅延ツールには境界を設定しないようにしました。

### 変更

- `llmcapa`の最低バージョンを`0.6.14`へ引き上げ、起動時のバージョン確認も統一。

## [0.8.13] - 2026-12-08

### 追加

- メインプロバイダーがAlibabaの場合、Alibaba Cloud/Qwenを意思決定プロバイダーの既定値に設定。

### 変更

- `llmcapa`の最低バージョンを最新公開版の`0.6.13`へ引き上げ、起動時のバージョン確認も統一。
- `anthropic`の最低バージョンを`2.0.0`（APIバージョン`2026-10-21`）へ引き上げ。

### 修正

- Claude: `xhigh`/`max`のeffortをドキュメント記載のモデル別対応に従って送信し、直接のAnthropic接続ではthinkingの要約表示を要求。Claude 5以降と、サンプリングパラメータを受け付けないSDKでは送信しないように変更。
- Claude: ツール使用ターンで署名付きthinkingブロックをそのまま再送し、userメッセージ内で`tool_result`ブロックを先頭に配置。`max_tokens`/`refusal`/`pause_turn`の停止理由を通知。
- Anthropic SDK 2.x: クライアントを`httpx2`のオブジェクトで構築し、UAGのタイムアウトとTLS検証設定が失われないように修正。互換ゲートウェイには`X-Api-Key`を明示的に送信。
- Claude: 直接のAnthropic接続で自動プロンプトキャッシュ（トップレベルの`cache_control`）を有効化。`UAGENT_DEBUG`有効時はリクエストごとのキャッシュ使用量も記録。
- GeoIPの帰属表示とサードパーティライセンス表記を修正し、PyMuPDFの自動インストールを削除してpypdfを使用。

## [0.8.12] - 2026-12-07

### 変更

- `llmcapa`の依存バージョン下限と起動時のバージョン確認を`0.6.12`に統一。

## [0.8.11] - 2026-12-06

### 追加

- プロジェクト指示ファイルの選択プロンプトで、CLI・GUI・Webから最初のタスクを直接入力できるようにしました。
- スキルの合成方法を含む、オブジェクト指向スキルのユーザーガイドを追加。

### 変更

- `llmcapa`の最低バージョンを、最新公開版の`0.6.11`へ引き上げ。
- プロジェクト指示ファイル選択プロンプトを、対応する38言語すべてに翻訳。

### 修正

- オブジェクト指向スキルのメソッドプロンプトに、参照先のスキーマ文書を含めるよう修正。

## [0.8.10] - 2026-12-05

### 修正

- サブエージェントのジョブ関連ツールを必要になるまで遅延し、LM Studio Responses向けリクエストを正しく整形するよう修正。
- A2Aのコンテキスト継続と処理結果を正確に記録するため、解決済みの元プロファイルを一貫して使い、取得する履歴を直近のターンに限定するよう修正。
- A2A初回検証の失敗を、根本原因に基づいて分類するよう修正。
- サーバーが一時ポート（ポート0）を使う場合にも、A2Aペアリングコードを表示するよう修正。

## [0.8.9] - 2026-12-04

### 追加

- Alibaba Cloud Model Studio（Qwen）用のプロバイダー別名として、`qwen`、`qwen-cloud`、`qwencloud`に対応。

### 変更

- `llmcapa`の最低バージョンを、最新公開版の`0.6.10`へ引き上げ。

### 修正

- A2Aタスクのセッション分離とプロセス間レジストリロックを強化。サンドボックスのクリーンアップ失敗時にセッションロックを解放し、ロック待機後にキャンセル状態を再確認。広告停止が中断された場合もSSDP通知を取り下げ、拒否されたツール確認を直ちに拒否するよう修正。
- ツール失敗を一貫して分類し、関連する回帰テストを安定化。

### ドキュメント

- A2A UPnPディスカバリーのシナリオ別ガイドを追加。

## [0.8.8] - 2026-12-03

### 追加

- 入力欄の下側の罫線に設定中のモデル名を表示し、`UAGENT_RULE_COLOR`で罫線の色を選択可能にしました（デフォルトは水色）。
- 複数行入力の罫線表示を通常の1行入力と揃え、作業ディレクトリまたはhuman_askの質問ラベル、ローカライズされた時計、モデル名を表示します。

## [0.8.7] - 2026-12-03

### 追加

- Cloudflare Workers AI ClefおよびvLLM上のOpenAI Decisions API向けDecision Providerに対応。vLLMの判定モデルとベースURLを設定すると、対応アダプターを自動選択します。

### 変更

- `llmcapa`の最低バージョンを`0.6.7`へ引き上げ。
- A2A discoveryの登録ライフサイクルを強化。初回利用時の検証、稼働確認、明示的なアドレス変更処理、登録情報のアトミック更新に対応し、IPv6のAgent Card URLを正しく生成します。

## [0.8.6] - 2026-12-01

### 追加

- CLI、GUI、Webの各エントリーポイントで、`llmcapa`が依存バージョンの下限を下回る場合に自動修復するようにしました。
- セッション要約の所要時間を表示し、サブエージェントのモデル別使用量とOpenTelemetryスパンを記録するようにしました。
- メディア機能の使用状況をセッション履歴に記録するようにしました。

### 修正

- GUIの修復確認をダイアログ経由にし、Webの修復処理を実際のコンソールストリーム上で実行するようにしました。

## [0.8.5] - 2026-11-30

### 追加

- プロバイダー固有のリクエスト経路を含め、機密情報をマスクしたLLMリクエストエラーをセッションストアに記録し、画像・音声ツールの失敗も記録するようにしました。

### 修正

- 改行を平坦化する前にLLMエラー文をマスクし、メディアツールのエラーを正しいWebプライベートセッションに紐付け、Ollama visionのHTTPエラーをツール失敗として記録するようにしました。

# 変更履歴

## [0.8.4] - 2026-11-30

### 追加

- 全画面CLIの会話記録に`human_ask`の返信を表示し、`python_exec`のソーストレースをシンタックスハイライト。

### 変更

- CLI起動時の`llmcapa`能力カタログの読み込みを避け、セッション終了時のメモリ集約前に対象プロジェクトを固定。
- 起動時に`.env.sec`同期の確認を求めないよう変更。同期時の書き換えや`:env save`で実行時専用の`UAGENT_*`値を保持し、保存済みの単一引用符付き値をdotenvの規則で解析。
- 全画面CLIのプロンプトと表示を改善。pip自動インストール出力によるスピナー／コンソールの上書きを防ぎ、複数行`human_ask`返信後にコンソール表示を再開。返信プロンプトを上側の区切り線に表示し、実行中の割り込み確認をEscでキャンセル可能に。

### 修正

- local-peerの状態確認リクエストがエージェントのターンに混入しないよう修正し、CLIの翻訳関数の名前衝突を解消。

## [0.8.3] - 2026-11-29

### 追加

- Frankfurter と ExchangeRate-API Open Access の参考為替レートを照合し、各プロバイダーの更新日時と換算額を返すツールを追加。
- 全画面CLIにローカライズされた日時と作業ディレクトリ名を表示し、ツール実行表示を時刻付きの簡潔な形式に変更。
- 副作用を伴う操作の確認で、ローカライズされた番号付き選択肢に対応。
- `file_exists` が順序を保った複数パスを確認し、常に統一したJSON形式で結果を返すように変更。
- CLIの指示ファイル選択をUI起動後に行うようにし、選択待ち中の Ctrl+C 終了に対応。

### 修正

- 予測入力はファイルパスまたはDataFrame JSONであり、生のCSVテキストは不可であることを明確化。無効な入力ではトレースバックを出さず、ユーザー向けエラーを返すように修正。
- 起動時に即時ターンを実行する場合、指示ファイル選択を不適切に遅延しないよう修正。

## [0.8.2] - 2026-11-28

### 変更

- `llmcapa`の最低バージョンを`0.6.4`へ引き上げ。

### 修正

- Claudeのnative tool_searchがフォールバックした場合に、`tool_catalog`、`tool_load`、`unload_tool`によるツール探索を維持。
- OpenRouterのtool_search判定で、呼び出し元から渡された能力リゾルバーを尊重しつつ、既定経路では文書化されたwire variantの確認を維持。

## [0.8.1] - 2026-11-28

### 追加

- Claude、OpenAI Responses、OpenRouter、DeepSeek、OpenAI互換プロバイダーにおける、プロバイダー側のツール探索とツール絞り込みを拡張。

### 変更

- `llmcapa`の最低バージョンを`0.6.2`へ引き上げ。

### 修正

- インタープリター終了処理中にストリーム機能をインポートしないよう修正。
- prompt_toolkitの起動とコンソールビューの一時停止が競合しても、全画面ビューを終了し、入力ワーカーがプロセス終了を妨げないよう修正。

## [0.8.0] - 2026-11-26

### 追加

- `human_ask`への応答、マウスによるスクロール・範囲選択・コピー、ドラッグ時の端スクロールに対応した全画面CLIコンソールビューを追加し、キーボード操作の説明を整備。
- `nikkei225jp_chart_data`ツールと、`[TOOL]`トレース出力の任意タイムスタンプを追加。
- 確認なしでローカルUAGの作業状況を共有できるようにしました。

### 変更

- CLIのターン処理をワーカースレッドで実行し、表示チャネル経由で出力を集約して、端末表示を協調制御するようにしました。
- オプションツールのインポートを遅延し、キャッシュ済みマニフェストから非表示ツールを登録。ツールレジストリ、LLMラウンドループ、セッションストアを役割別モジュールに分割。
- LLM／プロバイダーのストリーム、コマンドプロセス、監視ツールにまたがる割り込み処理を改善し、中断されたストリームを適切に終了するようにしました。

### 修正

- コンソールビューの確認プロンプト、補完、画面サイズ変更、一時停止・再開、入力キュー、ストリーム描画を改善。
- パスワード応答がクリップボード・履歴・Emacsマクロ記録に残らないようにし、確認処理の終了と割り込み処理を安定化。

## [0.7.56] - 2026-11-24

### 変更

- `llmcapa`の最低依存バージョンを`0.5.96`へ引き上げ。
- `llmcapa`の能力情報が見つからない場合に、未検出結果をキャッシュしないよう修正。
- `.env.sec`を既定で値のみの形式で保存。
- 起動時に古い`uag-envsec`を自動更新し、必要な関数が不足しているインストールも修復。
- Nostrキーの再生成を安全化し、キー警告・バックエンドエラー・トランスポートツール説明の多言語表示を改善。

## [0.7.55] - 2026-11-23

### 追加

- ローカルの文書・メディアをMarkdownに変換する`markitdown`ツールを追加。初回利用時に依存パッケージをインストールし、ツール対応全ロケールの翻訳を用意しました。

### 変更

- CLIの通常プロンプトを入力待ち中に限定し、履歴・補完・ブラケットペーストを維持しながら、ターン中の先行入力キューとライブプロンプト経路を削除しました。
- 非同期ジョブ、Nostr、bitchatの通知をプロンプト安全な描画経路に通し、入力中の下書きを保持するようにしました。

### 修正

- ターン開始と競合して入力された行を実行中のターン完了後に処理し、ストリーミング出力中の端末表示崩れを防ぐよう修正しました。

## [0.7.54] - 2026-11-23

### 追加

- 応答中に通常のCLI先行入力メッセージを1件キューイングできるようにしました。
- ローカルメッセージングの通知を全対応ロケールに翻訳しました。

### 変更

- 最近のOpenAI GPTおよびoシリーズモデルでは`max_completion_tokens`を使い、履歴要約時にエンドポイントが`max_tokens`を拒否した場合は互換パラメーターで再試行するようにしました。
- 解析済みツール引数を再利用し、ツールスキーマのテキストと関連度トークンをキャッシュするようにしました。
- `UAGENT_SIMPLE_PROMPT`の切り替えを削除し、CLIプロンプトの表示経路を安定化しました。

### 修正

- ストリーミング出力やセッション読み込み出力とスピナー／プロンプト再描画が競合しないよう修正し、`:load`と`:cont`の実行前にコマンドスピナーを停止するようにしました。

## [0.7.53] - 2026-11-20

### 変更

- `llmcapa`の最低依存バージョンを`0.5.93`へ引き上げ。
- unified diffに加えて、`*** Begin Patch` / `*** Update File`形式のパッチにも対応。
- Update File形式の`@@`位置ヒントを反映し、パッチ制御行に似た本文も保持。

## [0.7.52] - 2026-11-18

### 追加

- `apply_patch`ツールカタログの全対応ロケールの翻訳を補完。

### 変更

- ツールのアクション概要とPython実行プレビューの説明を明確化。

### 修正

- Nostrリモートで、キューに入った進捗通知の送信後に返信するよう修正。

## [0.7.51] - 2026-11-18

### 追加

- Vertex AIでIAMおよびApplication Default Credentialsによる認証に対応。

### 変更

- 会話ラウンドが追加された場合に、自動履歴圧縮の投影結果を再利用。
- プロジェクトが設定されている場合、Vertex AIのロケーション既定値を`global`に設定。

### 修正

- Gemini会話履歴の正規化で、ツール呼び出しと結果の一連のターンを保持。
- Provider固有およびセッション内のメタデータが、Providerへの履歴リクエストに混入しないよう修正。

## [0.7.50] - 2026-11-16

### 追加

- Nostr運用、記憶機能、コンテキスト削減手法を説明するPPTX資料を`docs/`に追加。

### 変更

- `llmcapa`の最低依存バージョンを`0.5.87`へ引き上げ。
- Nostrの既定リレーを`relay.primal.net`に変更。
- ルート直下の重複したNostr資料を削除し、保守対象を`docs/`に集約。

### 修正

- タグを含むNIP-17 sealを受け入れ、Relay URIのルート末尾スラッシュ違いを正規化して照合。
- status行の表示前に実行中の`prompt_toolkit`プロンプトを解放し、プロンプトとspinnerの表示衝突を防止。

## [0.7.49] - 2026-11-15

### 追加

- ツールカタログ検索で韓国語クエリをトークン化し、Janomeの品詞ラベルを修正。
- 過去セッション検索に、抽出語の照合とインデックス作成を追加。
- ファイル削除でワイルドカードパターンに対応。

### 変更

- reasoning出力と最終回答を分離。
- Nostr接続時の旧式Bitchatビーコンと、pybitchatのNostrトランスポートを無効化。

### 修正

- ツール実行履歴にGitコミットメッセージを表示。
- ツールレジストリの検出対象選択を修正。

## [0.7.48] - 2026-11-14

### 変更

- ツールの操作結果表示を各言語向けに改善。
- `llmcapa`の最低依存バージョンを`0.5.84`へ引き上げ。

## [0.7.47] - 2026-11-13

### 追加

- NIP-17リスナー起動時に、ノード自身のリレーリストを公開。
- NIP-17返信の送信後にread-back確認を再試行し、返信処理とは分離して検証。
- 受信したNIP-17 gift wrapの復号に失敗した理由を表示。

### 変更

- `llmcapa`の最低依存バージョンを`0.5.83`へ引き上げ。
- CLI起動中に選択中のProvider SDKを事前読み込みし、クライアント生成と依存インストールは従来どおり前景スレッドで実行。

### 修正

- 分離されたWebルームのワーカープロセスでもOTelを初期化・flushし、送信状態をWebプロセスへ反映。
- Windows環境でWebコマンドピッカーを読み込めるよう、`.mjs`をJavaScript MIMEタイプで配信。

## [0.7.46] - 2026-11-12

### 追加

- NIP-17 SDKのテキスト送信テストスクリプトを追加。
- 対話可能になるまでのCLI起動を計測し、llmcapaの検索とプロバイダークライアント初期化の時間を任意で記録。

### 変更

- `llmcapa`の最低バージョンを`0.5.81`へ引き上げ。
- envsecのキーリング起動待ち時間を延長。

## [0.7.45] - 2026-11-11

### 追加

- コードマップ生成でソース走査の進捗を表示。
- NostrリモートCLIに状態照会を追加し、返信の永続化と再試行に対応。

### 変更

- `llmcapa`の最低依存バージョンを`0.5.80`へ引き上げ。
- ローカルでのテスト実行方針を明確化。

### 修正

- Nostrの中断リクエストを確実に終了し、フォアグラウンド処理中の状態照会に対応。
- リレー検索前に返信を永続化し、起動失敗時に状態ワーカーを停止するよう修正。

## [0.7.44] - 2026-11-07

### 追加

- RSS/Atomフィード解析の検索語句と翻訳を追加。

### 修正

- 起動時に不足しているスタンドアロン版`uag-envsec`を修復し、スケジュール実行を含めプロジェクトの自動インストール方針を尊重。

## [0.7.43] - 2026-11-03

### 変更

- 新しいユーザー入力時またはアシスタントの確定回答受信時に古いストリーム表示を消去し、Webチャットの重複・残存表示を防止。

## [0.7.42] - 2026-11-02

### 変更

- セッション全履歴を要約対象にし、ユーザーの目的・成功条件・未完了事項を保持。
- 多言語の確認応答とWebホスト境界を改善し、関連する修正および依存関係の更新を実施。

## [0.7.41] - 2026-11-01

### 追加

- Web UIに、通常のチャット入力と分離した認可済みの動的コマンドピッカーを追加。
- LinuxおよびWindowsで、信頼された起動経路からMXCノードを検出。

### 変更

- Webでツール結果の前後にある推論内容の順序を保持。コロンで始まるテキストは通常のユーザー入力として扱い、モードコマンドがチャット本文に混入しないよう変更。
- タブ復帰時および定期的にWebセッション履歴を再読み込みし、セッションの更新日時に最終使用時刻を反映。
- `llmcapa` の最低依存バージョンを`0.5.76`に引き上げ。
- ツールの実行確認で、承認・拒否・全許可の多言語表現を認識し、候補も表示。
- セッション全履歴を要約対象にし、要約でユーザーの目的・成功条件・未完了事項を保持。

## [0.7.40] - 2026-10-31

### 追加

- OpenTelemetryのローカル送信診断を追加。読み取り専用の`:otel`コマンドではLLMプロバイダーを初期化しないよう変更。
- Web UIで送信したユーザーメッセージを即時表示し、サーバーから届く正式なメッセージと照合。WebSocket送信に失敗した場合は入力内容を保持。

### 変更

- OpenTelemetryの出力をGenAIセマンティック規約優先にし、キャンセルおよび無効化された結果を保持。
- リクエスト単位のプロバイダー報告トークン使用量を使用。出力使用量がない場合は推定値を実測値として扱わず、無関係な使用量スナップショットの差し引きやツール引数の二重カウントを回避。

## [0.7.39] - 2026-10-30

### 追加

- ツールの実行前表示を、ローカライズされた簡潔なアクション要約に変更。専用説明のないツールには操作・対象の簡易要約を表示し、`human_ask` のトレースは引き続き抑制。
- `apply_patch` の実行前表示に対象ファイル名を追加。

### 変更

- `llmcapa` の最低依存バージョンを`0.5.74`に引き上げ。

## [0.7.38] - 2026-10-29

### 追加

- UAGインスタンスをUAG Adminに登録するための連携ファイルを生成する`uag admin export`コマンドを追加。
- 入力を文字列として要求するvLLM Responsesエンドポイントに対し、構造化リクエストをJSON形式の会話記録に変換して再試行する互換対応を追加。

### 変更

- 継続処理が不安定なvLLMエンドポイントでツール呼び出しが繰り返されるのを防ぐため、`previous_response_id`を再利用せず、毎回会話履歴全体を送信するステートレスなResponses API動作に変更。
- Windowsでの管理連携ファイルの排他作成競合への対処を強化。Win32エラーを安全に変換し、並行する別のエクスポートが作成したファイルを保持。
- OTLPエンドポイント未設定時に暗黙のlocalhost向けexporterを作成しないよう変更し、exporterの初回失敗後は以降の送信を停止。

## [0.7.37] - 2026-10-29

### 追加

- vLLM向けに、一般的なreasoning levelを検証済みの数値トークン予算へ対応付け。

### 変更

- vLLMの推論制御で明示的なthinking budgetをreasoning effortより優先し、モデルごとに検証したcapabilityに基づくマッピングに変更。
- 起動時のツール先読みを既定で無効化し、明示的に有効化した場合も同期実行に変更。先読みスレッドによるバックグラウンドの依存インストールを防止。
- MCP SDKの読み込みをステートフルなMCPトランスポートの利用時まで遅延し、他のMCP操作で不要なSDKインストールが発生するのを回避。
- `llmcapa` の最低依存バージョンを`0.5.72`に引き上げ。

## [0.7.36] - 2026-10-27

### 追加

- OpenAIおよびAzureのResponses APIが返すreasoning summaryをアシスタント出力に表示し、response compaction後も保持。
- 署名付きのproject-scoped membership write integration APIを追加。リクエストのストリーミングに上限を設け、JSON値の型を検証。
- `UAGENT_SHOW_TOOL_RESULTS=2`を追加。CLIの`[TOOL]`トレース本文を、ツール側でローカライズした実行前アクション表示（`TOOL_DESCRIBER`）に置き換え、利用できない場合はマスク済み引数表示にフォールバック。
- `read_file`、`file_grep`、`delete_file`、`create_file`、`apply_patch`、`cmd_exec_json`のmode 2アクション表示を、対応する37ロケールすべてに追加。

### 変更

- 暗号化環境ファイルのサポートに必要な`uag-envsec`の最低バージョンを`0.1.1`へ引き上げ。
- 暗号化環境ファイルの処理を単体のPyPIパッケージ`uag-envsec`へ移行。以前のuagリリースとの互換性を保つため、暗号文は従来形式で生成。

## [0.7.35] - 2026-10-26

### 追加

- macOS Seatbeltサンドボックスに対応し、統合スモークテストとCI検証を追加。

### 変更

- セッション検索の集約処理と`LIKE`照合を修正し、n-gramの文書頻度を再利用。認可済み候補のスコアリング前にprefilterを適用し、結果順序とdiagnosticsを維持しながらMemory retrievalの正確性と性能を改善。
- Memory evaluationのscope provenance検証を強化し、long-memory backendの読み取り失敗を報告。
- sandboxおよびmemory retrievalの文書に検証結果と制約を追記。

## [0.7.34] - 2026-10-25

### 変更

- MXCサンドボックスとRemote Web／A2Aのポリシー文書を拡充し、英語版・各国語版READMEから参照できるようにした。
- 各国語READMEの章立てと見出しを英語版READMEに合わせた。

### 修正

- Linux MXC Bubblewrapの起動とcgroup v2のリソース検証を強化。systemd scopeで非対応のオプションを削除し、probeの診断情報を改善。単一CPU相当のquotaを検証し、`cpu.stat`から集計CPU使用量を監視するよう変更。
- ホスト全体の制限を無効化せず、AppArmorでBubblewrapのuser namespace利用を許可するようUbuntu CIを設定。
- MXCのパス関連テストをLinuxでも実行できるよう修正。

## [0.7.33] - 2026-10-25

### 追加

- ローカルのOpenAI互換Chat CompletionsプロバイダーとしてvLLMに対応。
- 独立したローカルWeb Sandbox roomの並列実行に対応。
- Webセッションにブラウザ単位のguest identityを導入し、ブラウザごとにセッション履歴を分離。

### 変更

- Remote Webとtool-enabled A2AのsandboxでMXC ProcessContainerを既定に設定。
- CIのcheckout actionをNode.js 24対応版へ更新。
- `llmcapa`の最低バージョン要件を`0.5.68`へ引き上げ。

### 修正

- アイドル状態のWeb Sandbox workerを休止し、必要に応じて再開するよう修正。
- tool-less roundでのreasoning無効化を含め、vLLMのreasoning設定を維持。
- WindowsのBiome出力をUTF-8として扱い、lint時のロケール依存デコードエラーを修正。

## [0.7.32] - 2026-10-18

### 修正

- 予測ワーカー枠を原子的に予約し、ネストしたワーカーを実行ごとの上限に含め、ネスト評価が実行上限を消費しないよう修正。終了済みワーカーも速やかに整理。
- Gemini以外のプロバイダーでのキャッシュ設定時にGoogle SDKを読み込まないよう修正し、Gemini固有の型は必要な場合にのみ利用。

## [0.7.31] - 2026-10-17

### 追加

- Sarashina AI providerへの対応を追加。

### 変更

- `llmcapa`の最低バージョン要件を`0.5.65`へ引き上げ。
- project bindingがない認証済みnon-OIDC Web requestでは、信頼済みworkspaceからviewer membership確認後に既定ProjectContextを導出。
- packet probe/sendの確認処理を共通のtool policyへ集約し、tool定義での重複を解消。
- 38言語すべての削除プロンプトから、従来のLLM確認手順を削除。

### 修正

- ユーザー入力の処理前にWeb roomの履歴を初期化。
- modelコマンドにDecision modelを表示。
- Thai／Vietnameseの翻訳で、対象0件の場合の削除指示を維持。

## [0.7.30] - 2026-10-13

### 追加

- セッション履歴の圧縮と保存済み要約の生成に、既定で無効な内容非出力の診断ログを追加。

### 変更

- Tool Result の上限付き保存およびコンテキスト投影の制限を文書化。

### 修正

- ツール結果をセッション履歴へ投影する際、資格情報とバイナリ形式の内容を保護し、安全なtoken/Base64メタデータを保持。
- セッション要約の未処理の末尾を保持し、コンテキスト結果投影の永続化を修正。

## [0.7.29] - 2026-10-12

### 修正

- CI の厳格な i18n 構造監査（`i18n_structure_audit`）に合格するよう、セッション保存無効化の警告メッセージを全 38 言語にローカライズ。

## [0.7.28] - 2026-10-12

### 追加

- Decision Providerに`auto`ルーティングを追加し、`llmcapa`のモデル情報からOpenAI Decisions、OpenRouter Decisions、System One互換APIを選択。

### 変更

- 各プロバイダーの既定モデルを更新（Grok 4.7、GLM 5.3、Qwen 3.7 Plus、Kimi K3など）。
- セッションストアにおけるツールコール識別子の管理をセッションコンテキスト単位に厳密化。
- `llmcapa`の最低バージョンを`0.5.60`へ引き上げ。

### 修正

- Webルーム並行ワーカーにおけるワーカー起動および再接続の競合を解消。

## [0.7.27] - 2026-10-09

### 追加

- OpenAI互換のChat CompletionsとステートレスResponses APIによるPerplexity Router連携を追加。

### 変更

- `llmcapa`最低バージョンを`0.5.59`へ引き上げ、Claude Haiku 4.5の手動thinking budgetと5.5のadaptive effort制御に対応。
- OpenAI・OpenRouter・TypeSafeの各Decision APIで、`llmcapa`の対応質問形式・回答フィールドを検証し、信頼度の校正情報を反映。スコア回答の任意フィールドである`legend`がない場合も受け入れる。
- ローカライズされた出力や任意の環境依存に左右されにくいテストアサーションに変更。

## [0.7.26] - 2026-10-07

### 追加

- typed goal-completion判定に対応するOpenAI Responses API Decision Providerを追加し、設定・セットアップにも対応。

### 変更

- 日本語を含む複数言語のUI翻訳を補完・復元し、runtime markerと書式プレースホルダーを維持。
- coverage reportのツール検索語をローカライズし、英語の別名と回帰テストを拡充。

### 修正

- Windowsで競合する`python-magic`を、インストール許可がある場合に`python-magic-bin`へ置換し、初期化をスレッドセーフ化。
- MCPのwelcome messageで改行を保持し、翻訳回帰を防止。

## [0.7.25] - 2026-10-06

### 修正

- Browser Playwright、PDF export、SBOM、security scanのツール検索に各言語の検索語を反映し、既存の英語別名を維持。
- 検索語の回帰テストを拡充し、Black互換の書式を維持。

## [0.7.24] - 2026-10-04

### 追加

- CLIにバックグラウンドSub-Agent job用ツールを追加し、Web/GUIへのjob lifecycle統合とA2A taskへのjob紐付けに対応。
- `parallel_group` によるSub-Agent chainの並列実行を追加。同じ非空名の連続した独立stepを同時実行し、結果順序を維持、shared storeはgroup barrier後にcommitする。兄弟step間のstore依存とduplicate keyを拒否し、`stop_on_error=true` の失敗groupはpublicationをatomicに中止する。
- Sub-Agent chainに任意のreview gateを追加。reviewerが`approve` / `retry`を返し、`retry`の指摘をworkerへ渡して再実行する。再試行上限まで承認されない場合はstepを`blocked`とし、`stop_on_error`を適用する。

### 変更

- review付きworkerの候補は承認前に`store_key`へ公開せず、`approve`後の最終結果だけを保存。reviewerへworkerのsource contextを渡し、review roundをduplicate判定から区別する。長大なreview候補は切り捨て・部分reviewせず明示的に`blocked`とする。
- Sub-Agentをgoal駆動の自律loopに変更。`max_tool_turns`と`max_agent_rounds`を分離し、regex/sentinel/Decision Provider/LLM fallbackで各roundを判定。reviewerの指摘と上限付きの実Tool実行結果を完了判定へ引き継ぐ。
- `max_rounds`や`sentinel_invalid`など、未完了のSub-Agent loop結果を`status: blocked`として伝播し、partial resultを保持。これによりchain実行で`stop_on_error`を適用可能にする。
- goal駆動Auto-pilotの制御処理を再利用可能なAgentLoop runtimeとして抽出し、provider/UI方針の重複なしにSub-Agentでも同じjudge/continue/complete semanticsを利用可能にする。
- typed goal-completion評価を再利用可能なDecision Provider APIとして抽出。atomic Jev booleanとLayaの逆転選択肢整合性チェックに対応し、Auto-pilotのfallbackとobservability方針は維持。
- Sub-Agentのpermission levelを確実に適用し、provider別Computer Use capability対応のため`llmcapa`最低バージョンを`0.5.54`へ引き上げ。

### 修正

- shared contextのサイズ超過エラーの意味を維持し、Auto-pilotのsentinel完了判定用evidenceを現在のrun内に限定。
- Sub-Agent judgeの出力前にCLI spinnerをクリアするよう修正。

## [0.7.23] - 2026-10-03

### 追加

- Computer Useの操作に、範囲を指定できる承認選択肢を追加。
- 設定済みDecision Providerとモデルを起動バナーに表示（無効時は`none`）。adapterを初期化せずに表示し、ラベルを全38言語に翻訳。

### 変更

- パスの名前変更時に確認プロンプトが重複して表示されないよう修正。
- Auto-pilotの各ラウンドで、初期goalがある場合は古い実行結果を除外しつつ、直前までのassistant結果を累積した完了判定の根拠として保持。
- Auto-pilotのTypeSafe/JevおよびOpenRouter/Jevで、boolean/nullによる完了判定を一括で行うよう変更。判定状態からラウンド予算、call ID、無関係な会話履歴を除き、Layaの選択肢・順序の整合性とLLM fallbackは維持。
- リモートDecision ProviderでUAG共通のHTTP・credential処理を再利用し、安全なHTTPエラー情報を保持。APIキー値の完全一致を秘匿し、失敗したproviderをそのAuto-pilot実行中は無効化。
- Jevの選択肢confidenceを校正し、共通の`DecisionAnswer.confidence`には選択肢の確率を設定。分布集中度のconfidenceはprovider metadataとして保持。

### テスト

- 0ラウンド目でのweather回答、boolean結果の組み合わせ、不正回答時のfallback、provider別capability判定をカバー。
- `UAGENT_DECISION_LIVE_TEST=1`で有効化するTypeSafe/JevおよびOpenRouter Decisions/Jevのlive smoke testを追加。

## [0.7.22] - 2026-10-02

### 追加

- 共通のdecision model、registry、settingsを備えた設定可能なdecision provider基盤を追加し、Laya、OpenRouter、type-safe providerに対応。
- Auto-pilotのdecision observabilityと、判定結果の一貫性チェックを追加。

### 変更

- Auto-pilotのセットアップとコマンドを拡張し、decision providerの設定・利用に対応。decision providerの設計とWindowsでのLayaセットアップをドキュメント化。

### 修正

- WindowsのLaya sessionで、CLIのnative tool起動前にPyTorchをpreloadするよう修正。

## [0.7.21] - 2026-10-01

### 追加

- 共通のcomputer-use runtimeを通じて、Anthropicのネイティブcomputer toolsetとMeta Muse Sparkのcomputer-useに対応。

### 変更

- computer-useのprovider対応状況、実装状況、および今後の機能計画をドキュメントに反映。

### 修正

- reasoning-aware runtimeとlegacy OpenAI fallbackの両方でFoundry Localの推論出力を正規化し、未対応の `reasoning_effort` を除外。その他のリクエスト設定は維持。
- skillからLLMへ処理を引き継ぐ間もCLIを実行中状態に保ち、spinnerの完了表示を正しい位置に表示。

## [0.7.19] - 2026-09-29

### 追加

- Foundry Localの進捗状態表示を追加。モデルが出力するinline `<think>`境界は状態表示の切り替えにのみ使用します。
- `UAGENT_DEBUG_OPENAI_RUNTIME=1`によるFoundry Localのリクエスト/応答メタデータ診断を追加。プロンプト、応答本文、ツール引数は記録しません。

### 変更

- `llmcapa`の最低バージョンを`0.5.47`に引き上げ、それ以降のバージョンも許可。

## [0.7.18] - 2026-09-28

### 追加

- backend pagingに上限を設けた、認可対応のOpenTelemetry trace-query projectionを
  追加。

### 変更

- modelのcontext windowに応じてhistory summary chunkのサイズを決定し、サーバーが
  compactを処理する場合はローカルのauto-shrinkを停止。

### 修正

- trace retrievalと認可処理をevent loop外で実行し、共有deadlineでworker待機を制限。
  timeoutより所有権無効化を優先して応答。

## [0.7.17] - 2026-09-27

### 変更

- 1回のユーザー操作あたりのLLM/toolラウンド既定上限を128から512に引き上げ。
  `UAGENT_MAX_TOOL_ROUNDS`による明示的な上書きは引き続き利用可能。
- `llmcapa`の固定バージョンを`0.5.44`に更新。
- OIDC/エンタープライズIDおよびsession portabilityに関するREADME翻訳・利用ガイドを更新し、README翻訳一覧を簡潔化。

### 修正

- Providerへメッセージを送る前にWeb actor metadataを除去。
- Markdownリンク表示時に末尾の句読点がURLへ含まれないよう修正。

## [0.7.16] - 2026-09-24

### 追加

- CLIとWeb APIから利用できる、暗号化UAG sessionのエクスポート/インポート機能v1を追加。
- ツール呼び出しサイクルの反復を検知し、エージェントのループを停止する機能を追加。

### 変更

- 連続ツールラウンドに上限を設け、spinnerを安全に終了し、loop guard停止時に古いResponses API continuation IDを消去。
- `llmcapa`を`0.5.43`に固定。
- Auto-pilotの停止動作を明確化し、Memory V3の状態ドキュメントを現状に合わせて更新。

## [0.7.15] - 2026-09-24

### 追加

- イベントACK、lease claim、期限切れclaimの回収を備えたscheduler outboxの永続配送を追加。
- 稼働中のキュー項目のlease更新と、scheduler instance単位でのイベント紐付けに対応。
- schedulerのクラッシュ復旧とdequeue ACK動作の回帰テストを追加。

### 変更

- scheduler serviceおよびstorage moduleにBlack formatterを適用。
- runtime初期化と永続化された内部timer配送のドキュメントを明確化。

## [0.7.14] - 2026-09-24

### 追加

- schedulerのSQLite claim/lease基盤を追加し、期限切れleaseの回収とWAL modeに対応。
- 内部timerをscheduler instanceごとに分離。

### 変更

- `llmcapa` capabilityに基づきnative tool searchとtoken parameterの利用を制御。
- LLMの既定round上限を128に変更。
- 明示選択されたskillを優先するよう変更。
- 対象source module/testにBlack formatterを適用。

### 修正

- messageの挿入/置換でcached prefixが崩れた場合にtoken数を再計算。
- OS schedulerへのpayload渡しを安全化。
- docs-only時のCI checksを省略し、重複したpytest実行を削除。

## [0.7.13] - 2026-09-23

### 追加

- browser binding transaction、Authorization Code + PKCE、ID token検証、server-side session、cookie経由のWebSocket identity、認証エンドポイントを含むOIDC Web認証を追加。
- OIDC sessionとturn-local identity resolutionの回帰テストを追加。

### 変更

- 連続するfresh tool callのループガード既定値を`8`から`50`へ変更。環境変数による上書きは維持。
- `llmcapa`の固定依存バージョンを`0.5.38`へ更新。

### ドキュメント

- 実装済みのOIDC Web session境界、cookie設定、残る永続化制約を文書化。

## [0.7.12] - 2026-09-21

### 追加

- stable ID、revision、SQLite/JSONL migration、scope metadata、forget propagation、
  durable history boundaryを含む長期Memoryのライフサイクル基盤を追加。
- frozen snapshot、contextual multilingual query、applicable guidance分離、
  決定論的なMemory評価ゲートを含むopt-in turn projectionを追加。
- Recall、scope隔離、重複・無関連候補除外、projection予算、snapshot再利用、
  history boundaryを検証する決定論的fixtureとcontract testを追加。

### 変更

- Memory projectionとstrict scopeは既定OFFのまま、展開手順と評価設定を文書化。
- 日本語・パス検索を改善し、偶然の英語n-gram一致による無関連候補を抑制。

### ドキュメント

- 現行実装とopt-in動作に合わせて、Memory architecture、環境設定、利用方法、
  rollout guidanceを更新。

## [0.7.11] - 2026-09-20

### 追加

- 安全な legacy round outcome summary と互換境界を追加。
- キャンセル後の MCP session 復旧に対応。

### 変更

- refactor モジュールへ Black のフォーマットを適用。

### 修正

- キャンセル後の MCP session を安全に復旧。

## [0.7.10] - 2026-09-20

### 追加

- MCP Streamable HTTP の discovery、tool call、session pool 再利用を実ネットワークで検証する統合テストを追加。
- 公開 round outcome の共通投影ヘルパーと回帰テストを追加。
- raw result を含めず、bounded な tool result summary を GUI/Web host UI へ投影。
- GUI/Web UI では raw な `[TOOL]` 呼び出しトレースと raw tool message を抑制。
- 全ホストでboundedなtool result表示に`UAGENT_SHOW_TOOL_RESULTS=1`を必須化。

### 変更

- CLI の終了コード判定と GUI/Web の host 更新で、同じ detached round outcome schema を使用。

## [0.7.9] - 2026-09-20

### 追加

- MCP request generation を永続化し、provider 変更時に無効化する処理を追加。
- CLI の tool result 表示を境界付きにし、プロセス境界をまたぐ MCP session state の復元に対応。

### 変更

- `llmcapa` の固定バージョンをインストール済みリリースに合わせて更新。
- stdin startup report の対象を response document に限定し、残る起動遅延の挙動を記録。

### 修正

- キャンセル後の古い MCP response を拒否し、session load 時の MCP state 復元を安全化。
- DeepSeek、MiMo、Z.AI、Novita、Vercel、Together の legacy round で、収集した
  tool call を tool loop の継続前に1回だけ実行するよう修正。

### ドキュメント

- TypeSafe judgment backend 採用提案を記録し、CLI tool result 表示の挙動を英語・日本語で文書化。

## [0.7.8] - 2026-09-18

### 追加

- 段階的なオーケストレーション移行のため、provider runtime registry と正規化 round 契約を追加。
- ContextPlan、ResponsesRuntime、StreamEvent renderer、復旧計画、session command service を追加。

### 変更

- capability 解決、message transform、retry coordination、round telemetry を集約。
- LM Studio の API キーを任意とし、未設定の任意環境変数はローカル既定値へフォールバック。
- `llmcapa` の依存バージョンを `0.5.35` に更新。

### 修正

- Claude legacy round で次の round へ進む前に tool call を実行。
- registry/legacy 互換処理と Responses 継続処理を改善。

## [0.7.7] - 2026-09-11

### 追加

- 暗号化された`.env.sec`から環境変数を削除する`uag_envsec delete`を追加。

### 変更

- 暗号化環境変数の管理方法を英語・日本語のガイドに追記。

## [0.7.6] - 2026-09-10

### 追加

- Inception Mercuryプロバイダーを追加。
- code-map分析でVisual Studio C++プロジェクトに対応。

### 変更

- Responsesの継続処理と再試行動作を改善し、previous responseの状態ドキュメントを追加。
- 対応する`llmcapa`の最低バージョンを`>=0.5.30`に更新。
- GUIおよびWebモードでCLIステータス表示を抑制。

### 修正

- スクリーンショット後のResponsesツール継続処理を維持。
- status実装をBlackで整形。

## [0.7.5] - 2026-09-09

### 追加

- `llmcapa`によるMeta Responsesのケイパビリティ対応を追加。
- 画像生成および画像間変換ルートで選択されたAPIモードを報告。

### 変更

- 画像ツール間で画像出力形式の処理を共通化。
- 対応する`llmcapa`の最低バージョンを`>=0.5.29`に更新。

### 修正

- Responses APIのケイパビリティに基づく画像ルートとメインラインモデルの選択を修正。
- Responses画像オプション、継続状態のリセット、結果形状の互換性を改善。
- プロンプト監視スレッドの終了競合による不要なトレースバックを抑制。

## [0.7.4] - 2026-09-08

### 修正

- ローカライズされた説明文の翻訳時にCLIコマンド構文を保持。
- 翻訳されたヒント内の `skills` コマンド構文を保持。

## [0.7.3] - 2026-09-07

### 変更

- `llmcapa`の最低バージョン要件を`>=0.5.26`に更新。
- Computer Use設計書と日本語開発者ガイドを現行実装に合わせて更新。
- プロジェクトのコードマップ（Ontology/Mermaid）を再生成。

## [0.7.2] - 2026-09-06

### 追加

- Tool Result Projection、Context Budget、Retrieval、Artifact保持、Agent State永続化を統合したContext管理を追加。
- Sub-AgentのProvider、Model、reasoningレベル指定を追加。
- CLI、GUI、Web、A2AからArtifact cleanupレポートとガード付き実行を利用可能に。
- ステータス色、Sub-Agent Tool trace、Provider Context Projectionを追加。

### 変更

- Session復旧、Tool Resultのランキング検索、Artifact Preview、Context再注入を改善。

### 修正

- GUI起動、Session／Task State分離、Sub-Agentパラメータのローカライズを修正。

## [0.7.1] - 2026-09-06

### 追加

- Meta Responsesの推論対応とResponses API処理の改善を追加。
- 管理ツールのロードループに対する保護を追加。
- 対話出力を改善するスピナー／ランタイム対応を追加。

### 変更

- セッション一覧・読み込み・検索ビューを統合し、新しいメッセージをローカライズ。
- Gemini/Vertexカタログ処理を拡張し、翻訳を更新。

### 修正

- レスポンス期限切れの互換性、セッション表示、および関連する整形を改善。

## [0.7.0] - 2026-09-04

### 追加

- セッション所有Artifactの保存、範囲指定読み取り、メタデータ確認、バイナリ安全なエクスポートを追加。
- コンテキスト境界のドキュメントを追加し、ツール結果の永続化とSQLiteセッション処理を強化。

### 変更

- 翻訳時もCLIコマンド構文を保持し、説明文だけを翻訳するよう変更。
- 管理ツール以外をデフォルトで遅延ロードし、初期ロード対象を `tool_catalog`、`tool_load`、`unload_tool` に限定。
- `llmcapa` の最低バージョン要件を `>=0.5.17` に更新。

### 修正

- 複数行エディタと `human_ask` フォールバックでCRLF/CR貼り付けを正規化。
- Ollamaの推論内容が二重表示される問題を修正。
- SQLiteセッションの時刻表示をローカルタイムゾーンに修正。

## [0.6.20] - 2026-09-03

### 追加

- Responses APIを利用したMeta画像ワークフローとUnicode安全な画像処理を追加。
- 関連するツール呼び出し間でペイロード以外の状態を共有するツールコンテキストストアを追加。

### 変更

- 実行時および開発用の依存関係を `pyproject.toml` のextrasに集約し、`requirements.txt` を簡素化。
- `llmcapa` の最低バージョン要件を `>=0.5.15` に更新。
- Linuxではファイルベースの秘密情報ストアと資格情報ストアをデフォルトで使用。
- CLIへの貼り付けテキストでCRLF/CR改行を正規化。

### 修正

- OS keyringとSecret Service呼び出しが起動を無期限にブロックしないよう修正。
- Responses APIの圧縮通知をストリーミングコンソール出力と同期。

## [0.6.18] - 2026-09-01

### 追加

- Brainメモリ設計ドキュメントを追加し、冗長なアイドル状態通知を抑制。
- ExcelからMarkdownへの変換とプロジェクトバッジを改善。
- PyPIトークンの取り扱いを文書化し、XLSMの国際化対応を改善。

### 修正

- `llmcapa` の依存要件を `>=0.5.13` に更新。

## [0.6.17] - 2026-08-31

### 追加

- ワークシート、数式、依存関係、VBAを解析するOffice／XLSM解析ツールを追加。

### 変更

- LM StudioのURL処理とコンテキスト上限処理を改善。
- プロバイダー認証ラベルとプロンプト状態表示を改善。
- Office解析ツールをBlackでフォーマット。
- `GITHUB_REPO`を廃止し、ローカルの`origin`リモートからGitHubリポジトリを取得。

### 修正

- APIキーなしでLM Studioを起動できるよう修正。
- XLSM VBA解析で`oletools`を自動インストールできるよう修正。

## [0.6.16] - 2026-08-30

### 追加

- ツールガードと永続タスク履歴に対応したスケジューラー直接実行機能を追加。
- DeepL翻訳プロバイダー対応と関連ドキュメント・テストを追加。

### 変更

- タイマーのスケジューリング、翻訳処理、対応ロケールのツールドキュメントを改善。

## [0.6.15] - 2026-08-30

### 追加

- Chat Completions、Responses、SDKトランスポートに対応するLM Studioプロバイダーを追加。
- LM Studio SDK経由のツール実行とストリーミングに対応。
- ツール名・引数を対象とするSQLiteセッション検索のテストを追加。

### 変更

- 読み取り専用ツールを含むツール名とマスク済み引数の表示を復旧。
- LM Studio SDKのツール呼び出し履歴を保持し、SDK結果から表示可能なテキストを抽出。
- セッション検索結果に日時、プロジェクト、エントリーポイントを表示。

### 修正

- セッション読み込み時に中断されたSQLiteツール呼び出し履歴を安全に復元。
- LM Studio SDKプロバイダー依存関係の自動インストールを有効化。

## [0.6.14] - 2026-08-28

### 追加

- SVGをPNG、JPEG、WebPへ変換する画像変換ツールを追加。
- Mermaid MarkdownをSVGへ変換するツールを追加。
- CairoSVGをtoolsオプション依存関係として追加。

### 変更

- 副作用を持つツールの引数表示を、確認・実行前の共通処理へ集約。
- ツールトレースと確認プロンプトで再帰的な秘密情報マスク処理を統一。
- 引用符付きの`passwd`フィールドと、引数内に埋め込まれた認証情報をマスク。

## [0.6.13] - 2026-08-28

### 追加

- 再開可能なタスク情報とイベント履歴に対応するSQLiteベースのバッチタスク履歴を追加。
- コードマップのオントロジー出力に、意味的な呼び出し・継承関係、語彙宣言、安定した識別子を追加。
- R、Objective-C、COBOL向けのTree-sitterシンボル抽出を追加。

### 変更

- 外部ファイル対応とimport関係の識別子安定化を含め、コードマップのパス処理を改善。
- SQLiteタスク履歴ワークフロー向けに、バッチ状態のローカライズと開発者ドキュメントを拡充。
- 履歴圧縮で使用するメッセージの生成ロケール対応を改善。

### 修正

- オントロジー出力で同名シンボルを区別し、関係識別子の衝突を回避。

## [0.6.12] - 2026-08-27

### 追加

- envsecマスターキーのOSキーリング移行と、ツール単位のコンテキスト保存仕様を追加。

### 変更

- envsecキーリングを優先し、移行成功後に旧キー ファイルを削除。キーが異なる場合も有効なファイルキーをキーリングへ保存して移行。
- 従来のツール先読み動作を維持し、`UAGENT_TOOLS_WARMUP=0` でオプトアウト可能に変更。
- ツール実行後のGCをオプトイン化し、`UAGENT_GC_AFTER_TOOL=1` で有効化。
- 中央管理されたツール実行中は、ツール内部による一時的なIDLE通知を抑制。
- `llmcapa>=0.5.12` を要求。

### 修正

- ツール実行後、LLM応答中に入力プロンプトが一時的に入力を受け付ける問題を修正。

## [0.6.11] - 2026-08-26

### 追加

- Auto-Pilotおよび注入モードで、ツール単位・MCP機能単位の `absconfirm` 承認ゲートを追加。
- 自律的な実機操作における安全な確認パターンを文書化。

### 変更

- セッション要約を先頭10件に制限し、終了時要約をオプトイン化。
- コマンド・テスト実行のタイムアウト、Windowsプロセス分離、非対話テスト実行時の安全策を追加。
- Auto-Pilotのループ検出、注入モード通知、ローカライズメッセージ、生成済みロケールカタログを改善。

### 修正

- MCPのHTTP 406プローブエラーを、誤ったレガシー初期化フォールバックなしで明示的に通知。

## [0.6.10] - 2026-08-25

### 追加

- Markdownの見出しを参照アウトラインに合わせて並べ替える `mdreorder_tool` を追加。

### 変更

- 読み込み直したセッションを「最近使用したセッション」として更新し、以降のメッセージやツール結果がそのセッションに紐づくように変更。

### 修正

- `:exit` / `:sessions summarize` 時に、前回の要約後に会話が続いたセッションを再要約するよう修正。最新の要約のみスキップ対象となる(従来は要約が存在すれば常にスキップされ、古い要約が残っていた)。
- 終了時の `:sessions summarize` のLLM呼び出し中にCtrl+Cを押すと、残りのセッションの要約を中止して正常終了するよう修正。従来は `KeyboardInterrupt` が `except Exception` で捕捉されず、生のトレースバックが表示されていた。

## [0.6.9] - 2026-08-25

### 追加

- SQLiteへセッション要約を永続保存する機能と `:sessions summarize` を追加。
- `:sessions prune --keep` による安全なセッション保持・削除機能とドライランモードを追加。
- F12キーで現在のLLMラウンドとAuto-Pilotを同時にキャンセルできるよう変更。

### 変更

- SQLiteのセッションストアとメモリストアを既定で有効化。
- セッションやキャッシュの既定保存先を作業ディレクトリからユーザー状態ディレクトリへ変更。
- セッションおよびプラグイン管理の新規メッセージを全ロケールへ追加。
- セッションストアをワーカースレッドで安全に使用できるよう変更。

### 修正

- LLMによる履歴圧縮に失敗した場合、または最小チャンクサイズまで縮小できない場合に、会話履歴を変更せず保持。
- 履歴圧縮中に発生するOpenAIモジュールのデッドロックを再試行。
- Responses APIへの入力から `reasoning_content` を除外しつつ、ローカル履歴には保持。

## [0.6.7] - 2026-08-23

### 追加

- feat: 構造化履歴、検索、ツール監査、要約、確認済みメモ候補に対応するオプトインSQLite Session Storeを追加
- feat: 実行権限レベルと企業YAMLルールを統合するUnifiedPolicyを追加
- feat: CLI、GUI、Web、A2Aの各エントリーポイントへSession Storeを統合
- docs: Session Store、統合Policy、多言語READMEの利用方法を文書化

### 変更

- refactor: エントリーポイント間のSession Store接続・クリーンアップを共通化

## [0.6.6] - 2026-08-22

### 追加

- feat: 予測にローリング起点検証、ドリフト診断、コンフォーマル予測区間を追加
- feat: OpenAI/AzureのサブエージェントにResponses APIネイティブツール実行を追加
- feat: 副作用のあるツールにセッション単位の「all」許可を追加
- feat: Rustツールカタログをツール国際化バッチの対象に追加

### 変更

- fix: GPT-5およびoシリーズのチャット完了系でトークンパラメータを適切に選択
- fix: CLIの補完メニュー操作とAuto-Pilotの中断処理を改善
- fix: ロケール対応インターフェースでサブエージェントの確認元を保持
- docs: READMEにアーキテクチャ、プラグイン、マーケットプレイス、IoTの説明を追加し、翻訳を更新

### テスト

- test: 補完メニューの矢印キー操作とdelete_fileの確認動作を追加検証

## [0.6.5] - 2026-08-21

### 追加

- feat: プロバイダーとモデルの能力に基づくネイティブStructured Output判定を追加
- feat: Structured Outputの出典メタデータ取得APIを追加
- test: Structured Outputのフォールバック、Azureスコープ、OpenRouter分離のテストを追加

### 変更

- fix: Gemini、Claude、Grok、Ollama、llama.cppにモデル単位のStructured Output判定を適用
- fix: AzureとOpenRouterの能力検索をプロバイダー単位に限定
- fix: CLIで複数行履歴を呼び出した際、カーソルを先頭行の先頭へ移動
- chore: `llmcapa>=0.5.10` を要求
- docs: Structured Outputの実装状況を記録し、Bedrock Converse API対応を保留

## [0.6.4] - 2026-08-20

### 追加

- feat: 対応プロバイダー全体で統一構造化出力をサポート
- docs: エンタープライズポリシー編集ガイドを追加

### 変更

- fix: Geminiの関数応答を対応する`user`コンテンツロールへ変換
- fix: 数字のみの`.org`バックアップ削除で追加確認を省略
- fix: MCPツール結果をJSONとして正規化
- style: プロジェクト全体にRuffとBlackの整形を適用
- test: Ollamaリクエスト互換性のテストを追加

## [0.6.3] - 2026-08-19

### 追加

- feat: 構造化された可観測性イベントエンベロープを追加し、イベント固有ペイロードを標準化
- feat: Mermaidから編集可能なExcelフローチャートへ変換するツールを追加

### 変更

- fix: エンタープライズのエンドポイント許可リストを厳格化
- docs: TaskStoreの対象範囲、生成コードマップ概要、プロバイダー設定案内を更新
- test: Computer Useエラーをロケール非依存化
- refactor: OpenAIのfast modeをセットアップウィザードの対象外に整理

### 削除

- obsoleteなMermaid Excelコンバーターパッケージのソースとテストを削除

## [0.6.2] - 2026-08-18

### 追加

- feat(i18n): 対応ロケール全体で Computer Use メッセージとツールカタログの翻訳を完備
- feat(i18n): 共有ポリシー確認を含むホストおよび Computer Use の国際化連携を追加
- feat(cli): logs、Auto-Pilot、プラグイン、メモリ、プロファイルの `:` コマンドと引数のタブ補完を拡張

### 変更

- docs: Computer Use の国際化実装ガイドを更新
- docs: Auto-Pilotの終了条件を文書化し、ツールフロー文書を英語化
- docs: 各言語READMEのAuto-Pilotキー表記を修正し、翻訳リンクを統一
- docs: リポジトリ内ドキュメントへのリンクをGitHub絶対URL化（PyPIリンクは維持）

## [0.6.0] - 2026-08-15

### 追加

- feat: 分散リーダーリース調整と永続タスクチェックポイントを追加
- feat: リモートエージェントタスク制御、チェックポイント復旧、A2Aタスクイベントのストリーミングを追加
- feat: 依存関係対応DAGスケジューラーと永続タスクストアを追加
- feat: 認証情報、MCP、スキル、プラグイン全体にエンタープライズポリシー適用を追加
- feat: 共有認証情報ストレージとランタイム間のライフサイクル/可観測性連携を追加

### 変更

- fix(deps): インストール済みの0.5.4リリースに合わせて `llmcapa` の固定バージョンを更新
- ci: 対応プラットフォームのテスト依存関係を分離・整備
- docs: 改善ロードマップ、ローカルCIチェック、アーキテクチャ、ポリシー案内を更新

## [0.5.72] - 2026-08-13

### 変更

- fix(openrouter): 公式OpenRouter SDKのレスポンス（`reasoning` フィールド、`reasoning_content` ではない）から推論を抽出
- fix(bitchat): 全ロケールで `nostr` ステータスの誤訳を修正
- feat(bitchat): BLE受信・接続のデバッグログを追加（`UAGENT_BITCHAT_DEBUG=1` で有効）

## [0.5.71] - 2026-08-11

### 追加

- feat(packaging): 関連ツールの使用時だけ、言語トークナイザーのオプション依存関係を遅延インストール
- feat(packaging): BLE依存関係を遅延インストールし、オプションツールのimportを遅延

### 変更

- fix(packaging): 文書、表計算、PDF、プレゼンテーション、スクリーンショット、セマンティック検索、暗号ツールの遅延オプション依存関係読み込みを完了
- fix(packaging): `pythainlp` のキャッシュ初期化を安全化
- fix(mcp): MCPクライアントのimport処理を修正
- fix(cli): i18nコマンドとオプション構文を修正
- fix(status): Python IDLEシェルのステータス出力からANSIカラー制御文字を除去
- docs: ローカライズ済みツール見出し、説明、READMEのツール一覧を更新
- docs: リポジトリ解析とカバレッジツールを文書化

## [0.5.70] - 2026-08-11

### 変更

- fix(deps): 検証済みの `llmcapa` 0.5.1 リリースに固定

## [0.5.69] - 2026-08-11

### 追加

- feat(tools): Pintによる単位変換・物理量計算ツール `quantities` を追加
- feat(tools): 候補経路、運賃内訳、検索クエリ付き出典リンクに対応したYahoo!路線情報ツールを追加
- feat(tools): Haversine法による直線距離と任意の逆ジオコーディングに対応した `geodesic_distance` を追加
- feat(transit): 到着地との近さで同名駅を解決するMLIT N02駅マスターを追加

### 変更

- feat(i18n): 新しいツールの多言語カタログを追加
- docs: ツール数、並列実行対応数、経路探索、数量計算、直線距離のドキュメントを更新
- fix(packaging): ツール用データリソースをsdistとwheelに収録
- fix(status): 推論状態を維持しながら一般的なLLM状態ラベルを正規化
- fix(types): token、Cloud API、pybitchatヘルパーのmypy問題を修正

## [0.5.68] - 2026-08-07

### 追加

- feat(code_map): シンボル、関係、manifest、lockfile、キャッシュ、CMake、rendererを備えたモジュール型プロジェクト解析を追加
- feat(code_map): COBOL COPY/CALLおよびObjective-C/Objective-C++のinclude解析を追加
- feat(http): 汎用HTTPリクエストツールを追加
- feat(forecast): 回帰予測モデルとローカライズ済みオプションを追加

### 変更

- feat(code_map): dependency_edges、推移依存メタデータ、ローカルclasspath候補、TFM情報、決定的なバージョン競合報告を公開
- refactor(tools): 分割した内部実装に対する安定したFacadeとして`code_map_tool.py`を維持
- fix(i18n): 公開Facade側の`code_map_tool.json`に完全なカタログを集約
- fix(screenshot): 画像を生成しないモックキャプチャバックエンドに対応
- docs: 多言語ドキュメントとツールカタログを更新

## [0.5.67] - 2026-08-06

### 追加

- feat(tools): ローカライズ対応のCMakeプロジェクトインデクサーとテストを追加
- feat(tools): Visual StudioソリューションおよびMSBuildインデクサーとローカライズを追加

### 変更

- docs: 多言語MCPガイドのリンク表記を標準化
- i18n: ローカライズ検索語の補完とVisual Studioカタログの対応範囲を改善

## [0.5.66] - 2026-08-05

### 追加

- feat(tools): AWS、Azure、GCP、VBA、LotusScript、Makefile向けのツールを追加
- feat(i18n): 実行時ローカライズカタログと翻訳保守スクリプトを追加
- feat(tools): forecastおよびpybitchatのツール仕様を追加

### 変更

- docs: ツール数、クラウドAPI説明、各言語READMEを更新
- fix(config): GUIエントリーポイントを`project.gui-scripts`で公開
- fix(search): 使用中のトークナイザー出力に合わせてJanomeの品詞処理を修正

## [0.5.65] - 2026-08-04

### 追加

- feat(network): pcap解析とローカルプロセス相関を一括実行するoffline `capture_analyze`を追加
- feat(network): 通信を`normal` / `review` / `suspicious` / `unknown`に保守的に分類
- feat(network): 期間・パケット数を制限したloopback限定のexperimental live captureを追加
- feat(network): TCP再送候補を`confirmed`、`possible`、`capture_duplicate`に分類
- test(network): loopbackキャプチャ統合テストとTCP再送分類テストを追加

### ドキュメント

- docs(network): ネットワークツールキットのロードマップ、安全方針、リリース状態、experimental live captureの範囲を文書化

### 国際化

- i18n: Responses APIライフサイクルメッセージとcapture-analysisツールメタデータを対応ロケールへ翻訳

## [0.5.64] - 2026-08-03

### 変更

- ツール結果キャッシュと不要になったキャッシュ再利用テストを削除
- PFNプロバイダーアダプターとテストを追加
- 各言語READMEのドキュメントブロックを翻訳

## [0.5.63] - 2026-08-02

### 修正

- fix(stream): reasoning出力が改行で終わる場合に余分な空行を出力しないよう修正
- fix(bitchat): Android Noise XX相互運用、BLEパディング、ハンドシェイク復旧、フラグメント間隔、重複メッセージ抑止を改善
- fix(skills): 構造化ツール応答に対応し、skill適用時にResponses API/プロバイダーキャッシュを無効化

### ドキュメント

- docs: Android/Python bitchat Noise相互運用の調査結果と残る実行時確認事項を文書化

## [0.5.62] - 2026-07-31

### 追加

- feat(bitchat): BLEメッシュノードの開始・停止コマンド `:bitchat start` / `:bitchat stop` を追加
- feat(bitchat): 実装済みだった `:bitchat peers` コマンドをCMD_SPECSに登録（未登録のバグを修正）
- test: `:bitchat start` / `:bitchat stop` ハンドラとCMD_SPECS登録のTDDテストを追加
- i18n: ノード開始・停止コマンドのen/jaメッセージを追加

### 修正

- fix(cli): CLI で連続する素早い human_ask 返信を保持 — 直前の human_ask 返信直後の stdin typeahead flush をスキップ（例: :skills の番号選択後の y 確認）し、素早い返信が破棄されないように修正。パスワードは常に flush
- fix(bitchat): Phase 2-6 の pybitchat コンポーネントを実装 — `NoiseXXStateMachine` / `TransportCipher`（Noise XXハンドシェイク）、`sign_announce` / `verify_announce` / `PeerRegistry`、`MessageDeduplicator` / `RelayController`、`CourierEnvelope` / `CourierStore`（既存のFragment実装は維持）
- fix(bitchat): `CourierStore.store()` がリロード前の `CourierEnvelope` インスタンスを受け付け（`tools.reload_plugins()` による再importに耐性）
- fix(bitchat): ツールリロード後も `pybitchat_shared` のランタイム状態を保持 — `_load_plugins()` が既にimport済みのヘルパーモジュール（`TOOL_SPEC`/`run_tool` なし）を `importlib.reload()` しないよう変更。`_LLM_EVENT_QUEUE` / `_CHAT_MODE` / `_RUNNING` が `start_tools_warmup()` と `reload_plugins()` を跨いで生存する。chat_mode="llm" で受信メッセージが表示されるだけで LLM に注入されない不具合を修正
- test: `tests/test_pybitchat_llm_inject_reload.py` を追加（`reload_plugins()` 後も LLM イベントキューと chat mode が保持され、注入がキューに到達する）
- fix(gpt54): `uagent_llm` から `_select_tool_specs_for_gpt54` を再エクスポート（`llm_tool_narrowing._select_tool_specs_legacy` のエイリアス）
- fix(gpt54): legacy モードのツール絞り込みを「ヘルパー + カタログヒット + 動的ロード済みツール」に変更（全ロード済みツール送信をやめ、TOOL_FLOW.md に一致）
- fix(gpt54): `test_gpt54_tool_search.py` を現行設計（`UAGENT_GPT54_TOOL_SEARCH=native/legacy/off`、デフォルトnative、openai/azureのみ）に更新
- fix(i18n): pybitchat の nostr/on/via パラメータの en/ja キー欠落を追加。`err.payload_required` の日本語訳を修正
- fix(i18n): pybitchat_shared.py のコメント・メッセージ内の非ASCII矢印/ダッシュを ASCII に置換（utilities i18n チェック対応）
- fix(i18n): 18ツールの JSON の same-as-en キー欠落を `translate_text` エンジンで補充（bacnet/modbus/opcua/browser_playwright/csv2idx/echonet/json2idx/lint_format/log2idx/tools_control など）。browser_playwright_tool/tools_control_tool のリテラル description を `_()` 化。sub_agent_tool のステータス返値を i18n 化。\_matter_common/index_tool_helpers/nostr_transport の非ASCIIを置換
- fix(i18n): ユーティリティ21モジュールのユーザー向け文字列リテラルを `_()` 化（\_tool_load_util/\_matter_log/_secp256k1/bacnet_shared/bitchat_geo/dali_shared/email_utils/generate_grok/generate_zai/modbus_shared/mqtt_shared/nostr_transport/opcua_shared/os_scheduler_helper/rust_helper/ucp_shared/vision_\*）。`make_tool_translator` を追加 — `test_tools_utilities_no_user_facing_string_literals` が通過
- fix(i18n): pybitchat の表示/注入メッセージ（ハンドシェイク・ピア・ファイル・スキャン・サービス・Nostr通知、「sending as plain text (unencrypted)」等）を `_()` + %(name)s プレースホルダで i18n 化。`pybitchat_shared.json`（en/ja 翻訳）を追加
- fix(logs): `:logs` のメッセージ件数を `:load` の報告（「会話メッセージ数」）と一致させた — 再挿入されるシステムプロンプト、保持される `[SKILL]`/`[HOOK]` システムメッセージ、user/assistant/tool メッセージ、およびディレクトリが存在する場合の自動復元 `[CWD]` マーカーを含めてカウント（従来は user+assistant のみで、ツールメッセージ+1件ぶん異なっていた）
- fix(load): `:load` の workdir 自動復元を実際に機能させた — `[CWD]` を正規化後メッセージではなくログの生行から抽出（正規化では `[SKILL]`/`[HOOK]` 以外のシステムメッセージが除去されるため）。復元された `[CWD]` マーカーは報告件数に含まれる
- feat(web): `/api/logs/{index}/preview` の total_messages を CLI `:logs`/`:load` と同じ意味に統一し、`total_tool` / `preserved_system` フィールドを追加
- test: `tests/test_logs_load_count_consistency.py` を追加（CLI `:logs` 件数 == `:load` 件数、`[CWD]` ボーナス、生行からの cwd 抽出を検証）
- fix(i18n): ツールJSONの欠落キー727件を32言語に補充（ユニーク文字列の重複排除 + translate_text。bacnet/modbus/opcua の timeout 説明、browser_playwright の新パラメータ、csv2idx/echonet_scan/json2idx/lint_format/log2idx/tools_control のキー）。cl2idx/dds2idx/excel2idx/ppt2idx/rpg2idx の fa `msg.index_output` に `{total}` プレースホルダを復元。en から削除済みの孤児 extra キー1183件を削除（bluesky/switchbot_batch/upnp_igd_control/usb_camera/vision_deepseek/vision_ollama/echonet_cache/forecast）— `scripts/i18n_tools_check.py` がエラー0で通過

### パフォーマンス

- perf(cli): dynamic_commandのタブ補完を高速化 — 補完リクエストごとにコマンドマップを1回だけ取得し、初回プラグインimportでブロックしない（バックグラウンドwarmupが継続し、部分結果で補完）
- perf(tools): `get_dynamic_commands_map()` の結果をキャッシュ（register/unregister時に無効化）。`get_dynamic_subcommands()` と非ブロック `block=False` モードを追加（マップ参照が約80倍高速化）

## [0.5.61] - 2026-07-30

### 追加

- feat: Azure OpenAI GPT Realtime対応（GAおよびプレビューのエンドポイント形式）
- feat: Amazon Bedrock Nova Sonic双方向Realtime音声アダプター
- feat: Bedrock選択時のRealtime SDK自動インストール
- feat: Azure、Bedrock、その他Realtimeプロバイダーのsetup wizard設定
- docs: Realtimeプロバイダー対応をREADMEおよび各国語READMEへ反映

### 修正

- fix: Geminiおよびその他プロバイダーでcキー中断処理を統一

## [0.5.60] - 2026-07-29

### 追加

- feat(realtime): Gemini realtime APIプロトコルおよびデフォルトモデル(gemini-3.1-flash-live-preview)の更新
- docs: DEVELOP.mdおよび多言語READMEの\*2idxツール数の最新化 (26)

### 削除

- chore: benchmarkディレクトリおよび不要な開発レビュー用ドキュメントの削除

## [0.5.59] - 2026-07-28

### 追加

- feat: pywebrtc-audio WebRTC AEC3による全二重Realtime音声
- feat: 読み取り専用のget_current_timeに対応したOpenAI Realtime Function Calling
- docs: 全言語版READMEにRealtime/AEC3とFunction Callingの説明を追加

### 変更

- chore: 全コードをBlackで整形し、Ruffの指摘を解消

### 修正

- fix: AEC3のfar参照を実際のスピーカー再生と同期
- fix: Realtime音声診断ログを追加、READMEの重複セクションを削除

## [0.5.58] - 2026-07-27

### 追加

- feat: pybitchat BLE Mesh ツールと chat mode 自動転送
- feat: Nostr トランスポート、Noise XX ハンドシェイク、geo チャネル、bitchat 用 secp256k1 ヘルパー
- feat: get_current_time 出力に OS レベル NTP 同期情報を追加
- docs: docs/BITCHAT.md 追加、COMMUNICATION ドキュメント拡充

### 変更

- chore: src 全体の ruff/black クリーンアップ（未使用 import、E731 lambda→def、フォーマット）

### 修正

- fix: human_ask 応答後の古い [REPLY] プロンプト競合を回避
- fix: instruction files プロンプト前の余分な空行を削除
- fix(pybitchat): geo join の TypeError — is_running はメソッドではなく property
- fix: PacketFlag.HAS_RECIPIENT 未定義、CommandResult の TYPE_CHECKING import

## [0.5.57] - 2026-07-26

### 追加

- feat: :skills list KEYWORD / :skills find KEYWORD — スキルを名前/説明でフィルタリング
- feat: Together AI / Vercel AI Gateway プロバイダ追加、llm_novita reasoning_effort 対応

### 変更

- docs: 全34言語 README 更新 — ツール数 170→183、Forecast カテゴリ追加
- docs: docs/README.ja.md と DEVELOP.md のプロバイダ一覧更新、ファイル数更新
- i18n: Together AI / Vercel AI Gateway を 32 翻訳ファイルのプロバイダ一覧に追加
- chore: test/ ディレクトリ（test_apply_patch.py）削除

### 修正

- fix: 29言語 README 内 Forecast カテゴリ重複行を削除

## [0.5.56] - 2026-07-26

### 追加

- Forecast ツール: LLM ベース時系列予測。依存関係自動インストール、i18n、CI 統合、プロット表示、TDD テスト完備。モデル: StatsForecast, AutoARIMA, AutoETS, Theta, MSTL, Prophet, LightGBM, CatBoost, TimesFM, Chronos。
- `:skills list KEYWORD` / `:skills find KEYWORD`: インストール済みスキルを名前または説明でフィルタリング。

### 変更

- README および33言語翻訳: ツール数を 170→183 に更新、Forecast カテゴリを追加。
- i18n: forecast_tool.json を全34言語に翻訳（tool_json_i18n_batch 使用）。
- test/ ディレクトリ（test_apply_patch.py）を削除 — 未使用テストファイルの整理。

### 修正

- Prophet ラッパー: `predict(int)` が forecast horizon のみ返すよう修正、`predict(DataFrame)` のカラム名リネーム修正、yearly_seasonality を無効化（四半期データへの適合改善）。
- LightGBM/CatBoost: 訓練時と予測時の特徴数不一致を修正、Prophet predict バグ修正、forecast_modules 優先順位リストに基づく auto-select 階層を再構成。
- StatsForecast v2.x API 互換性（forecast に df 引数必須）対応、TimesFM を TimesFM_2p5_200M_torch に更新、LightGBM/CatBoost last_feats バグ修正。全9モデルの End-to-End 検証済み。
- 29言語 README 内の Forecast カテゴリ重複行を削除。

## [0.5.55] - 2026-07-24

### 修正

- WEB 起動リンク i18n: msgid "Starting server on" の he/hu/el/ro/bn/ko msgstr を修正し、localhost URL が自然に読めるようにした。対応 .mo を再生成（CRLF 維持）。
- welcome: 非英語の GitHub README URL を `docs/README.{lang}.md` に修正（英語はルート `README.md` のまま）。

## [0.5.54] - 2026-07-24

### 追加

- IBM i ソース索引ツール（genre=`index`、mode=`index`|`section`）:
  - `cl2idx` — CL/CLP/CLLE（`.cl`/`.clp`/`.clle`）: 継続行結合、複数行コメント、SEU 連番除去、IF/DO/SELECT↔END スタックの `end_line`、DCL ラベル、主要コマンド（RTVJOBA/CHKOBJ/SNDRCVF 等）。
  - `dds2idx` — DDS PF/LF/DSPF/PRTF（`.pf`/`.lf`/`.dspf`/`.prtf`/`.dds`）: 固定桁 SEU 複数レイアウト採点、DSPF const/SFLCTL/INDARA、TEXT/COLHDG フィールドラベル、ファイル種別スコア、**REF/REFFLD の workdir 内簡易追従**（`R` フィールドへ型注釈）、**DSPF インジケータ/表示属性デコード**（条件インジケータ、DSPATR/COLOR/CF 引数、packed 定数行）。
  - `rpg2idx` — RPG/RPGLE/SQLRPGLE（`.rpg`/`.rpgle`/`.sqlrpgle`）: フリーフォーム（`**free`/`**end-free`、ctl-opt、dcl-\*、begsr/endsr、/copy|/include、`...` 継続）と固定フォーム F/D/P/C/H/I/O 仕様（BEGSR 大文字小文字保持、SEU 除去）。
- 回帰テスト: `tests/test_cl2idx_tool.py`、`tests/test_dds2idx_tool.py`、`tests/test_rpg2idx_tool.py`。
- レビュー計画ギャップ向け回帰テスト: `go2idx`、`kt2idx`、`cs2idx`、`swift2idx`、`jv2idx`。
- レビュー計画向け回帰テスト: `md2idx`、`dart2idx`、`php2idx`、`rs2idx`、`ts2idx`。
- 回帰テスト: `tests/test_py2idx_tool.py`、`tests/test_cpp2idx_tool.py`（\*2idx 全 16 ツール揃い）。

### 変更

- `dds2idx`: workdir 内の REF/REFFLD 簡易追従 — `REF(file)`/`REF(lib/file)` を解決し、`R`/`REFFLD` フィールドに参照元の型を注釈（例: `CUSTID R 10A <= CUSTPF.CUSTID`）。未解決は明示。
- `go2idx`: メソッド receiver ラベル、generic func/type、struct|interface ラベル、型エイリアス。
- `kt2idx`: extension fun、data/sealed ラベル、companion 名、複数行 preprocess。
- `cs2idx`: file-scoped namespace、brace スタックの member 付与 / pop 順修正。
- `swift2idx`: actor/protocol/extension ラベル、async/throws 修飾子。
- `jv2idx`: annotation/record ラベル、複数行 text block 状態。
- `ts2idx`: class_stack/brace pop 順（cs パターン）、未使用 `matched` 削除（F841）。
- `dart2idx`: `extension Name on Type` のパターン順。
- `php2idx`: `_parse` が `_preprocess()` を使用（属性 + 複数行結合）。
- `cpp2idx`: brace スタックを `cs2idx` に合わせて修正（同レベル完了スコープを push 前に pop、`inside_function` でネスト誤検出を抑制）。同一行の `struct`/`class` が後続の自由関数をメンバーとして飲み込まないようにした。
- ツール JSON i18n: `cl2idx`/`dds2idx`/`rpg2idx` の非 en 全ロケール（33 言語。`x_search_terms_en` は英語のまま）。

### 修正

- `dds2idx`: DSPF インジケータ/表示属性デコード — 条件インジケータ、フィールド付帯の `DSPATR`/`COLOR`/`CFnn` 引数、packed 定数行（`5  2'Name'` → layout。form-type `A` の誤 field 化を修正）。
- `*2idx` の `mode=section` オフバイワン: 1-based の `entry["line"]` を 0-based スライス開始に使っていたため、単一行定義が空文字になっていた。dart/rs/ts/cpp/cs/jv/go/kt/swift の `_source_lines` / `get_section` を修正（他は既に変換済みまたは正しい）。
- Responses API の `previous_response_id` / OpenRouter: OpenRouter では `previous_response_id` を送らない（compat 除去 + プロバイダゲート、Grok と同様）。stale/invalid rid や `invalid_prompt` / `APIResponseValidationError`（文字列 `error.code`）時は rid をクリアし `_stale_rid_occurred` を立て、ローカル全履歴で 1 回リトライ。テスト: `test_previous_response_id_compat.py`、`test_openrouter_round_helpers.py`。

### メモ

- IBM i \*2idx（`cl2idx` / `dds2idx` / `rpg2idx`）の実装トラックは完了。実装オープン作業なし。
- 残件は **スコープ外** として `SPEC_CL2IDX_DDS2IDX.md` §5.9/§10 および DEVELOP に固定: EBCDIC; `ibmi2idx` ディスパッチャ（作らない）; `dds2idx` のマルチ lib/完全オブジェクト解決・DSPATR 全ビット意味論・PRTF 描画・ICF/binary; `rpg2idx` の全固定桁方言・埋め込み SQL 詳細意味・`/IF` 式評価。
- `rpg2idx`: 埋め込み SQL、`/IF` 条件コンパイル、主要固定桁パスは実装済み（SQL//IF は索引レベル）。
- `dds2idx`: REF/REFFLD 追従（同一 workdir・深さ 1）および DSPF インジケータ/表示属性/const デコードは実装済み。

## [0.5.53] - 2026-07-20

### 追加

- `echonet_scan` のネットワーク `scope` フィルタ（`all`/`local`/`external`/`self`/`local_other`）。ノードごとの scope 情報と summary 件数。キャッシュキーに scope を含む。
- 依存: Grok/xAI gRPC 用に `xai-sdk>=1.17.0`。

### 変更

- BACnet ツール（`bacnet_scan`/`read`/`write`）が `bacnet_shared` の共有イベントループ経由で BAC0 2025+ の async who_is/read/write/disconnect に対応。refcount と COV 用 keep-alive。

### 修正

- 単体ツール有効化時に対象ツールモジュール（および存在する `*_shared`）を reload し、プロセス再起動なしでソース変更を反映。

## [0.5.52] - 2026-07-19

### 追加

- プラグイン `commands/*` を名前空間付き `:` コマンドとして登録（`:plugin` / `:plugin sub` / `:plugin:sub`）。コア予約名は拒否。activate/deactivate ライフサイクル対応。
- プラグイン enable/起動時に MCP・agents・hooks を有効化。bare の `:plugin install <name>` は登録 marketplace から解決（Claude Code 相当）。
- hooks: SessionStart/Setup/UserPromptSubmit の stdout を `[HOOK]` system コンテキストへ注入。UserPromptSubmit の block を CLI/GUI/Web で処理。`${CLAUDE_PLUGIN_ROOT}` / `${UAGENT_PLUGIN_ROOT}` 展開。
- i18n: `:model` / capa UI の gettext、残存 UI 文字列、`po_i18n_batch`、`:model` の Grok 音声モデル表示、pot/po/mo 更新。
- ランタイム終了方針: ヘルパーは裸の `sys.exit` ではなく例外。ツールホストはツールの `SystemExit`/`Exception` を封じ込め（DEVELOP.md §6.1）。
- mypy: `typings/numpy` スタブ影 + numpy `follow_imports = skip`（3.11 基準）。

### 変更

- プラグイン `remove`: コンポーネント deactivate → `enabledPlugins` キーと `pluginConfigs` 削除 → rmtree（enabled=true の残留なし）。
- auto-unload 表示: 「生産ラウンド」→「LLMラウンド」（全ロケール）。

### 修正

- 空 assistant / no-tool の Grok 向け recovery 強化（履歴/UI-only WARN、次ターン recovery）。
- exec: 子プロセス stdin を隔離し、EOF で CLI が終了しないように。
- エージェントのツールループ、Responses previous_response_id、catalog steering、短いセッションログ。
- OpenRouter SDK import がテスト注入を上書きしないよう修正。provider/client 初期化エラーを安全に。

## [0.5.51] - 2026-07-19

### 追加

- hooks: SessionStart/Setup/UserPromptSubmit の stdout を `[HOOK]` system コンテキストへ注入（プレーンテキストおよび `additionalContext` JSON）。Web/GUI は遅延適用。ログ再読込時は `[SKILL]` と同様に `[HOOK]` を保持。
- `:plugin install <name>`: bare 名を登録 marketplace から自動解決（Claude Code の `/plugin install genshijin` 相当）。
- `:help`: 概要表示と CMD_SPEC を含むコマンド別詳細。
- `translate_text`: 翻訳時のブランド/製品名保護。
- ツール JSON i18n 向け tmp ベース一括翻訳。

### 修正

- hooks: Claude Code 互換で `${CLAUDE_PLUGIN_ROOT}` をプラグインディレクトリに解決（環境変数も設定）。
- 空 assistant / no-tool ループ: 空の assistant を履歴から除去、WARN をモデル履歴に入れない、次ターン用 recovery prompt を追加。grok/xai の `UAGENT_EMPTY_NO_TOOL_MAX` 既定を 5 に引き上げ。
- 空 no-tool の続き: recovery を次の実 user にマージ（合成 user の積み上がり防止）、WARN を Web 向け UI-only assistant として記録、空 assistant の事前 append を抑止、sanitize で `_uagent_ui_only`/`_uagent_internal` を除外。
- Grok: CLI ステータスに reasoning effort（`LLM:` / `LLM:auto->...`）を表示。
- Grok/Responses: reasoning を `.` / `!` / `?` で改行せず連続ストリーム表示。
- i18n: 空値・英語のまま残っていた tool JSON を修正、パラメータ名保護、translate_text/audio_speech ロケール適用。
- lint: 未使用変数削除、関連モジュールの ruff/black 整理。

## [0.5.50] - 2026-07-18

### 追加

- llmcapa: 共通 `llmcapa_util` lookup（プロバイダ別名）、vision 判定、max-token クランプ、shrink ctx、`:model v` 詳細表示を強化。
- llmcapa: tokenizer 用 model id 解決、Responses/FIM の capability ゲート、Ollama/FIM/Grok の max-token クランプを追加。
- llmcapa: profile/translate/sub-agent の max-token クランプ、sub-agent 利用コスト見積、banner/`:model` の deprecated 警告、統合ドキュメント更新。
- llmcapa: vision ツール (analyze_image 系) で vision 可否チェックと max-token クランプを追加。
- llmcapa: DeepSeek/ZAI/Novita の共有 max_tokens、generate_image/img2img/semantic_search の image/embedding capability チェックを追加。
- llmcapa: STT 向け `supports_audio_input` / `check_audio_input_support` を追加（カタログ欠落は許可、completion max_tokens とは別扱い）。
- llmcapa: TTS 向け `supports_audio_output` / `check_audio_output_support` を追加（カタログ欠落は許可、completion max_tokens とは別扱い）。
- `audio_transcribe`: Grok/xAI バッチ STT を POST `/v1/stt`（multipart file または url）で対応。プロバイダ別名 `grok`/`xai`、既定 model `grok-stt-batch`、diarize/keyterm/filler_words/format 対応。
- `audio_speech`: Grok/xAI TTS を POST `/v1/tts`（requests）で対応。プロバイダ別名 `grok`/`xai`、既定 model `grok-tts` / voice `eve`、language/speed/codec マッピング。
- 管理ツールのループ検出: 対象名単位の fingerprint（`tool_load:name`）。`unload_tool(target)` および auto-unload（`disable_single_tool`）でその対象の load 連続回数をリセットし、unload→reload を誤検知しない。

### 変更

- llmcapa 依存を >=0.4.1 に更新。

## [0.5.49] - 2026-07-15

### 追加

- CLI/GUI/Web 起動後にツールをバックグラウンド予熱し、初回 `:` コマンドの遅延を低減。
- `switchbot-ble`: 公式 BLE API に沿った複数デバイス広告ステータスのデコード対応。
- browser_playwright セッション拡張および scale tool の設計メモを追加。

### 変更

- ツールプラグインは遅延ロードのまま、起動後バックグラウンドで予熱する方式に変更。

### 修正

- `shrink_llm`: 履歴要約 system メッセージの積み上げを防止し、既存要約を1件の rolling summary に統合。
- `shrink_llm`: 圧縮直後の再トリガーを抑えるヒステリシスを追加。
- Grok: history compress / profile の LLM 経路で simple_xai_chat を使用。
- Grok: ストリーム応答の二重表示を防止。

## [0.5.48] - 2026-07-13

### 追加

- TOOL_CREATOR_GUIDE.md を Google翻訳で33言語に翻訳。
- `translate_text` ツール: 改行プレースホルダを ⏎ (U+23CE) に変更（翻訳品質向上）。
- コードブロック保護用 `<<<BLOCKNNNN/>>>` マーカー形式を導入。

### 変更

- `translate_text`: プレースホルダ `[=BR=]` を `⏎` (U+23CE) に置換（Google翻訳による文字化け回避）。
- ツールドキュメント: 33言語版 TOOL_CREATOR_GUIDE.md を `docs/` に追加。

### 修正

- 翻訳文書内のコードブロックマーカーが Google翻訳の構造再編成後も適切に保持されるよう改善。

## [0.5.47] - 2026-07-13

### 追加

- WEB UI: 設定パネルに Reasoning 表示 ON/OFF トグルボタンを追加。
- デスクトップ GUI: ステータスバーに Reasoning 表示 🧠 トグルボタンを追加。
- WEB UI: コマンド実行結果（`:tools list`、`:help` など）がチャットに表示されるよう改善。
- `git_ops`: `rm` コマンドをサポート。

### 変更

- `scheck.py` ランチャーを統合: 全モードのエントリポイント（cli, gui, web, a2a, ws, setup）を1つのスクリプトに集約。
- UnifiedPanel.svelte: 一貫した border-radius、余白、ボタンスタイルに整理。
- `create-tool` スキルディレクトリ名を frontmatter 名に合わせて変更。

### 修正

- ハイコントラストモード: トグルノブに輪郭線を追加して視認性を改善。
- `catalog_tool.py`: 欠落していた `run_tool()` 関数を復元（開発モードで管理ツールがロード失敗する問題を修正）。
- デスクトップ GUI: フォントサイズメニューのチェックマークが現在のサイズを正しく反映するよう修正。
- `read_file_tool.py`: 末尾改行なしでの切り詰め処理を修正。

## [0.5.46] - 2026-07-13

### 追加

- sub-agent Phase 1-3 完了: マルチターン会話、全ツール対応、チェインツール、コスト追跡、動的ロール割り当て、構造化ログ。
- reasoning: `:r` コマンドの引数なしトグル動作（ON/OFF切替）、`max` レベル（`:r max` / `:r m`）、数値エイリアス（4=xhigh, 5=max）、表示オフ制御。
- llmcapa 統合: Claude/DeepSeek/ZAI/OpenRouter プロバイダ向け `reasoning_effort_values` 検証。
- i18n: 8個の新規パラメータの翻訳を34言語に追加、`sub_agent_chain_tool.json` を34言語で作成。

### 変更

- llmcapa 依存を >=0.3.3 に更新。
- reasoning: `ultra` レベルを削除（`xhigh` と `max` のみ維持）。OpenRouter の effort 値を正しく渡すよう修正。
- リポジトリから未使用ファイルを削除。

### 修正

- `apply_patch`、`cmd_exec_json`、`replace_in_file`、`list_windows_titles` のクロスプラットフォーム対応とバグ修正。

## [0.5.45] - 2026-07-12

### 追加

- 新ツール: `diff_files`（2ファイルの行比較）と `apply_patch`（unified diff パッチ適用）、全34言語 i18n 対応。

### 変更

- llmcapa 依存を >=0.3.1 に更新。
- README と33言語翻訳: ツール数170、並列セーフ111に更新。

### 修正

- `tests/test_llmcapa.py`: `Llama-3.2-90B-Vision-Instruct` と `Llama-4-Scout-17B-16E` の `expect_vision` フラグを修正（両モデルは vision 対応）。

## [0.5.44] - 2026-07-11

### 追加

- llmcapa v0.3.0 対応: `llmcapa.get()` に `provider` 引数を渡して正確なモデル検索を実現。
- テスト `test_llmcapa.py`（37テスト）: 全70プロバイダのモデル諸元を検証。
- ドキュメント: `docs/llmcapa_improvements.md`（llmcapa への改善要望）。
- ドキュメント: i18n ワークフローに `translate_text` ツールの使用方法を追記。

### 変更

- i18n ドキュメント統合: `DEVELOP_I18N.md` がホスト側(gettext)・ツール側(JSON)の両方式を1ファイルでカバー。
- README と33言語翻訳: ツール数171、並列セーフ89、プロバイダ数21に更新。
- 全 `.org` バックアップファイルを削除（計73ファイル）。
- スタブ文書 `DEVELOP_TOOL_I18N.md` と `ADD_LOCALE.md` を削除（統合ガイドにマージ）。
- llmcapa 依存を >=0.3.0 に更新。

### 修正

- `cmd_exec_json_tool`: subprocess.run の例外捕捉、戻り値 error キーの統一、cwd 空文字列ガード。
- `pwsh_exec_tool`: 全エラーメッセージを i18n 対応、脆弱な confirm 置換削除、タイムアウトプレースホルダ修正。
- `bash_exec_tool`: subprocess.run の例外捕捉、全エラーメッセージを i18n 対応。

## [0.5.43] - 2026-07-10

### 追加

- 2idx ツール: jv2idx, kt2idx, php2idx, rs2idx, ts2idx にプリプロセス、デコレータ/アノテーションスキップ、関数深度検出、複数行結合を追加。

### 変更

- `cmd_exec_tool` を削除（`cmd_exec_json_tool` に統合）。
- Black フォーマットを49ファイルに適用。
- 2idx ツールの JSON スキーマを新機能に合わせて更新。

### 修正

- ruff の無効な構文エラー44件を修正（`except X,Y` → `except (X,Y)`）。
- ruff の警告8件を修正。
- `compress_history_with_llm` から不要な `core=` パラメータを削除。

## [0.5.42] - 2026-07-10

### 追加

- i18n: 33言語の x_search_terms 翻訳を全ツールJSONファイル（59以上）に適用。
- VSCode: human_ask 統合、推論レベルドロップダウン、FIMコード補完。
- VSCode: ツール結果表示の設定切替（UAGENT_VSCODE_SHOW_TOOL_RESULT）。
- Web UI: マルチモーダル画像入力および表示対応。
- Web UI: data_url 最適化と WebSocket max_size 設定による添付ファイル処理改善。
- Grok/xAI: xai_sdk 統合（全パラメータ＋ツール使用対応）。
- ツール管理: 動的パーツール自動アンロード（Fibonacci バンプ閾値）。
- tool_catalog: クエリ時に最適なツールを自動読み込み。
- ドキュメント: TOOL_TRANSLATION_METHODOLOGY.md 追加（デリミタ戦略セクション含む）。

### 変更

- プロバイダ機能を provider_caps に集約。
- デバッグ用一時ファイル削除、.gitignore 更新。

### 修正

- OpenAI Responses API: 2ラウンド目以降の content 正規化、previous_response_id 対応。
- OpenAI Responses API: previous_response_id の stale エラー処理。
- Web UI: 画像添付の描画とツールメッセージ表示の修正。
- デバッグ出力: sys.__stdout__/sys.__stderr__ へのリダイレクトで診断改善。
- 各種: デバッグログ、一時ファイル、CONFIG デバッグログの削除。

## [0.5.41] - 2026-07-08

### 追加

- 新ツール `lint_js_ts`: Biome を使用した JavaScript/TypeScript リント（34言語対応）。
- 新ツール `mdformat_check`: Markdown フォーマットチェック/自動修正（YAML front matter 対応）。
- 新プロバイダ `novita`: OpenAI 互換 API プロバイダ（推論表示対応）。
- i18n: 全34言語の翻訳をツールに追加（mdformat、lint_js_ts、lint_format）。
- Web UI: reasoning_content 表示（ストリーミング/非ストリーミング）、ツールオーバーレイ、favicon。
- CLI: Responses API で reasoning_content を灰色表示（非ストリーミング時）。

### 変更

- フロントエンド再ビルド（固定アセットファイル名、SVG favicon）。
- プロバイダ一覧を `provider_caps.ALL_PROVIDERS` に集約。
- バックアップファイル（*.org*）、node_modules を削除、.gitignore 更新。
- mdformat/mdformat-frontmatter をコア依存からオンデマンド自動インストールに変更。

### 修正

- 画像生成: GPT image models のキーワード `fmt` → `output_format` に修正。
- 画像生成: DALL-E 専用 quality 値（standard/hd）を GPT モデルでフィルタリング。
- 画像生成: background 値を有効な値（transparent/opaque/auto）にマッピング。
- ツール登録: `run()` → `run_tool()` にリネーム（登録のため）。
- mypy: echonet_control、responses parser、uagent_llm、web.py の型エラーを修正。
- ruff: reasoning_content の `dir()` → `locals().get()` で置換。
- OpenAI Responses API: gpt-5.x モデルはストリーミング時に reasoning_text.delta を送信しないことを注記。

## [0.5.40] - 2026-07-07

### 追加

- `generate_zai`: ZhipuAI (ZAI) 互換コード生成ツール。
- `reverse_geocode`: Nominatim を使用した逆ジオコーディングツール（39言語対応）。
- `code_map`: JSON-LD オントロジー出力、インポート/関連抽出、i18n 対応。
- GUI/Web/A2A/VSCode: `.env.sec` ファイルの自動生成。
- `translate_text`: 対応言語の拡大。

### 変更

- GPT-5.4+ ツールリスト表示の調整。
- ドキュメント: ツール数 171（うち87並列セーフ）に更新、IoTテーブルに reverse_geocode 追加。
- ドキュメント: DEVELOP.md に JSON-LD オントロジーと Mermaid 依存関係グラフを追加。
- 未使用の skills/servicenow-open/ ディレクトリを削除。

### 修正

- Responses リトライ状態とツールユーティリティのエッジケース。
- `browser_playwright_run` と `run_tool` エイリアスの復元。
- i18n: `:tools reload` メッセージの34言語翻訳。
