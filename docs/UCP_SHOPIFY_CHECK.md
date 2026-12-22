# Shopify 実店舗での UCP 読み切り確認手順

目的: UAG の `ucp_*` ツール経由で、実在の Shopify ストアの成功応答を最後まで読み切れることを実機で確認する。この VM からは接続が途中で切れて確認できなかった分。

## 前提

- **PR #813 を含む main 以降の UAG** が要る。PyPI の現行版にはまだ入っていない（0.8.33 の中身は #806 / #807 まで）。main のチェックアウトから起動するか、版を上げて出してから試す。
- **設定 `UCP_AGENT_PROFILE_URL` が必須**。未設定だと、リクエストを送る前に設定エラーで止まる（仕様どおりの動作）。テスト用には Shopify 公式のサンプルプロファイルが使える。これを `.env.sec` に入れる:
  - `UCP_AGENT_PROFILE_URL=https://shopify.dev/ucp/agent-profiles/examples/2026-08-25/valid-with-capabilities.json`
- 対象ストアの例: `https://weareallbirds.myshopify.com`（この VM から匿名で叩けることを確認済みの店舗。Shopify の店なら他でもよい）

## 手順

UAG（CLI）を起動して、順に実行する。

1. **発見と交渉**
   - `ucp_discover`、`business_url` = `https://weareallbirds.myshopify.com`
   - 成功の目安: 仕様バージョン `2026-08-25` が選ばれ、MCP のエンドポイントが解決される
2. **カタログ検索（ここが本題）**
   - `ucp_catalog`、`mode` = `search`、`business_url` は同じ、`query` に適当な語（例: `shoes`）
   - 成功の目安: 実在の商品（名前・価格）が返る。**ここまで返れば読み切り確認は達成**
3. **カートとチェックアウトの組み立て（任意）**
   - `ucp_cart` でカート作成、`ucp_checkout` でチェックアウトの組み立てまで、匿名のままでできる
4. **購入完了と注文取得は、ここでは止まるのが正常**
   - 資格情報なしだと Shopify 側が 403 で止める。仕様どおりで、失敗ではない

## 結果の見方

- 手順2で実商品が返れば確認完了。このチャットに「返った」とだけ伝えてもらえれば十分
- エラーで止まったら、エラーの文面をそのまま送ってほしい（VM 側の問題か実装の問題かを切り分ける）
