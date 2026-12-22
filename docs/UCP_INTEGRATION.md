# UCP (Universal Commerce Protocol) Integration Design

## 概要

uag に UCP (Universal Commerce Protocol) を統合し、LLM エージェントが商品検索・カート構築・決済・注文管理を実行できるようにする。

uag は **UCP Platform (Agent)** として動作し、ビジネス（加盟店）の `/.well-known/ucp` を発見して能力ネゴシエーションを行い、REST API 経由で商取引を実行する。事業者が REST エンドポイントを広告しない場合は MCP バインディングを使う（「MCP バインディング（クライアント側）」参照）。

対応する仕様バージョンは 2026-04-08 と 2026-08-25 の二版で、交渉もリクエストも相手が広告する版に合わせて行う（版の選択と交渉の詳細は「仕様バージョンの選択と交渉」を参照）。

```
uag (UCP Platform)
  │
  ├── LLM → ucp_* tools → UCP REST / MCP API → Business (Merchant)
  │
  └── 秘密鍵・クライアント認証で保護
```

## 用語

| 用語 | 説明 |
|------|------|
| Platform | エージェント側。ユーザーに代わって商取引を実行する（uag） |
| Business | 加盟店側。商品・カート・決済の実処理を行う |
| Capability | 提供機能。`dev.ucp.shopping.checkout` など逆ドメイン形式 |
| UCP Profile | `/.well-known/ucp` で公開される能力宣言 JSON |
| AP2 | Agent Payments Protocol - エージェント間決済プロトコル |
| Payment Mandate | 支払い委任。AP2においてagentに代わって支払いを実行する許可 |
| Verifiable Credential | 検証可能な資格情報。agentの身元を暗黙的に証明 |
| continue_url | ブラウザでのユーザー操作が必要な場合の誘導URL |
| Transport | REST / MCP / A2A / Embedded の4種。BusinessのProfileで選択 |

## モジュール構成

```
src/uagent/tools/
  ucp_shared.py               # UCP クライアント（共通処理）
  ucp_mcp.py                  # MCP バインディング（クライアント側トランスポート）
  ucp_discover_tool.py        # ビジネス探索・能力ネゴシエーション
  ucp_catalog_tool.py         # 商品検索・照会
  ucp_cart_tool.py            # カート操作
  ucp_checkout_tool.py        # 決済セッション
  ucp_order_tool.py           # 注文管理
  ucp_identity_tool.py        # アカウント連携
  ucp_ap2_tool.py             # AP2自律決済
```

## ucp_shared.py 共通処理

### 責務

- HTTP クライアント (署名・認証・Idempotency-Key 付与)
- UCP Profile (`/.well-known/ucp`) の取得・キャッシュ
- 仕様バージョンの選択（相手の版に合わせたプロファイル解決。リーフプロファイルの取得・検証を含む）
- Capability ネゴシエーション（版の完全一致で交差し、不一致のエントリは却下）
- リクエストは版選択済みプロファイルのエンドポイントへ送信
- トランスポート選択（REST 優先。REST エンドポイントが無い場合は MCP バインディングへ委譲）
- HTTP Message Signatures (RFC 9421) の生成・検証
- API Key / OAuth 2.0 Client Credentials 認証
- JWKS 公開鍵の取得・キャッシュ

### 環境変数

```
UCP_DEFAULT_KEY_FILE=        # 署名用秘密鍵（PEM形式）
UCP_DEFAULT_CLIENT_ID=       # OAuth Client ID
UCP_DEFAULT_CLIENT_SECRET=   # OAuth Client Secret
UCP_CREDENTIAL_HOSTS=        # 上の2つを送ってよい事業者のホスト（カンマ区切り、`host` または `host:port`、完全一致）。未設定ならどこにも送らない
UCP_CACHE_TTL=300            # Profile/JWKS キャッシュTTL（秒）
UCP_AP2_KEY_FILE=            # AP2用追加秘密鍵（PEM形式、別鍵推奨）
UCP_AGENT_PROFILE_URL=       # UCP-Agent ヘッダーで送る Platform Profile URL（必須。未設定時はリクエストを送らず設定エラー。事業者が取得・検証できる公開URLを指定する。MCP バインディングでは各呼び出しの meta にも載せる）
UCP_PAYMENT_CREDENTIAL_TOKEN= # checkout complete で送る支払い credential のトークン（必須。.env.sec に置き、LLM の文脈には載せない。秘密でないトークンはツール引数 payment_token でも渡せる）
```

`business_url` は会話の中で決まるため、任意のホストを指しうる。そのため `UCP_DEFAULT_CLIENT_ID` / `UCP_DEFAULT_CLIENT_SECRET` は `UCP_CREDENTIAL_HOSTS` に載せたホストへ、HTTPS（または同じPC宛て）でだけ送る。それ以外の事業者には認証なしで送り、401 / 403 で断られたときはこの設定に触れたエラーを返す。

### 仕様バージョンの選択と交渉

対応版は `SUPPORTED_PROTOCOL_VERSIONS = ("2026-04-08", "2026-08-25")` の二版。プラットフォームは版ごとに単版のプロファイルを保持する。仕様のリリーススナップショット規則により、`ucp.version` が `D` のプロファイルではすべての `dev.ucp.*` エントリが版 `D` でなければならないため、版を1つのプロファイルに混ぜることはしない。

- 版の選択: 候補は事業者の `ucp.version` と `supported_versions` のキーで、双方が対応する最新の版を選ぶ。相互に対応する版が無ければ `ucp_discover` は `version_unsupported` エラーで失敗する。
- リーフプロファイル: 選択した版が事業者の現行版より古い場合は、`supported_versions` の URI からその版のプロファイル（リーフ）を取得し、リーフの `ucp.version` が選択した版と一致することを検証する。不一致・取得失敗はエラーで止める（フェイルクローズ）。リーフの URI は事業者と同じオリジン（スキーム・ホスト・ポート）でなければならない（別ホスト・別ポート・http への格下げは採用しない。同じホストで http から https へ上がる場合だけ認める）。リーフのエンドポイントには資格情報を伴う後続の呼び出しが向かうためである。
- 交渉: 自プロファイルの `ucp.version` と版が違う `dev.ucp.*` エントリを先に却下し、名前＋版の完全一致で交差する。`extends` の親が交差に無い拡張は剪定する。第三者 capability（`com.*` 等）は `ucp.version` とは独立に版管理される。
- リクエスト経路: `ucp_request` は送信前に版選択済みプロファイルへ解決するため、各ツールのリクエストは選択した版のエンドポイントへ行く。

### MCP バインディング（クライアント側）

- 選択: `ucp_request` は版選択済みプロファイルで REST エンドポイントを先に探し、広告が無い場合に限り MCP エンドポイントを使う。どちらも無ければ従来どおりエラーで止める。Shopify の実店舗のように MCP のみを広告する事業者へ届くのはこの経路。
- クライアント: `ucp_mcp.py` は同期の最小 streamable-HTTP JSON-RPC クライアント。既存の MCP クライアント（`tools/mcp/client.py`）は非同期専用で、呼び出しごとに UCP のメタ情報を差し込めないため流用していない。initialize ハンドシェイク（未対応の事業者では tools/call を直接試す）、セッション ID と交渉済みプロトコル版ヘッダーの転送、JSON / SSE 応答（SSE は応答が揃った時点で返す）に対応する。
- 操作マッピング: REST のメソッド＋パスを仕様の MCP ツール名へ写す（`search_catalog` / `lookup_catalog` / `create_cart` / `get_cart` / `update_cart` / `create_checkout` / `get_checkout` / `update_checkout` / `complete_checkout` / `get_order`）。identity-link 系にはマッピングが無く、MCP のみの事業者に対しては明示エラーで止める。
- メタ情報: すべての tools/call で、引数の `meta` に `ucp-agent.profile`（`UCP_AGENT_PROFILE_URL`。未設定時は送信せず設定エラー）を載せる。REST で `Idempotency-Key` を送る操作には、対応物として `idempotency-key` も載せる。認証ヘッダー（OAuth 2.0 / API Key）は REST と共通のものを送る。
- ペイロード: 操作の引数は capability のコンテナ（`catalog` / `cart` / `checkout`）に包み、リソースの id はトップレベルの引数に分離する（包んだ側には id を含めない）。`gid://shopify/...` のようにスラッシュを含む id もそのまま扱える。
- 応答: `structuredContent` を優先し、無ければ text コンテンツの JSON を読む。エラーは `messages` の severity で REST と同じ型付きエラーに分類する。MCP の `isError` が無くても、`ucp.status` が `"error"` の封筒は成功ではなくエラーとして扱う。

### インターフェース

```python
# ucp_shared.py のモジュール関数群（各 ucp_* ツールはこの上に実装する）
discover_business(business_url) -> dict            # /.well-known/ucp の取得
resolve_business_profile(business_url, profile)    # 版選択済みプロファイルへ解決
negotiate_capabilities(business_profile) -> dict   # 版の完全一致で交渉
ucp_request(business_url, path, method="POST", body=None, profile=None)
# 署名・認証は ucp_request の内部で自動付与。REST / MCP の振り分けもここで行う

# AP2: 仕様の dev.ucp.common.payment.ap2_mandate には未対応。
# ucp_ap2 ツールが扱う mandate とトークンは UAG 独自のもの
# （ucp_shared.py の ap2_* 関数群）で、checkout の complete には使わない
```

## ツール詳細

### ucp_discover

ビジネスの UCP 対応状況と能力一覧を取得する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_discover` |
| 入力 | `business_url` (str) |
| 出力 | 対応トランスポート一覧、サポートケイパビリティ一覧、選択された仕様バージョン（`ucp_version`）と事業者が広告する版一覧（`supported_versions`）、交渉結果、認証方式 |
| 内部動作 | `GET {business_url}/.well-known/ucp` → Profile解析 |
| 対応UCP | Discovery, Governance, and Negotiation |
| 備考 | 相互に対応する仕様バージョンが無い場合は `version_unsupported` エラーで失敗する |

### ucp_search_catalog

商品カタログを検索する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_catalog` (mode='search') |
| 入力 | `business_url`, `query`, `currency`(opt), `context`(opt) |
| 出力 | 商品一覧（タイトル・価格・通貨・説明・画像URL） |
| 内部動作 | `POST {endpoint}/catalog/search` |
| 対応UCP | `dev.ucp.shopping.catalog.search` |

### ucp_lookup_catalog

商品 ID で詳細情報を取得する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_catalog` (mode='lookup') |
| 入力 | `business_url`, `item_ids` (list[str]) |
| 出力 | 商品詳細（価格・在庫・バリエーション・配送情報） |
| 内部動作 | `POST {endpoint}/catalog/lookup` |
| 対応UCP | `dev.ucp.shopping.catalog.lookup` |

### ucp_create_cart

カートを作成する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_cart` (mode='create') |
| 入力 | `business_url`, `line_items`, `currency`, `context`(opt) |
| 出力 | カートID、見積もり合計、メッセージ |
| 内部動作 | `POST {endpoint}/carts` |
| 対応UCP | `dev.ucp.shopping.cart` |

### ucp_get_cart

カートの状態を取得する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_cart` (mode='get') |
| 入力 | `business_url`, `cart_id` |
| 出力 | カート内容、合計、メッセージ |
| 内部動作 | `GET {endpoint}/carts/{id}` |

### ucp_update_cart

カートの内容を更新する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_cart` (mode='update') |
| 入力 | `business_url`, `cart_id`, `line_items` |
| 出力 | 更新後のカート |
| 内部動作 | `PUT {endpoint}/carts/{id}` |
| 備考 | 更新 body の形は交渉した版で異なる。2026-04-08 では body の `id` が必須（パスと併せて送る）。2026-08-25 では `id` を送らない。また GET 応答のサーバー生成フィールド（`policies` / `links` を含む）は両版とも PUT で再送しない |

### ucp_create_checkout

チェックアウトセッションを作成する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_checkout` (mode='create') |
| 入力 | `business_url`, `cart_id`(opt), `line_items`(opt), `buyer`(opt), `context`(opt) |
| 出力 | checkout_id, status, payment_handlers, continue_url, totals |
| 内部動作 | `POST {endpoint}/checkout-sessions` |
| 対応UCP | `dev.ucp.shopping.checkout` |

### ucp_get_checkout

チェックアウトの状態を取得する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_checkout` (mode='get') |
| 入力 | `business_url`, `checkout_id` |
| 出力 | ステータス（incomplete / ready_for_complete / completed / canceled）、メッセージ |
| 内部動作 | `GET {endpoint}/checkout-sessions/{id}` |

### ucp_update_checkout

チェックアウト情報を更新する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_checkout` (mode='update') |
| 入力 | `business_url`, `checkout_id`, 更新フィールド, `selected_option_id`(opt) |
| 出力 | 更新後のチェックアウト |
| 内部動作 | `PUT {endpoint}/checkout-sessions/{id}` |
| 備考 | `selected_option_id` は配送オプションの選択（例: 'std-ship'）。チェックアウトの fulfillment グループ（`methods[].groups[]` と `available_methods[].groups[]`）が提示する options の中から選び、そのグループの `selected_option_id` として記録する。宛先・行参照・buyer・payment instruments は保持される。提示されていないオプションを指定した場合は PUT を送らずエラーで止める |

### ucp_complete_checkout

チェックアウトを完了し注文を確定する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_checkout` (mode='complete') |
| 入力 | `business_url`, `checkout_id`, `payment_handler_id`, `payment_token`(opt), `payment_type`(opt, 既定 'card') |
| 出力 | 注文ID、ステータス（completed / requires_escalation）、continue_url |
| 内部動作 | `POST {endpoint}/checkout-sessions/{id}/complete` |
| 備考 | 仕様どおり body は `payment: {instruments: [...]}` を必須とする（両版共通）。instrument の `id` はプラットフォームが採番し、`handler_id` は事業者プロフィールの payment_handlers から引数で選ぶ。credential のトークンは引数 `payment_token`（秘密でないトークン専用）か環境変数 `UCP_PAYMENT_CREDENTIAL_TOKEN` から読む。handler かトークンが欠ける場合はリクエストを送らず設定エラーで止める。旧来の独自フィールド `ap2_token` は廃止した（仕様の AP2 checkout_mandate 対応は別件で未対応）。事業者が buyer input を要求した場合は continue_url でユーザー誘導になる |

### ucp_get_order

注文詳細を取得する。仕様（両版とも）に注文一覧の操作は無いため、
ucp_order は取得専用。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_order` |
| 入力 | `business_url`, `order_id` |
| 出力 | 注文詳細（ステータス・配送状況・決済情報） |
| 内部動作 | `GET {endpoint}/orders/{id}` |
| 対応UCP | `dev.ucp.shopping.order` |

### ucp_identity_link

アカウント連携のための認証URLを生成する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_identity` (mode='link') |
| 入力 | `business_url`, `redirect_uri` |
| 出力 | authorization_url（ブラウザで開くURL） |
| 内部動作 | OAuth 2.0 Authorization Code flow |
| 対応UCP | 仕様の `dev.ucp.common.identity_linking` には未対応（備考参照） |
| 備考 | 本ツールは事業者の `identity-link` エンドポイントを呼ぶ簡易実装で、能力ネゴシエーションの対象には含まれない。仕様どおりの identity_linking は、検証できる連携先が現れた時点で別件として対応する |

### ucp_identity_status

アカウント連携の状態を確認する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_identity` (mode='status') |
| 入力 | `business_url`, `link_id` |
| 出力 | 連携状態（linked / expired / pending） |
| 内部動作 | `POST {endpoint}/identity-link-status` |

### ucp_ap2_mandate_create

AP2支払いマンデートを作成する（自律決済の事前承認）。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_ap2` (mode='mandate_create') |
| 入力 | `business_url`, `merchant_name`, `max_amount`, `currency` |
| 出力 | mandate_id, signed_jwt, authorization_url |
| 内部動作 | RSA署名付き JWT 生成、Trusted Surface での承認待ち |
| 対応 | AP2 over UCP (Scenario C) |

### ucp_ap2_mandate_list

発行済みの Payment Mandate 一覧を取得する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_ap2` (mode='mandate_list') |
| 入力 | なし |
| 出力 | Mandate一覧（有効期限・金額上限・プロバイダ） |

### ucp_ap2_execute

AP2 決済トークンを実行する（自律決済）。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_ap2` (mode='execute') |
| 入力 | `mandate_id`, `checkout_id`, `amount`, `currency` |
| 出力 | signed_token（UAG 独自の mandate 実行トークン。ucp_checkout の complete では使用しない） |

### ucp_ap2_verify

AP2決済トークンを検証する。

| 項目 | 値 |
|------|-----|
| tool_name | `ucp_ap2` (mode='verify') |
| 入力 | `ap2_token` |
| 出力 | デコードされたペイロード（vct, token_id, amount等） |

## データフロー例

### ケースA: continue_url 経由（ユーザー操作）

```
User: 「このスニーカー買って」
  ↓
LLM: ucp_discover("https://example.shop")
  → Profile取得（supports: dev.ucp.shopping.catalog.search, dev.ucp.shopping.cart, dev.ucp.shopping.checkout）
  ↓
LLM: ucp_search_catalog("https://example.shop", query="スニーカー")
  → 商品一覧
  ↓
LLM: ucp_create_cart("https://example.shop", line_items=[{item_id: "xxx", qty: 1}])
  → cart_id: "cart_123"
  ↓
LLM: ucp_create_checkout("https://example.shop", cart_id="cart_123")
  → status: "ready_for_complete", totals: ¥12,800
  ↓
LLM: "合計¥12,800です。購入を完了しますか？"
User: 「はい」
  ↓
LLM: ucp_complete_checkout("https://example.shop", checkout_id="chk_456", payment_handler_id="...")
  → status: "completed", order_id: "ord_789"
  ↓
LLM: 「注文完了しました。注文番号は ord_789 です」
```

※ credential トークンは環境変数 `UCP_PAYMENT_CREDENTIAL_TOKEN` から読むため、
LLM の文脈には載らない。事業者が決済にブラウザでの確認を要求した場合は
status: "requires_escalation" と continue_url が返るので、その URL を
ユーザーに開いてもらう。

### ケースB: AP2 自律決済

仕様の AP2（現行仕様での capability 名は `dev.ucp.common.payment.ap2_mandate`）
には未対応で、能力ネゴシエーションの対象にも含まれない。必要になったら
作る扱いとする。旧来 ucp_ap2 の独自トークンを
checkout complete の `ap2_token` フィールドで送る連携は廃止した。
ucp_ap2 ツール自体は UAG 独自の mandate 管理として残るが、
complete の支払いには使わない。

### ケースC: 認証ユーザー（アカウント連携済み）

```
User: 「前回買ったスニーカーをもう一度注文して」
  ↓
LLM: ucp_identity_status → linked (access_token有効)
  ↓
LLM: ucp_order（前回の注文IDを指定）→ 前回注文を特定
  ↓
LLM: ucp_create_checkout（同一商品で再注文）
  → 住所・支払い方法が既に紐付いている
  → status: "ready_for_complete"
  ↓
LLM: ucp_complete_checkout → completed
```

## セキュリティ

### 認証方式（Business が選択）

| 方式 | 説明 | 実装 |
|------|------|------|
| API Key `x-api-key` | 固定キー | ヘッダに付与 |
| OAuth 2.0 Client Credentials | クライアント認証 | Bearer Token 取得+更新 |
| HTTP Message Signatures | RFC 9421 署名 | 秘密鍵でリクエスト署名 |

### AP2 セキュリティ

- AP2 は Platform（uag）と Payment Credential Provider の間で直接の暗号的証明を行う
- Payment Mandate には有効期限・金額上限・対象加盟店が含まれる
- Verifiable Credential により agent の身元を検証可能
- uag は決済情報（クレジットカード番号等）を保持・処理しない
- PCI DSS スコープ外

## テスト環境

### UCP Playground（ブラウザ上でフロー体験）

https://ucp.dev/2026-04-08/specification/playground/

8ステップのインタラクティブデモ。実際のAPIリクエストは発生せず、ブラウザ内でペイロードのシミュレーションとスキーマバリデーションを行う。開発初期の理解用。

### GitHub Samples（Python リファレンス実装）

https://github.com/Universal-Commerce-Protocol/samples

`rest/python/server/` に UCP Business（加盟店）のPython実装サンプルあり。シミュレーションエンドポイントを含むため、ローカルで起動してuagのUCP Clientと結合テストが可能。

```
# サンプルサーバーの起動
git clone https://github.com/Universal-Commerce-Protocol/samples.git
cd samples/rest/python/server
pip install -r requirements.txt
python main.py
# → http://localhost:8080 で待受
# → /.well-known/ucp でProfile公開
```

### Google Merchant Center Sandbox

https://developers.google.com/merchant/ucp/

Google Merchant Center 上のUCP統合をSandbox環境でテスト可能。Google Pay 等の決済ハンドラーの検証に使えるが、Merchant Center アカウントが必要。

### ucp-demo

https://github.com/hemanth/ucp-demo

UCPのインタラクティブデモ。フロントエンド中心だが、APIの動作イメージを掴むのに有用。

### モックサーバー（uag内蔵）

`tests/ucp_mock_server.py` にモックサーバーを含む。事業者は4種類ある。

```
python tests/ucp_mock_server.py
# http://localhost:8080/.well-known/ucp
```

- `app`（2026-04-08）: カタログ・カート・チェックアウト（continue_url + 支払い）・注文・ID連携・AP2マンデート認証を模擬。単体起動時はこれが立ち上がる
- `aug_app`（2026-08-25）: カタログ・カート・チェックアウト・注文を模擬。cart 更新の形の違い（`id` を送ると 422、`policies` / `links` の再送も 422）を検証する
- `dual_app`: 版フォールバックの検証用。ルートは未対応の新版を広告し、`supported_versions` で 2026-04-08 のリーフを指す
- `mcp_app`（2026-08-25、MCP のみ）: プロファイルは MCP トランスポートだけを広告し、買い物操作を `/mcp` の MCP ツールとして受ける。各呼び出しの `meta` にある `ucp-agent.profile` を必須とし、包んだオブジェクトに `id` が含まれていたらエラーにする。ストア（カート・チェックアウト・注文）は REST 側と共有する

### 結合確認の状況

- 2026-04-08: 公式サンプル（GitHub Samples の Python 実装）との相互運用を確認済み（#758。discover → catalog → cart → checkout の complete → order 取得）。
- 2026-08-25: モックサーバー（`aug_app` / `dual_app`）に対するテストで担保している。実在の Aug 実装（第三者の Java サンプルストアフロント等）との相互運用は未確認。
- MCP バインディング: モックサーバー（`mcp_app`）に対する全フローのテストで担保している。実在の MCP のみの事業者（Shopify の実店舗）に対しては、匿名での発見とカタログ検索を実地で確認した。ただし購入フロー全体の成功応答の読み切りは未確認（開発 VM のネットワーク制限で、実装側の接続が実店舗まで完走しなかったため）。

## その他考慮事項

### Transport の選択

Business の Profile に複数 Transport が定義されている場合、uag は REST を優先し、REST エンドポイントが無いサービスでは MCP バインディングを使う。

1. REST（最もシンプル、優先）
1. MCP（REST が無い場合のみ。専用クライアント `ucp_mcp.py` 経由）
1. A2A（未対応）
1. Embedded（埋め込みUI、エージェントには非対応）

### エラーハンドリング

UCP のエラーは `messages[]` 配列と `severity` フィールドで表現される。

| severity | uagの動作 |
|----------|-----------|
| `recoverable` | 自動で入力修正してリトライ |
| `requires_buyer_input` | ユーザーにcontinue_urlを提示 |
| `requires_buyer_review` | continue_urlを提示して承認待ち |
| `unrecoverable` | エラーとしてLLMに報告、新規セッション推奨 |

### Idempotency

チェックアウト完了などの冪等性が重要な操作には `Idempotency-Key` ヘッダを付与する。uagはリクエストごとにUUID v4を生成し、リトライ時も同じキーを使い回す。

### レート制限

Business 側のレート制限（429 Too Many Requests）が発生した場合、`Retry-After` ヘッダに従ってバックオフする。uag標準のリトライ機構（`_pip_auto` 相当）を流用。

### スコープの3段階

| レベル | 認証 | 用途 |
|--------|------|------|
| Public | なし | カタログ参照のみ |
| Agent-authenticated | Client ID/Secret | ゲスト購入、カート作成 |
| User-authenticated | + OAuth 2.0 token | 住所連携、過去注文参照 |

## 既知の問題点

### 解決済み

| # | 問題 | 対応 | 状態 |
|---|------|------|------|
| 1 | **AP2マンデートストアがインメモリ**：ツールリロードや再起動で消失 | `~/.uag/ucp_mandates.json` にファイル永続化。アトミック書き込み対応 | ✅ 解決 |
| 7 | **期限切れマンデートの自動削除なし** | 読み込み時に `_delete_expired_mandates()` で自動パージ | ✅ 解決 |
| 8 | **モックサーバーのデッドコード** | 無害のため温存 | ✅ 確認済み |

### 未解決（設計上の制約）

| # | 問題 | 影響 | 優先度 | 対応案 |
|---|------|------|--------|--------|
| 2 | **UCP Clientの認証情報が環境変数依存**：`UCP_DEFAULT_CLIENT_ID` / `UCP_DEFAULT_CLIENT_SECRET` は、`UCP_CREDENTIAL_HOSTS` に載せた全ビジネスで共有 | マルチテナント不可 | 中 | ツールパラメータで認証情報をオーバーライド可能にする |
| 3 | **HTTP Message Signatures (RFC 9421) 未実装**：OAuth 2.0とAPI Keyのみ対応 | 一部Businessで認証エラー可能性 | 中 | `_request()` に署名生成ロジックを追加 |
| 4 | **SD-JWT（Selective Disclosure JWT）未対応**：AP2仕様の属性選択的開示が未実装 | プライバシー保護機能不足（AP2 v0.2では任意実装） | 低 | `sd-jwt` ライブラリ導入 |
| 5 | **A2A Transport未対応**：UCP over A2A（他エージェント経由購入）が不可 | ユースケース制限 | 低 | 今後の拡張候補 |

### 軽微な未対応

| # | 問題 | 備考 |
|---|------|------|
| 6 | **capability version の表示がリスト先頭依存**：交渉（`negotiate_capabilities`）は版一致で正規化済みだが、`ucp_discover` の表示用バージョン取得は `capabilities[cap_name][0]` のまま | 表示のみに影響。低優先度 |
| 9 | **fmt パラメータ未対応**：既存ツール（echonet\_\*）には `fmt=json|text` があるがUCPツールはJSON固定 | LLM用ならJSON固定で十分 |

### 現時点での制約・リスク

- UCP は 2026年公開の新しいプロトコル。批准済み仕様は 2026-04-08 と 2026-08-25 の二版あり、事業者ごとに採用版が分かれている。対応Business（加盟店）がまだ少ない
- AP2 対応決済プロバイダも限定的。当面は continue_url 経由が主フローになる
- サンプルサーバー（GitHub）は開発初期。すべてのケイパビリティをカバーしていない可能性がある
- 仕様が確定したものの、バージョン更新に伴う破壊的変更のリスクがある

## ロードマップ

### Phase 1 - Core (v0.6.0) ✅ 完了

目標: カタログ検索・カート構築・チェックアウト作成までの基本フロー

- [x] `ucp_shared.py` - 共通処理（探索・認証・署名・リクエスト）
- [x] `ucp_discover_tool.py`
- [x] `ucp_catalog_tool.py`（search + lookup）
- [x] `ucp_cart_tool.py`（create + get + update）
- [x] `ucp_checkout_tool.py`（create + get + update）
- [x] テスト（モックサーバーとの疎通確認）

### Phase 2 - Continue URL Checkout (v0.6.1) ✅ 完了

目標: continue_url 経由の決済完了フロー（Scenario A/B）

- [x] `ucp_checkout_tool.py` complete モード（continue_url 返却対応）
- [x] continue_url のユーザー提示（ブラウザで開くよう促す）
- [x] Idempotency-Key 再送防止
- [x] チェックアウトステータス監視（poll モード）
- [ ] Google Merchant Center Sandbox との結合テスト（外部依存のため未実施）

### Phase 3 - AP2 Autonomous Payment (v0.6.2) ⚠️ 部分対応（仕様AP2は未対応）

目標: AP2 を使った完全自律エージェント決済（Scenario C）

- [x] `ucp_ap2_tool.py`（mandate_create / mandate_list / execute / verify）
- [x] AP2 Token Execution（RSA署名JWT、UAG独自トークン）
- [x] Payment Mandate 管理（作成・一覧・期限チェック）
- [ ] AP2 Token の `complete_checkout` への受け渡し（廃止済み。仕様AP2の mandate 連携は未対応）
- [x] テスト（モックサーバー -> 全フロー確認）

### Phase 4 - Orders & Identity (v0.6.3) ✅ 完了

目標: 注文管理・アカウント連携

- [x] `ucp_order_tool.py`（get のみ。仕様に一覧取得は無い）
- [x] `ucp_identity_tool.py`（link + status。簡易実装で、仕様の identity_linking は未対応）
- [x] OAuth 2.0 Authorization Code flow（モック）
- [ ] アクセストークン管理（リフレッシュ・失効）は未実装

### Phase 5 - MCP Transport (v0.7.0) ✅ 完了

目標: REST に加えて MCP トランスポート対応

- [x] MCP transport 対応（`resolve_mcp_endpoint()` 追加）
- [x] MCPサーバーツール（`ucp_mcp_server_tool.py`）：start/stop/status
- [x] MCPサーバー本体（`ucp_mcp_server_main.py`）：UCP REST を MCP tools として公開
- [x] `ucp_discover` が MCP エンドポイントを表示
- [x] 複数トランスポートの自動選択（REST > MCP > A2A > Embedded）

### Phase 6 - Extensions (v0.8.0) ✅ 完了

目標: カスタムケイパビリティ・コミュニティ拡張

- [x] ベンダー独自 capability（`com.vendor.*`）のサポート（extensions パラメータ）
- [x] 拡張スキーマの動的解決（`resolve_schema()` 追加）
- [x] Fulfillment 拡張のサポート（checkout 作成時の配送先・買い手情報）
- [x] サンプル実装の完成度向上（モックサーバーの商品を15種類に拡充、カテゴリ分類）
