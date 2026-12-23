# Network Toolkit

ネットワーク関連ツールの設計、実装方針、現行ステータスを統合した文書です。

## 1. 目的と適用範囲

Pythonから、ネットワークの発見、疎通確認、パケット送信、pcap解析、詳細プロトコル解析、監視・検知、HTTP/API確認、ローカルネットワーク情報取得を統一的に提供する。

対象は、管理下の検証環境、社内ネットワーク、または明示的に許可された対象に限定する。読み取り・発見・監視・送信を分離し、送信・スキャン・ライブキャプチャは対象、速度、回数、タイムアウト、権限を制限する。

## 2. ツール構成

| ツール | 主な実装 | 権限分類 | 役割 | 状態 |
|---|---|---|---|---|
| `local_network` | psutil / OSアダプター | READ | 自端末のIF、接続、プロセス相関 | 実装済み |
| `network_discover` | nmap / socket | DISCOVERY | ホスト、ポート、サービス発見 | 実装・設計統合 |
| `packet_probe` | Scapy / socket | DISCOVERY | 限定的な疎通確認・プローブ | 実装・設計統合 |
| `packet_send` | Scapy | WRITE | 構造化パケット送信 | 制限付き |
| `pcap_analyze` | dpkt / Scapy | READ | pcapの概要、集計、抽出、検出 | 安定機能 |
| `protocol_inspect` | tshark / PyShark | READ | 詳細プロトコル解析 | 実装・設計統合 |
| `traffic_monitor` | Zeek | MONITOR | 通信ログ生成 | 外部依存 |
| `threat_detect` | Suricata | MONITOR | シグネチャ検知 | 外部依存 |
| `web_request` | httpx | READ/NETWORK | HTTP/API確認 | 実装・設計統合 |
| `web_intercept` | mitmproxy | MONITOR/WRITE | テスト用記録・変更・再送 | 任意機能 |

## 3. 共通アーキテクチャ

```text
Tool API
  ↓ 入力検証
Policy Engine
  ↓ 対象・権限・レート制限
Adapter Layer
  ├── LocalNetworkAdapter
  ├── NmapAdapter
  ├── ScapyAdapter
  ├── DpktAdapter
  ├── TsharkAdapter
  ├── ZeekAdapter
  └── SuricataAdapter
  ↓
Normalizer
  ↓
共通レスポンス + 監査ログ
```

### 共通レスポンス

```json
{
  "ok": true,
  "request_id": "req-20260101-000001",
  "operation_id": "op-20260101-000001",
  "tool": "network_discover",
  "started_at": "2026-01-01T12:00:00Z",
  "finished_at": "2026-01-01T12:00:01Z",
  "duration_ms": 1000,
  "data": {},
  "warnings": [],
  "errors": []
}
```

入力未指定値は`null`、空配列は`[]`、不明値は推測せず`null`とする。外部入力・出力時刻はISO 8601 UTC、処理時間は`duration_ms`で返す。

### 共通エラー

```text
INVALID_INPUT
TARGET_NOT_ALLOWED
RATE_LIMIT_EXCEEDED
TOOL_NOT_FOUND
PERMISSION_DENIED
DEPENDENCY_ERROR
TIMEOUT
PARSE_ERROR
OUTPUT_LIMIT_EXCEEDED
DRY_RUN_ONLY
EXTERNAL_DEPENDENCY_MISSING
PRIVILEGE_REQUIRED
PLATFORM_UNSUPPORTED
FALLBACK_USED
```

## 4. Policy Engineと安全制御

```yaml
policy:
  allowed_targets:
    - 127.0.0.1/32
    - 192.168.1.0/24
  denied_targets:
    - 0.0.0.0/0
  max_targets_per_request: 256
  max_ports_per_request: 128
  max_packets_per_request: 10
  max_runtime_seconds: 300
  max_payload_bytes: 1400
  min_packet_interval_ms: 100
  allow_broadcast: false
  allow_multicast: false
  allow_raw_packet: false
  require_confirmation_for_write: true
```

判定順序は、入力スキーマ検証、IP/CIDR/ポート正規化、allowlist照合、権限確認、回数・サイズ・時間確認、dry-run判定、実行、結果正規化・監査記録とする。

送信・スキャン・キャプチャには時間、回数、サイズ、速度の上限を設ける。live captureは明示指定時だけ実行し、既定ではloopbackを対象とする。権限昇格やNpcap/libpcapの導入、OSパッケージの無断インストールは行わない。

## 5. `local_network`

### 5.1 目的と対応OS

OSをまたいでローカルネットワーク情報を取得する。共通情報は`psutil`、OS固有の詳細機能はアダプターで実装する。

| OS | 共通実装 | 詳細実装 |
|---|---|---|
| Linux | psutil | pyroute2 |
| Windows | psutil | PowerShell / Windows API |
| macOS | psutil | ifconfig / SystemConfiguration |

### 5.2 操作

```text
interfaces    インターフェースとアドレス
connections   TCP/UDP接続、状態、PID、プロセス名
correlate     pcapメタデータと自端末接続の照合
capabilities  OS・依存・権限の確認
```

提供情報はインターフェース名、MAC、IPv4/IPv6、ネットマスク、状態、MTU、接続状態、必要に応じた自端末プロセス情報とする。他端末のプロセス名は取得しない。

必須依存は`psutil`、Linux詳細機能は任意の`pyroute2`とする。取得不能な機能はツール全体を失敗させず、`supported=false`と警告を返す。

## 6. `network_discover`

nmapを固定引数で起動し、`-oX -`のXMLを構造化JSONへ変換する。任意コマンド文字列は受け付けない。

```text
host_discovery  -sn
port_scan       TCP/UDPポート確認
service_scan    -sV
os_scan         -O（権限・対象環境に注意）
```

対象CIDR、最大対象数、ポート数、実行時間を制限し、既定のタイミングは`T2`または`T3`とする。`-T4`以上、UDP全ポート、任意NSEスクリプトは初期設定で禁止する。nmap不在時は、定義された範囲でTCP connect等へフォールバックする。

出力にはIP、ホスト名、状態、ポート、プロトコル、状態、サービス、バージョンを含める。

## 7. `packet_probe`

任意パケット送信の前段となる限定プローブを提供する。

```text
icmp_echo
arp_request
tcp_syn_probe
udp_probe
dns_query
```

`dry_run=true`を既定値とし、対象数、送信数、UDP送信間隔を制限する。ブロードキャスト・マルチキャストは別権限とする。

TCPプローブの状態は`open`、`closed`、`filtered`、`timeout`、`unknown`に正規化する。低権限で可能なTCP connectを優先し、Raw socket等が必要な場合だけ`PRIVILEGE_REQUIRED`を返す。

`packet_probe`は操作を限定して応答を解釈し、`packet_send`は明示的な送信を行う点で区別する。

## 8. `packet_send`

ネットワークへ影響するWRITE操作として独立管理する。任意のPythonコードやScapy式を実行する機能は提供しない。

対応段階は、dry-runのみ、ICMP/UDP/TCPの限定送信、構造化レイヤー指定、特殊プロトコルの個別追加の順とする。必須制御は以下のとおり。

- `dry_run=true`を既定値にする
- 許可対象IP/CIDRを検証する
- 最大送信数、最小送信間隔、ペイロードサイズを制限する
- ブロードキャスト、マルチキャスト、Raw IPを別扱いにする
- 送信前にパケット概要を返す
- 送信結果を監査ログへ記録する

## 9. `pcap_analyze`

`dpkt`を中心にpcapを逐次処理し、必要に応じてScapyで抽出する。基本操作は以下のとおり。

```text
summary       全体概要
packets       パケット一覧
flows         フロー集計
statistics    サイズ・時間・プロトコル統計
extract       条件一致パケットを別pcapへ抽出
detect        問題通信候補を検出
impact        通信影響スコアを算出
```

IP/CIDR、プロトコル、ポート、サイズ、時間、TCPフラグ等のフィルターに対応し、`limit`、ファイルサイズ、出力先を制限する。入力と出力が同一の場合、既存ファイル上書き、パストラバーサル、破損pcap、未知リンクタイプを拒否する。

TCPペイロードの完全な再構成は担当せず、必要な詳細解析は`protocol_inspect`へ渡す。TCP再送はNICオフロード、欠落、重複の影響があるため、再送候補として扱う。pcap単体から他端末のプロセス名は取得しない。

### 検出

検出は攻撃断定ではなく、ルール、証拠、スコア、confidence、recommendationを返す。カテゴリ例は`port_scan`、`host_scan`、`connection_burst`、`beaconing`、`suspicious_dns`、`large_transfer`、`cleartext_protocol`、`repeated_failure`、`unusual_port`、`long_lived_connection`、`broadcast_anomaly`等とする。

通信分類は`normal`、`review`、`suspicious`、`unknown`とし、`suspicious`は人間による確認が必要な状態を表す。impact scoreも攻撃判定ではなく調査優先順位付けに用いる。

## 10. `protocol_inspect`

`tshark`または任意の`PyShark`で詳細プロトコル解析を行う。単純な抽出は`tshark`のJSON出力を利用し、Pythonオブジェクトとしての段階参照が必要な場合だけPySharkを追加する。

代表的なdisplay filterは`http.request`、`dns`、`tls.handshake`、`tcp.flags.syn == 1`、`ip.addr == 192.168.1.10`等。フィルター長、pcapサイズ、処理時間を制限し、stdout JSON、stderr、終了コードを検証する。

大量集計は`pcap_analyze`、詳細プロトコル解析は`protocol_inspect`に分担させる。

## 11. `traffic_monitor` / `threat_detect`

### Zeek (`traffic_monitor`)

インターフェースまたはpcapから`conn.log`、`dns.log`、`http.log`、`tls.log`等を生成し、Pythonで逐次読み取り、共通イベントへ正規化する。

### Suricata (`threat_detect`)

IDS/IPS、ルールベース検知、EVE JSONの処理を行う。`eve.json`をJSON Linesとして読み、アラートとフローイベントを分離する。

長時間監視ではログローテーション、保存容量、ルール更新、監視インターフェース、必要権限を管理対象とする。

## 12. `web_request` / `web_intercept`

### `web_request`

`httpx`でHTTPステータス、ヘッダー、API、TLS接続、JSONレスポンスを確認する。URLスキームは`http`/`https`に限定し、許可ドメイン、リダイレクト回数、レスポンスサイズを制限する。SSRF対策として内部アドレスへのアクセスを別ポリシーで管理し、Authorization、Cookie、APIキーをログに出さない。

### `web_intercept`

`mitmproxy`を任意依存として、HTTP/HTTPS通信の記録、テスト用リクエスト変更、APIデバッグ、モック・再送に利用する。Pythonアドオンで処理し、認証情報や機密ペイロードを監査ログへ記録しない。

## 13. 外部依存、preflight、フォールバック

Pythonパッケージは本体の自動インストール機構を使用し、ツールから直接`pip install`を実行しない。nmap、tshark、Zeek、Suricata、Wiresharkは外部実行ファイルとして`shutil.which()`等で検出し、不在時に無断インストールしない。

依存状態は`AVAILABLE`、`MISSING`、`WRONG_VERSION`、`NOT_EXECUTABLE`、`BROKEN`で表す。各ツールは実行前に依存、入力、権限、代替手段を確認するpreflightを持つ。

| 要求 | 第一候補 | 代替 |
|---|---|---|
| TCPポート確認 | asyncio/socket | Scapy |
| ICMP/ARP/SYN | Scapy | 権限不足なら実行不可 |
| 基本pcap解析 | dpkt/Scapy | tshark |
| 詳細解析 | tshark | 専用Pythonパーサーまたは基本情報 |
| サービス検出 | nmap | TCP接続 + バナー取得 |
| ローカルIF情報 | psutil | 標準socket情報 |
| Linux詳細情報 | pyroute2 | psutil基本情報 |

フォールバック時は`degraded=true`、使用バックエンド、要求バックエンド、`FALLBACK_USED`警告を返す。

## 14. 権限と人間確認

比較的低権限で可能な操作は、pcap読取、TCP connect、HTTP/API、psutil基本情報、DNS問い合わせ。Raw ICMP、TCP SYN、ARP、L2送信、ライブキャプチャ、低レベルNetlinkは特権が必要になる可能性がある。

`human_ask`は意思確認だけに使用し、OS権限を付与しない。特権処理が必要な場合は、固定された専用ヘルパーに構造化JSONだけを渡し、ヘルパー側でもPolicyを再検証する。

- `human_ask`でsudoパスワードを取得しない
- ユーザー確認なしにUAC/sudoを起動しない
- 任意コマンドや任意Pythonコードを昇格しない
- uag本体全体を無条件に昇格しない
- UACや権限確認を拒否された場合、同じ操作を無断再試行しない

## 15. LLMへ返すデータの最小化

処理はローカルで完結させ、LLMへは要約・件数・状態・証拠だけを返す。pcap本体、Raw packet、payload、HTTP本文、Cookie、Authorization、絶対パス、資格情報は既定で返さない。

詳細は段階取得とする。

```text
Level 0  件数・状態・統計
Level 1  通信相手・ポート・プロトコル
Level 2  パケットヘッダーの限定フィールド
Level 3  指定パケットのRaw/payload（明示指定必須）
```

既定の上限は`max_response_bytes=32 KiB`、`max_items=100`、`max_payload_bytes=0`、`max_raw_packets=0`とする。上限超過時は`truncated=true`と件数を返す。大きな結果はローカル成果物として保存し、LLMにはartifact ID、概要、件数、ハッシュだけを返す。

## 16. 監査ログ

```json
{
  "timestamp": "2026-01-01T12:00:00Z",
  "request_id": "req-001",
  "tool": "packet_send",
  "action": "udp",
  "target": "192.168.1.10",
  "dry_run": false,
  "result": "sent",
  "count": 1,
  "actor": "agent",
  "error_code": null
}
```

APIキー、パスワード、Cookie、Authorization、TLS秘密情報、不要なペイロードは記録しない。

## 17. 依存関係

```text
必須・共通: psutil
Python任意: scapy, dpkt, httpx, dnspython, pyroute2, pyshark, mitmproxy
外部実行ファイル: nmap, tshark, zeek, suricata
```

## 18. テスト方針

実ネットワークへの送信を単体テストで行わず、依存、権限、外部コマンド、送信処理を分離する。

- IP/CIDR/ポート、回数、サイズ、allowlistの入力検証
- Policy判定と共通レスポンスの検証
- dry-runで実送信されないこと
- nmap XML、tshark JSON、Zeek/Suricataログの変換
- pcap fixtureの逐次解析、破損・空ファイル処理
- 外部コマンド不在、タイムアウト、権限不足、フォールバック
- payload、Cookie、Authorization、絶対パスが返らないこと
- loopback限定の統合テスト
- I18Nキー・プレースホルダー検証

実ネットワークテストは明示的に許可された専用環境でのみ実行し、通常CIでは外部ネットワークへ到達させない。

## 19. 実装ステータス

### 実装済み・安定

- `pcap_analyze`: summary/statistics/flows/packets/extract/detect/impact
- `capture_analyze`: offline pcap解析、通信分類、impact、local_network相関
- TCP再送候補分類、SYN Flood判定、未許可ポート判定
- 既知サービス・ブロードキャストの除外
- SQLiteメタデータキャッシュ
- `local_network`: interfaces/connections/correlate
- Zeek/Suricata/TShark/Nmapの検出とフォールバック
- 38言語I18Nと本体の依存関係自動インストール

### 制約

- pcapだけでは他端末のプロセス名を取得できない
- TCP再送は「再送候補」として扱う
- 外部CLIは本体から無断インストールしない
- 特権昇格は操作単位で明示同意を要求する

### 今後の実装

実装予定は [`plans/network-toolkit.md`](plans/network-toolkit.md) で管理する。

## 20. 旧設計書からの統合

この文書は、以下の旧設計書を統合したものです。以後、ネットワークツール群の設計・実装状況は本書を正とします。

- `local-network-design.md`
- `network-discover-design.md`
- `network-python-library-research.md`
- `network-toolkit-design.md`
- `network-toolkit-detailed-design.md`
- `packet-probe-design.md`
- `packet-send-design.md`
- `pcap-analyze-design.md`
- `protocol-inspect-design.md`
- `traffic-monitor-design.md`
- `web-request-design.md`

統合前の資料は[履歴](archive/NETWORK_TOOLKIT_PRE_MERGE.md)に残しています。
