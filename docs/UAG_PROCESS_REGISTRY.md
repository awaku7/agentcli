# UAGのプロセス自己登録（UAG Admin監視用）

UAGの通常の実行入口 `uag`（CLI）、`uagg`（GUI）、`uagw`（Web）、`uaga`（A2A）は、起動時の設定と作業ディレクトリを解決した後、ユーザー専用状態ディレクトリ（既定 `~/.uag/process_registry`）に小さなJSONを自己登録します。**追加の起動オプション、PID入力、専用トークンの手入力は不要**です。`uag admin export`などの管理用サブコマンドは実行中UAGとして登録しません。

## 記録内容と安全性

各JSONの項目は `version`・`instance_id`・`entrypoint`・`pid`・`create_time` のみです（UAG Adminはこの項目に完全一致する記録だけを読むため、項目を増やさないこと）。コマンドライン、環境変数、ファイルパス、秘密情報、会話本文・Tool入出力は含みません。UAGが正常に終了した際には登録ファイルを削除します。クラッシュ時に古い記録が残る場合がありますが、監視側ではOSのPIDと**プロセス生成時刻**を再照合し、PID再利用を誤って稼働中と表示しないようにしています。

スケジューラの引き継ぎ判定に使う記録は、別ディレクトリ `scheduler_owners` に、スケジューラの `instance_id` ごとに1ファイルで保存します（`version`・`scheduler_instance_id`・`pid`・`create_time`・`start_key`・`schedules_key`・`exited`）。`schedules_key` はスケジュールファイルのパスのハッシュで、別のスケジュールファイルを使う起動が相手の記録を消さないために使います。`start_key` はLinuxのブートIDと起動時刻（クロックティック）から作る識別子で、時計の補正で `create_time` の値が動いても同じプロセスだと判定できます。正常終了時は `exited` を付けて残し、タイマーが残っていない終了済みプロセスの記録は、次にUAGが起動したときに削除します。

POSIXでは所有者専用のディレクトリ／ファイル権限を使用します。Windowsではユーザー専用の継承保護ACLを設定・検証します。登録できない場合もUAG本体の起動を妨げないベストエフォートの機能です。**登録簿はプロセス制御の認可根拠には使用できません**。同じOSユーザーで動く別プロセスは、そのユーザーのファイルにアクセスできる点にも注意してください。

## UAG Adminとの組み合わせ

- **同じPC：** AdminをUAGと同じOSユーザー・同じ `UAGENT_STATE_DIR` で動かすと、CLI／GUI／A2Aの自己登録をインスタンスUUID単位で読み取れます。登録済みWeb URLがLANアドレスやHTTPSホスト名でも、これらのレコードを読み取ります。Webの待受プロセス自体はloopbackと認証済みmanifestを照合した場合にのみ表示します。
- **別PC：** UAGホストに `uag-admin-supervisor` を起動し、AdminとHTTPSで接続します。Supervisorも同じOSユーザー・`UAGENT_STATE_DIR` を使い、登録簿を自動取得します。`UAG_SUPERVISOR_TARGETS_FILE` を指定したときだけ従来の手動ターゲット方式へ切り替わります。
- **制限：** 監視は読み取り専用のスナップショットです。プロセス起動・停止、定期ポーリング、通知はまだ実装されていません。

[連携ファイルの標準手順](UAG_ADMIN_FILE_PAIRING.md) を参照してください。
