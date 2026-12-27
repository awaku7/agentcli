# 同一ユーザー内 UAG プロセス間プレゼンス・メッセージング設計

Status: **CLI/GUI/Web/A2A の初期対応を実装済み。** Web は認証 principal・private room・project 単位、A2A は管理者 opt-in と明示的 inbox pull に限定する。`status_request` には公開済み status（明示 purpose が無ければホストの自動 status）で自動返信する。`request`（作業依頼）は CLI/GUI/Web では未信頼データとして囲んで新しい turn として届け（Web は private room のワーカーへ、配送時点の connection 再検証付き）、A2A inbox では飲み込まずメールボックスに残す。複数プロセス間の手動 UI smoke test は未実施。

## 1. 目的

同じマシン・同じ OS ユーザーで動作する UAG の CLI、GUI、Web、A2A が、互いの存在を把握し、必要に応じてメッセージを交換できるようにする。

- 新しい UAG が起動したとき、既存の UAG を一覧表示できる。
- 既存の UAG は後から起動した UAG を検知できる。
- 送信先を指定してメッセージを送れる。
- 状況照会（`status_request`）には、endpoint が公開している作業状況だけを送信元へ返信する。返信を受け取った側は UI 通知として表示し、LLM turn にしない。
- 作業依頼（`request`）は、CLI/GUI では本文を未信頼データとして囲み、新しい turn の入力として受信側へ届ける。実行中の turn には割り込まず、後ろに並ぶ。
- 既存のプロセス登録、イベントキュー、認証・認可の仕組みを活用する。

本設計はローカルの複数 UAG プロセスを対象とする。現行のプロセス登録簿や A2A を、そのままメッセージング機能とみなすものではない。

## 2. 現状と再利用する仕組み

| 既存機能 | 現状 | 本設計での利用 |
|---|---|---|
| `runtime/process_registry.py` | CLI/GUI/Web/A2A がユーザー専用状態ディレクトリへ自己登録する。記録は `instance_id`、entrypoint、PID、プロセス生成時刻など。 | UAG Admin 監視向けに現行どおり維持する。メッセージ機能の宛先一覧・認可には使わない。 |
| `core.event_queue` | CLI の入力やバックグラウンドイベントをメインループへ渡す。 | CLI の status reply を UI 通知として渡し、`request` は `local_request_received` イベントで次の turn の入力として渡す。GUI/Web は各 UI の通知機構を使う。 |
| `human_ask` | ホスト UI に人間への確認を依頼する既存ツール。 | ピアの status request/reply はエージェント turn にせず、この機能を経由しない。 |
| Web identity / room policy | Web は複数の認証済みユーザー、room、project を扱える。OIDC と trusted proxy 経由の企業認証構成がある。 | Web の送受信先を process だけでなく principal/room に束縛する。 |
| A2A | 別プロセスの HTTP エンドポイントで、Bearer 認証とタスク実行を行う。 | A2A は対話 UI と別の受信アダプターとして扱う。ローカル同一ユーザーであることだけを認可に使わない。 |

`instance_id` は UAG インストールの識別子であり、同一インストールの複数プロセス間で共通する。プロセス宛先の識別に単独で使わず、PID とプロセス生成時刻の組、または新規の起動ごとの process UUID を使う。

現行の process registry は Admin 監視向けのスナップショットであり、活動状態・会話本文・現在のタスクは記録しない。また、起動通知や定期監視は提供しない。

## 3. 用語と宛先

- **UAG process**: CLI、GUI、Web、A2A の実行プロセス。
- **process key**: 起動ごとに一意なプロセス識別子。既存の PID + `create_time` を使うか、process UUID を追加する。
- **endpoint**: メッセージを受け取る論理的な宛先。
  - CLI/GUI: process key。
  - Web: process key に加え、認証済み `principal_id` と `room_id`（必要なら session ID）。Web サーバープロセスだけでは宛先を特定できない。
  - A2A: A2A server/process と認証済みタスクコンテキスト。対話ユーザーの代わりとはみなさない。
- **message**: 一つの送信先を持つテキスト。送信元・宛先・作成時刻・状態を記録する。

## 4. 対象範囲と非目標

### 対象

- 同じ OS ユーザー、同じローカル UAG state directory を使うプロセス間の存在確認とテキストメッセージ。
- Web の場合は、OS ユーザー境界に加えて既存の Web principal/room/project 認可を維持する。
- CLI/GUI/Web は `request` 本文を未信頼データとして囲んで新しい turn として届ける。A2A は status 返信の明示的取得に限る。
- ユーザーの明示的な指示に応じた送信 Tool。

### 既定参加 / オプトアウト方針

同一OSユーザー内での自然な peer 発見を優先し、`UAGENT_LOCAL_MESSAGING` は既定で `on` とする。参加したくない UAG では `UAGENT_LOCAL_MESSAGING=off` を設定して再起動する。`status_request` には公開済みの `purpose`（無ければホストの自動 status）を返信する。`request` 本文は CLI/GUI でのみ、未信頼データとして囲んだ形でのみ会話に入る。メールボックスは運ぶ仕組みであり認可の境界ではない。

- CLI/GUI は対話実行時に自動で endpoint を登録する。非対話 CLI は登録しない。
- Web は認証済み private room の初回接続時に自動登録し、principal/room/project の範囲に限定する。公開 room は対象外。
- A2A は既定では参加しない。`UAGENT_LOCAL_MESSAGING_A2A=on` も明示された場合だけ endpoint を登録し、受信は task からの明示的 inbox 呼び出しに限る。
- `UAGENT_LOCAL_MESSAGING=off` の場合は endpoint と poller を起動せず、Tool からも送受信できない。再び `on` に戻すにはプロセスを再起動する。
- 既存 `process_registry` は UAG Admin 向け登録として維持し、メッセージ本文やタスク状態は登録しない。

利用者はCLIコマンドで状態を切り替えず、自然文でpeer一覧や送信を依頼し、LLMが `local_messaging` Tool を使う。既存の process registry は新機能の認証・認可には使わない。

### 非目標（初期版）

- 別マシンへの配送、インターネット中継、BLE/Nostr の再利用。
- 会話履歴やセッション状態の共有。
- 受信 request 本文を、送信元の素の指示として扱うこと。CLI/GUI へ届ける場合も未信頼データとして囲み、通常の user 発言とは区別する。
- ファイルや大容量添付の転送。
- プロセスの起動・停止・制御。
- Web/A2A の認証境界を迂回したユーザー間メッセージ。

## 5. 全体構成

```text
                    ┌────────────────────────────┐
                    │ SQLite endpoints table     │
                    │ 参加 endpoint の発見       │
                    └─────────────┬──────────────┘
                                  │ scan / poll
┌───────────────┐  send  ┌────────▼───────────┐  poll  ┌────────────────┐
│ UAG endpoint A│───────▶│ local message DB   │◀───────│ UAG endpoint B │
└───────────────┘        │ SQLite mailbox     │        └───────┬────────┘
                         └────────────────────┘                │
                                              status reply notification
                                                               │
                                                  frontend adapter
                                                               │
                                             UI-only status notice
```

SQLite は参加 endpoint の登録/heartbeat とメッセージの耐久化・複数プロセス間の排他に使う。endpoint の PID と process creation time は `psutil` で照合し、既存 `process_registry` は UAG Admin 向けに維持する。初期版はローカル DB の短周期ポーリングとし、ソケット・ポート・常駐サーバーを追加しない。受信ポーラーは `status_request` には公開済みの作業状況を status reply として送り、`request` は配送を受け付けたホスト（CLI/GUI）ではイベントキュー経由で新しい turn として届け、配送できない場合は status 自動返信に落とす。受信した status reply は型付き UI 通知として表示し、LLM turn にしない。

## 6. プロセス発見と状態表示

1. 既存の `process_registry` は UAG Admin 向け登録として維持し、メッセージ機能への参加同意には使わない。
1. 参加中の endpoint だけが SQLite の `endpoints` に自分を登録し、heartbeat を更新する。opt-out 中の UAG は peer 一覧に出さず、メッセージを送受信しない。
1. 参加中の UAG は `endpoints` のみを peer 一覧・起動通知の対象とし、process key の PID と `create_time` を OS のプロセス情報と照合する。
1. endpoint は正常終了/opt-out 時に削除する。クラッシュ時は heartbeat の期限切れと PID + `create_time` の照合で stale と判定し、PID だけで稼働中と判断しない。
1. 登録簿や DB が利用不能でも UAG 本体の起動は妨げない。監視・メッセージ機能は best-effort とする。

endpoint の状態表示には稼働情報（entrypoint、PID、起動時刻）に加え、workdir と短い purpose を含める。workdir は現在のプロセスのカレントディレクトリ（Web は private room の base_dir）、purpose は `UAGENT_WORK_PURPOSE` または `local_messaging(action=list, purpose=...)` で明示された最大500文字の要約とする。明示 purpose が無い場合、ホストの status provider が短い自動 status を heartbeat ごとに公開する（CLI/GUI は core の状態から「待機中」「処理中: 現在のラベル（実行中ツール名など）」「ユーザーの入力待ち」、Web は room の処理中/待機中）。会話本文・prompt・Tool 入出力を自動収集しない。作業状況は同じ scope の peer 一覧から直接参照でき、状態の登録・一覧表示に `human_ask` は使わない。CLI poller は inbox を約 0.5 秒ごとに確認し、heartbeat と workdir を 2 秒ごとに更新する。heartbeat が 15 秒以上古い endpoint は peer 一覧から除外する。

## 7. SQLite メールボックス

### 保存場所と制約

- `get_state_dir()` 配下に専用 DB（例: `local_messaging/messages.sqlite3`）を置く。
- 既定のユーザー専用ディレクトリと同等の OS 権限/ACL を維持する。
- 複数 OS ユーザー間の共有 DB、ネットワークファイルシステム上の DB は初期版の対象外。
- WAL、短い transaction、busy timeout を使い、ネットワーク待ちや人間の確認待ちの間は transaction/lock を保持しない。

### 最小データモデル案

`endpoints` テーブル:

| 列 | 目的 |
|---|---|
| `endpoint_id` | 参加 endpoint の UUID。Web では principal/room ごとに分ける |
| `process_key` | endpoint をホストする UAG プロセス |
| `entrypoint` | `cli` / `gui` / `web` / `a2a` |
| `pid` / `create_time` | OS process incarnation の照合。PID 再利用を誤認しない |
| `enabled_at` / `heartbeat_at` | 参加状態と稼働状態の確認。endpoint は heartbeat TTL で期限切れとする |
| `workdir` | ホストが共有する現在の作業ディレクトリ |
| `purpose` | endpoint が明示的に共有する短い作業目的（最大500文字）。prompt全文は保存しない |

Web 対応時は `principal_id` / `room_id` 等の認証・配送スコープを追加し、Web server process 一つを一つのユーザー endpoint とみなさない。

`messages` テーブル:

| 列 | 目的 |
|---|---|
| `message_id` | メッセージ UUID / 主キー |
| `sender_endpoint_id` | 送信元 endpoint |
| `recipient_endpoint_id` | 配送先 endpoint |
| `body` | UTF-8 テキスト。信頼されない入力として扱う |
| `message_kind` | `status_request` / `request` / `status`（状況の返信） / `reply`（`request` への答え） |
| `reply_expected` | 自動返信を求める `request` は1。旧版が書いた行は0 |
| `in_reply_to` | `reply` が答える `request` の `message_id` |
| `outcome` | `request` と `reply` に記録する結果。`completed` / `failed` / `interrupted` / `rejected` / `peer_gone` / `expired` |
| `created_at` / `expires_at` | 作成時刻と有効期限 |
| `status` | `pending` / `claimed` / `accepted` / `rejected` / `expired` / `failed`（`rejected` は確認フロー廃止後は使われない） |
| `claim_owner` / `claim_until` | 重複確認・処理を避ける短期 claim |
| `decided_at` | 受理の時刻 |

送信時に message row を commit してから成功を返す。受信側は宛先を限定して pending item を短期 claim し、UI へ渡す。受信側の受理を DB に反映する（受理は常に行われ、拒否のフローはない）。CLAIM lease は 60 秒で、受信処理中は poller が更新する。message の既定 TTL は 1 時間、terminal/expired row は期限後 7 日で削除する。配信保証は at-least-once とし、同じ message ID の二重 turn を受信側で抑止する。

初期版では本文サイズに上限を設け、添付は含めない。保持期間後の削除/expiry 処理を行う。配送先プロセスが終了した場合、メッセージを新しいプロセスへ自動転送しない。再起動後のプロセスは異なる process key であり、誤って別会話へ届けてはならない。

## 8. 受信・応答フロー

1. 参加中 endpoint の各ホストはバックグラウンド poller を起動し、`endpoints` の heartbeat と自分宛て inbox を確認する。heartbeat では、明示 purpose があればそれを、無ければホストの status provider の自動 status を公開する。
1. `status_request` を受信した場合、endpoint が公開している作業状況（明示 purpose、無ければ自動 status）だけを `status` メッセージとして送信元へ返し、受理済みにする。本文は会話・LLM・UIイベントへ渡さない。
1. `request` を受信した場合、配送を受け付けたホスト（CLI/GUI/Web）では受理済みにし、`local_request_received` イベントでホストへ渡す。CLI/GUI ホストは送信元を示す `[LOCAL]` 行を表示し、本文を `external_message_text` で未信頼データとして囲んで次の turn の入力にする。イベントループは直列なので、実行中の turn には割り込まず後ろに並ぶ。Web では room アダプタが、囲んだ本文を Web ワーカー経由で本物の新しい turn として実行する。turn の文脈は配送時点（到着時点ではない）で room に束縛された connection の `make_turn` から作り直し、OIDC セッションと room 権限を再検証する（無効なら turn を実行せず、room へ `[LOCAL]` の配送失敗通知を表示する）。room が処理中なら拒否せず空きを待ち、ワーカーの空き競合で落ちた turn は回数を区切って再試行し、それでも始められない場合は同じ失敗通知を表示する。配送できないランタイム（イベントキューが無い、ホスト未対応）では `status_request` と同じ自動返信に落とし、黙って捨てない。
1. `reply_expected` の `request` は、turn が終わると最後の回答を `reply` として1回だけ自動で返す。失敗・中断・フックによる拒否・受信側の終了・期限切れも、固定文の `reply` で知らせる。
1. `reply` を受信した場合、CLI/GUI/Web は表示したうえで、元の依頼を添え、未信頼データとして囲んだ新しい turn として実行する。`reply` への自動返信は無く、往復は1回で終わる。A2A は `inbox` で取得する。
1. `status` を受信した場合、`local_status_received` イベントとして UI に表示する。user turn や Tool 呼び出しにはせず、受信側のエージェント処理を開始しない。
1. `purpose` も自動 status も無い場合は、その旨（未公開）を返す。会話本文からタスク概要を推測して公開しない。
1. A2A は引き続き明示的な inbox Tool 呼び出しでのみ受信する。`status` 返信だけを task へ返し、`status_request` には自動返信し、`request` は決定せずメールボックスに残す（claim の期限が切れれば再び見える）。

## 9. エントリポイント別アダプター

| エントリポイント | 受信通知・確認 | 宛先/認可 |
|---|---|---|
| CLI | `status_request` は公開 status を自動返信する。`request` は `[LOCAL]` 行を表示し、未信頼データとして囲んで次の turn として実行する（実行中なら後ろに並ぶ）。`status` はUI通知として表示する。 | process key。 |
| GUI | CLI と同じ。ワーカーが `request` を通常の user turn と同じ経路で実行する。 | process key。 |
| Web | status reply を対象 private room のUIに表示する。自動 status は room の処理中/待機中。`request` は未信頼データとして囲んで、room の Web ワーカーで新しい turn として実行する（処理中なら空き待ち、競合で落ちたら回数を区切って再試行、最終失敗は room へ `[LOCAL]` 通知）。 | 認証 principal・room・project の完全一致が必要。配送時点で connection の `make_turn` により OIDC/AD等の identity と room 権限を再検証し、無効なら実行しない。公開roomとWebプロセス全体へのbroadcastは禁止。 |
| A2A | 自動 inbox listener は持たず、認証済みtaskの明示的な `local_messaging(action=inbox)` のみ。`status` 返信だけを未信頼データとして返し、`status_request` は自動返信し、`request` は決定せずメールボックスに残す。 | 管理者の `UAGENT_LOCAL_MESSAGING=on` と `UAGENT_LOCAL_MESSAGING_A2A=on` の両方が必要。さらにA2A Bearer認証、task context、ToolPolicyを維持する。 |

## 10. 送信 API / Tool 案

- `local_messaging(action=list, purpose=...)`: 到達可能な参加 endpoint と共有済みの workdir/purpose を一覧表示する。`purpose` を指定した場合は現在のendpoint情報として共有する（自動 status より優先される）。Webではprincipal/room/projectの範囲内に限定する。会話本文や秘密情報は返さない。
- `local_messaging(action=send, mode=status)`: 既定モード。一覧の `endpoint_id` を指定して `status_request` を送る。受信側は公開済みの作業状況のみを status reply として返す。
- `local_messaging(action=send, mode=request, message=...)`: 一覧の `endpoint_id` を指定して作業依頼（`request`）を送る。CLI/GUI/Web の受信側は本文を未信頼データとして囲んで新しい turn として実行する。配送できない受信側は status 自動返信で応じる。どちらのモードも message ID と配送受付状態を返す。
- `local_messaging(action=inbox)`: A2A専用。管理者opt-in済みA2A endpointに対し、現在の認証済みtaskが明示的に status reply のみを取得する。`status_request` は受信側の公開済み status で自動返信し、`request` 本文は返さず、決定もせずメールボックスに残す。

Tool は送信依頼を SQLite へ記録するだけで、宛先選定を曖昧にして broadcast しない。`status_request` / `request` / `status` を型で区別し、status reply が新しい reply を誘発しないようにする。`request` 本文は、囲み付きの新しい turn（CLI/GUI/Web）としてだけ会話に入り、それ以外はUI通知またはA2Aの明示的なstatus結果として扱う。旧版の受信側は未知の種類を従来どおり自動返信で処理し、新版の受信側は旧版が送る `request`（旧 status 照会）を配送可能な場合は turn として届ける（混在環境ではこの非対称が残る）。

## 11. セキュリティ・プライバシー

- 同一 OS ユーザー内の利便機能であり、同じ OS ユーザー権限のプロセス同士を隔離するセキュリティ境界ではない。
- デフォルト state directory の ACL/permissions を維持し、別 OS ユーザーからの読み取り/書き込みを許さない。手動で異なる OS ユーザー間に `UAGENT_STATE_DIR` を共有する構成は非対応とする。
- process registry は発見情報であり、認証・認可トークンではない。PID、`instance_id`、ファイル名を秘密として扱わない。
- Web はローカル DB にアクセスできることを Web user の認可根拠にしない。送受信は `principal_id`、room、project membership と session validity に束縛する。
- 受信 request 本文は信頼しない。会話へ入るのは CLI/GUI/Web で `external_message_text` により未信頼データとして囲まれた形だけであり、通常の user 発言としては扱わない。status の自動返信には会話内容を推測せず、明示的に公開された `purpose` かホストの機械的な自動 status（活動ラベルだけ）を使う。受信 status もUI上の情報として扱い、指示として実行しない。
- ログに本文を不用意に残さず、監査には message ID、送受信 endpoint、判定、時刻などの最小メタデータを使う。
- DB が壊れている/権限が不正/書き込み不能な場合、メッセージ機能を停止し、UAG 本体の対話は継続する。

## 12. ライフサイクルと障害時の挙動

- 起動: state directory と UI identity を確定後、既存 process registry を照合し、自分を登録して poller を開始する。
- 終了: poller を停止し、DB connection を閉じ、既存の process registry cleanup を行う。
- graceful shutdown: 宛先 process key の pending item は expired または undeliverable とする。
- crash: stale process registry entry は PID + process creation time で除外する。未決 item は lease expiry 後に回収するが、別 process key へ自動転送しない。
- DB contention: transaction は短く保ち、busy timeout 後は bounded retry。LLM/API/UI の待機中に DB transaction を保持しない。
- poller failure: エラーを記録して再試行し、CLI/GUI/Web のメインイベントループを停止させない。

## 13. 実装フェーズ案

1. **CLI/GUI**: 対話起動時に自動参加。`UAGENT_LOCAL_MESSAGING=off` で opt-out。`status_request` には公開済みstatus（明示 purpose、無ければ自動 status）を返信する。`request` は未信頼データとして囲んで新しい turn として届ける。受信statusはUI通知として表示する。
1. **Web**: 初回接続時にprivate room endpointを自動作成。principal/room/project scoped routing、OIDC/room再検証を利用する。自動 status は room の処理中/待機中。`request` は room worker へ配送し、未信頼データとして囲んだ新しい turn として実行する。配送時点の再検証に失敗した場合と、空き待ち・再試行でも始められない場合は、turn を実行せず room へ `[LOCAL]` の配送失敗通知を表示する。status replyは対象roomにだけ表示する。共通設定が `off` なら参加しない。
1. **A2A**: `UAGENT_LOCAL_MESSAGING_A2A=on` の明示的な管理者設定が必要（共通設定 `off` も尊重）。自動受信せず、認証済みtaskからの明示的な `inbox` pull ではstatus replyだけを返す。`request` は決定せずメールボックスに残す。

全フェーズで同じ mailbox schema と message state machine を使い、frontend 間で別の配送実装を複製しない。

## 14. 受け入れ条件・テスト観点

- 複数の CLI が同一 state directory で登録され、各プロセスを別々に識別できる。
- 新規起動/正常終了を既存プロセスが検知し、PID 再利用や stale record を誤認しない。
- 送信先以外にメッセージが漏れず、並行 poller による重複 response が抑止される。
- `status_request` には公開済み status だけが返信され、本文が受信側の会話に入らない。明示 purpose が無い場合はホストの自動 status が返る。
- `request` は CLI/GUI/Web で、未信頼データとして囲まれた新しい turn として受信側の会話に入る。A2A の会話には入らない。Web では配送時点の再検証に失敗した request は会話に入らず、失敗通知だけが room に表示される。
- `status` reply はUI通知として表示され、request/status の往復が無限に続かない。
- `request`/`status` の到着が実行中のラウンドを中断しない。`request` は現在の turn の後ろに並ぶ。
- status 未設定（purpose も自動 status も無い）時は未設定と明示し、会話本文からタスク内容を推定しない。
- Webのstatus通知は宛先private room/principal/projectに限定される。
- OIDC の失効/room 権限変更後に Web の古い宛先へ配信・表示しない。
- A2A endpoint は両管理者フラグなしでは作られず、明示的な inbox 呼び出しでも request 本文を返さない。
- mailbox の利用不能が通常の UAG 起動・会話を妨げない。

## 15. 関連資料

- [UAG プロセス自己登録](../UAG_PROCESS_REGISTRY.md)
- [Web multi-user / OIDC identity](UAG_OPENTELEMETRY_WEB_IDENTITY.md)
- [Active Directory / Windows 認証](../ACTIVE_DIRECTORY.ja.md)
- [Interrupt / cancellation](../INTERRUPT.md)
- [Multi-Agent and Remote Runtime](../MULTI_AGENT_RUNTIME.md)
- [Scheduler instance isolation](SCHEDULER_INSTANCE_ISOLATION_DESIGN.ja.md)
