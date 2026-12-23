# pybitchat / bitchat 実装監査と相互運用調査の記録

> 履歴資料。ここに書かれた問題には、後に修正したものがあります。現在の対応状況と残課題は [BITCHAT_DEVELOP](../../src/uagent/docs/BITCHAT_DEVELOP.md) を参照してください。

## 実装監査

### 対象

- `src/uagent/tools/pybitchat_shared.py`
- `src/uagent/tools/bitchat_noise.py`
- `../bitchat` の Swift 実装
- `docs/BITCHAT.md`

再調査では、プロトコル定義、BLE受信処理、署名検証、Noise DM、ファイル転送、relay処理を比較した。

### 確定度が高い問題

#### 1. 受信パケットの署名検証がない

`pybitchat_shared.py:1200` 付近では、受信通知を `decode()` した後、そのまま `_dispatch()` に渡している。

```python
pkt = decode(bytes(data))
if pkt is not None:
    _dispatch(pkt)
```

`bitchat_protocol.decode()` はパケット構文を解析するだけで、署名を検証しない。`_dispatch()` でも以下の受信パケットを署名検証なしで処理している。

- `ANNOUNCE`
- `MESSAGE`
- `FILE_TRANSFER`

`../bitchat` 側では、`BLEAnnounceHandler`、`BLEPublicMessageHandler`、`BLEFileTransferHandler` などで署名検証を行っている。

**影響:** peerのなりすまし、偽メッセージ、偽ファイル転送。

> 注意: `NOISE_HANDSHAKE` / `NOISE_ENCRYPTED` の外側パケットが署名なしなのは、現行プロトコル設計上の扱いであり、公開パケットの署名検証欠如とは別問題。

#### 2. Noise DMが平文にダウングレードする

`pybitchat_shared.py:1390` 前後では、Noiseセッションが確立できない場合に、通常の `MESSAGE` パケットとして送信する経路がある。

```python
# Fall through to plain-text DM
```

`../bitchat` 側ではプライベート通信を `noiseEncrypted` に限定しており、暗号化できない場合に平文送信しない。

**影響:** DMの内容が暗号化されず、中継peerなどから読める。

#### 3. Mesh relay処理が実際のBLE受信経路に接続されていない

Python側には以下のクラスが存在する。

```python
class MessageDeduplicator
class RelayController
```

しかし、これらは主に単体テストから利用されており、BLE受信処理 `_dispatch()` から使われていない。

`_dispatch()` は受信後に表示、LLM注入、ファイル保存、Noise処理を行うだけで、以下を実行していない。

- 他のBLE peerへの再送
- TTL減算
- relay対象判定
- 送信元への再送抑止
- relay jitter

`docs/BITCHAT.md` では「message relay」と説明されているため、ドキュメントと実装も不一致。

**影響:** 複数hopのmeshとして機能せず、直接接続されたpeer間通信に近い。

#### 4. BLE通知のストリーム再構成がない

Python側はBLE通知1回分を完全なパケットとしてdecodeしている。

```python
pkt = decode(bytes(data))
```

一方、`../bitchat` 側には以下がある。

- `NotificationStreamAssembler`
- `bufferNotificationChunk`
- peerごとの受信バッファ
- ヘッダーからのフレーム長判定
- 複数通知の再構成

MTU境界で分割された通知や複数フレームが連結された通知を、Python側は正しく扱えない可能性がある。

**影響:** 大きなパケット、断片化パケット、Androidとの通信で受信失敗。

#### 5. 受信ファイルを同名上書きする

Python側は次のように保存している。

```python
save_path = os.path.join(_DOWNLOAD_DIR, safe_name)
with open(save_path, "wb") as f:
    f.write(fdata)
```

`../bitchat` 側には既存ファイルとの衝突を避ける `uniqueFileURL()` がある。

**影響:** 同名ファイルの受信時に、既存のダウンロードファイルが無警告で消える。

### 追加で確認できた問題

#### 6. `start()` の二重起動

BLEがすでに動作中でNostrだけを追加起動するために、次を呼ぶケースを考える。

```python
start(nostr=True)
```

`_RUNNING` がすでに `True` で、Nostrが停止中の場合、Nostrだけを追加するのではなく、BLEリスナースレッドをもう一つ作る経路がある。

**影響:** BLEスキャンの二重化、peer接続状態のリセット、重複通知、グローバル状態の競合。

#### 7. `_NOSTR_BRIDGE` が実際には使われていない

起動時に次の設定を行っている。

```python
_NOSTR_BRIDGE = True  # enable BLE->Nostr forwarding
```

しかし、このフラグを参照して受信BLEメッセージをNostrへ転送する処理は確認できない。Nostrへ送られるのは、主に `enqueue_send()` を明示的に通った送信である。

**影響:** 想定されるBLE→Nostrブリッジが機能しない。

#### 8. BLEサービスの起動失敗を隠して `running` のままになる

リスナースレッドは例外を握りつぶしている。

```python
def _listener_loop(...):
    try:
        loop.run_until_complete(...)
    except Exception:
        pass
```

一方、`start()` はBLEスレッド起動直後に `_RUNNING = True` にする。

**影響:** BLEスキャン開始失敗や依存関係エラーが起きても、`status()` が `running` を返す可能性がある。

### 優先順位

1. 受信パケットの署名検証
1. Noise DMの平文フォールバック廃止
1. BLE通知ストリーム再構成
1. 実際のmesh relay処理の接続
1. ファイル名衝突時の上書き防止
1. `start()` の二重起動防止
1. BLE起動失敗の状態反映

### テスト状況

以下の既存テストは通過した。

- `tests/test_pybitchat_protocol.py`
- `tests/test_pybitchat_fragment.py`
- `tests/test_pybitchat_noise.py`
- `tests/test_pybitchat_relay.py`
- プロジェクト全体のpytest

ただし、既存テストは主にパケットencode/decode、Noise状態機械、断片再構成、relayクラス単体を対象としている。実際のBLE通知、署名検証、複数peer relay、Android相互接続は十分にカバーしていない。

この監査ではコード変更・修正・コミットは行っていない。


## Android / Python Noise 相互運用調査

### 対象

- Android: `permissionlesstech/bitchat-android`
- 確認コミット: `c02dda308e8a1404d6a6697a4853825723a7413e`
- ローカルclone: `bitchat-android/`
- Python側: `src/uagent/tools/bitchat_noise.py`、`src/uagent/tools/pybitchat_shared.py`

### Android側で確認した仕様

#### Noise

- プロトコル名: `Noise_XX_25519_ChaChaPoly_SHA256`
- msg1: 32バイト
- msg2: 96バイト（空payloadの認証タグ16バイトを含む）
- msg3: 64バイト（空payloadの認証タグ16バイトを含む）
- Noiseハンドシェイクはrecipient ID宛てである必要がある
- Noiseハンドシェイクパケットは署名検証の対象外

#### BLEパディング

`BLEPacketPaddingPolicy.kt` では、以下だけをパディングする。

- `NOISE_HANDSHAKE`
- `NOISE_ENCRYPTED`

`MessagePadding.kt` のブロックサイズは次の通り。

```text
256 / 512 / 1024 / 2048
```

パディングはPKCS#7形式で、パディング長のバイトを末尾に繰り返す。

### 発生していた現象

Pythonからmsg2を送信すると、Androidからmsg3ではなくmsg1が再送された。

```text
Python: msg2 len=80
Python: wire=256
Android: msg1 len=32 を再送
```

Python側では、32バイトの再送msg1をmsg3と誤認し、`msg3 too short: 32` になっていた。

### Python側で実施した修正

#### 1. Noise初期ハッシュ

Noise仕様では、プロトコル名がHASHLEN以下の場合、SHA-256化せずゼロパディングする。

`Noise_XX_25519_ChaChaPoly_SHA256` はちょうど32バイトなので、Androidと同じくプロトコル名をそのまま初期値として使用するよう修正した。さらにAndroidの `HandshakeState.start()` は空のprologueでも `MixHash` を実行するため、Python側でも開始時に `SHA256(h || empty)` を適用するよう修正した。

#### 2. Noise BLEパディング

Python側の一般パディングは128バイト基準だったため、Noise送信では使用せず、Android互換の256バイトPKCS#7パディングを明示的に適用するよう修正した。

#### 3. 再送msg1の処理

responderのpending状態で32バイトを受信した場合、msg3として処理せず、再ハンドシェイク開始として処理するよう修正した。

#### 4. 失敗状態の破棄

msg2/msg3処理に失敗した場合、pending Noiseセッションを破棄し、次回のハンドシェイクを新しい状態から開始するよう修正した。

#### 5. 重複パケット抑止

BLE再送で同一メッセージが複数回届く場合に、表示・LLM注入が重複しないよう、送信元・種別・タイムスタンプ・payloadによる重複排除を追加した。

### 検証結果

- Python構文チェック: 成功
- Noise XX Python内部self-test: 成功
- msg1/msg2/msg3: `32 / 96 / 64`
- Android側の仕様コードとの照合: 完了
