# pybitchat 開発者向けメモ

使い方は [BITCHAT](../../../docs/BITCHAT.md)、修正前の監査とAndroid調査の記録は[履歴](../../../docs/archive/BITCHAT_AUDIT.md)を参照してください。

## 対応状況

今回、以下を実装側で対応した。

- ANNOUNCE / MESSAGE / FILE_TRANSFER / LEAVE / FRAGMENT の署名検証
- Noise DMの平文フォールバック廃止
- BLE通知のpeer別ストリーム再構成
- TTLを使った署名保持relayと受信元への再送抑止
- 受信ファイルの同名上書き防止
- BLEサービスの二重起動防止
- BLEサービス異常終了時のrunning状態修正
- BLEの公開メッセージをNostrへブリッジ
- Noiseの1024件sliding replay window
- Noise handshakeのtimeout / state reset / 競合アクセス保護
- Noise handshakeメッセージの厳密な長さ検証
- Noise sessionの有効期限
- Noise outer frameの署名なし送信
- 255バイトを超えるBLE Noise DMのチャンク分割
- identity秘密鍵のOS credential store保存（非対応環境は.env.sec方式へフォールバック）
- Noise XX handshakeの空payload認証タグ（message 2=96バイト、message 3=64バイト）
- cryptographyのRaw serialization APIを使った鍵エンコード
- Noise実装を`bitchat_noise.py`へ一本化し、旧重複状態機械を削除

Noiseの外側フレーム自体は、現行プロトコルどおり署名対象外としている。Noiseのハンドシェイクと暗号化フレームは、TTLを保持したrelay対象として追加した。実機相互接続では、引き続きNoiseのreplay制御と複数hop通信を確認する必要がある。

## 未対応・残課題

主要な明白なバグは対応済みだが、以下は未完了である。

1. **実機相互接続テスト**

   - Android / iOSとの実BLE通信
   - 複数hopのrelay
   - Noiseハンドシェイクの複数hop動作

1. **Noiseの実機replay相互接続確認**

   - 1024件sliding windowは実装済み
   - Android / iOS間で順不同配送と重複nonceを実機確認する必要がある

1. **Fragment再構成の入力検証**

   - 同一転送内で `total_fragments` が変わらないことの検証
   - 総サイズ上限
   - 異常な断片系列の拒否

1. **relayの経路制御**

   - 現在はTTLと受信元除外を備えた簡易フラッディング
   - `../bitchat` の詳細なrelay policyや宛先最適化は未対応

1. **署名鍵の永続的なpinning / TOFU制御**

   - 現在は実行中のANNOUNCEで学習した署名鍵を利用
   - 再起動後の鍵ローテーション・なりすまし耐性は要検討

したがって、現状は主要な明白なバグを修正した段階であり、プロトコル互換性とセキュリティの最終確認は未完了である。

## Androidとの相互接続の未解決点

Android側では、Pythonから256バイトのmsg2を送信した後もmsg1が再送され、msg3が返らない場合がある。

このため、残る確認対象はAndroid端末上の実行時処理である。

- `BinaryProtocol.decode` の実際の結果
- `PacketRelayManager.isPacketAddressedToMe` のrecipient ID判定
- `NoiseSessionManager.processHandshakeMessageWithResult` の例外
- `BluetoothPacketBroadcaster` / GATT送信経路でのmsg2受信状況

GitHubコードから仕様は確認できるが、Androidが実行時にmsg2を拒否した直接の理由は端末ログがないと確定できない。


## Android Noise DM 相互接続デバッグ手順

### 目的

Android版bitchatとPython版`pybitchat`のNoise DMハンドシェイクが完了せず、Python側で次のログが繰り返される場合の切り分け手順。

```text
HS: repeated msg1; restarting responder
HS: resending msg2 len=96
send to ... wire=256
```

Noiseの鍵計算を変更する前に、Pythonのmsg2がAndroidへ届いているか、Android側のどこで処理が止まっているかを確認する。

### 現在のPython側修正

`src/uagent/tools/pybitchat_shared.py` に次の修正を入れている。

1. Noise受信フレームのrecipient IDを自分のPeer IDと照合する。
1. 宛先不一致のNoiseフレームはローカル処理しない。
1. relay判定は宛先チェックより前に行うため、メッシュ転送は維持する。
1. Noise送信時にpayload長、raw長、wire長、recipient IDをログ出力する。

送信ログの形式：

```text
[bitchat] [debug] NOISE TX type=16 recipient=<peer-id> payload=96 raw=<n> wire=256
```

`payload=96`はNoise msg2、`wire=256`はBLE送信用のPKCS#7パディング後の長さを示す。

### 事前準備

1. AndroidとPythonのbitchatを一度停止する。
1. 両方を再起動する。
1. announceが完了し、相手のPeer IDが認識された状態にする。
1. 同時に何度も送らず、DMを1回だけ送る。

同じハンドシェイクを繰り返すと、重複msg1や古いpendingセッションが混ざるため、試験ごとに再起動する。

### Python側ログの確認

Pythonを実行しているターミナルで、次を確認する。

```text
NOISE_HANDSHAKE ... len=32
HS: responder msg1 path
HS: sending msg2 len=96
NOISE TX type=16 recipient=... payload=96 raw=... wire=256
```

または、既存の再送ケースでは次を確認する。

```text
HS: repeated msg1; restarting responder
HS: resending msg2 len=96
NOISE TX type=16 recipient=... payload=96 raw=... wire=256
```

確認項目：

- `payload=96`になっているか
- `wire=256`になっているか
- `recipient`がAndroid自身の8バイトPeer IDか
- `send FAILED`が出ていないか

### Android側ログの確認

#### Android Studioを使う場合

Android Studioの**Logcat**を開き、対象端末・対象アプリを選択する。

次のキーワードで絞り込む。

```text
Noise
Handshake
BinaryProtocol
PacketRelayManager
BluetoothPacketBroadcaster
```

#### adbを使う場合（Windows PowerShell）

まずログをクリアする。

```powershell
adb logcat -c
```

次に絞り込み表示する。

```powershell
adb logcat -v time | Select-String -Pattern "Noise|Handshake|BinaryProtocol|PacketRelayManager|BluetoothPacketBroadcaster"
```

ファイルに保存する場合：

```powershell
adb logcat -v threadtime > android-bitchat.log
```

この状態でPythonからDMを1回送り、終了後に`Ctrl+C`で停止する。

### Android側で確認するログ

#### 1. msg2を受信しているか

次のようなログを探す。

```text
NOISE_HANDSHAKE
len=256
```

または、パディング除去後のpayload長を示すログ。

```text
payload length = 96
```

#### 2. 宛先判定で破棄していないか

次の語を探す。

```text
isPacketAddressedToMe
recipient ID
local peer ID
not addressed
```

#### 3. Noise処理で失敗していないか

次の語を探す。

```text
processHandshakeMessage
authentication failed
invalid message
handshake exception
```

#### 4. msg3を送信しているか

次の語を探す。

```text
msg3
NOISE_HANDSHAKE
writeCharacteristic
BluetoothPacketBroadcaster
```

### 判定表

| 結果 | 推定原因 | 次に確認する場所 |
|---|---|---|
| Androidにmsg2受信ログがない | BLE送信先、GATT書き込み、接続リンク | Pythonの`send FAILED`、AndroidのBluetoothログ |
| msg2受信後にrecipient不一致 | Peer IDまたは宛先IDの不一致 | Pythonの`NOISE TX recipient`とAndroidのlocal Peer ID |
| msg2受信後にauthentication failure | Noise鍵、初期ハッシュ、msg2内容、パディング除去 | AndroidのNoise例外、Pythonのannounce済みNoise公開鍵 |
| msg2処理成功だがmsg3がない | Androidのセッション状態または応答送信処理 | AndroidのNoiseSessionManager、BluetoothPacketBroadcaster |
| Androidがmsg3を送信しているがPythonに届かない | AndroidのBLE書き込みまたはPythonのnotify受信 | Androidの送信ログ、Pythonの`NOISE_HANDSHAKE len=64` |

### 重要な長さ

| メッセージ | Noise payload | BLE wire |
|---|---:|---:|
| msg1 | 32バイト | 通常は256バイトbucket |
| msg2 | 96バイト | 通常は256バイトbucket |
| msg3 | 64バイト | 通常は256バイトbucket |

`wire=256`は異常ではない。Noise msg2本体はパディングを除いた`96`バイトである。

### 今回の優先確認順

1. Pythonの`NOISE TX`ログでrecipient IDを確認する。
1. Android Logcatでmsg2受信ログを探す。
1. Androidが表示するlocal Peer IDとPythonのrecipientを比較する。
1. Androidがmsg2をNoise処理したか確認する。
1. Androidからmsg3が送信されたか確認する。
1. msg3がなければ、Android側の宛先判定またはNoise例外を調べる。

### 関連実装

- Python Noise状態機械：`src/uagent/tools/bitchat_noise.py`
- Python BLE/DM処理：`src/uagent/tools/pybitchat_shared.py`
- iOSの参照実装：`../bitchat/bitchat/Noise/NoiseSessionManager.swift`
- iOSのNoise受信処理：`../bitchat/bitchat/Services/BLE/BLENoisePacketHandler.swift`
- Noiseパディング仕様：`../bitchat/localPackages/BitFoundation/Sources/BitFoundation/MessagePadding.swift`
