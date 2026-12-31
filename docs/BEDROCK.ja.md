# Amazon Bedrock 設定ガイド

UAG を Amazon Bedrock で動かすための手順書です。経路の選び方、認証とリージョンの決まり方、困ったときの確認先をまとめました。環境変数の一覧は [ENVIRONMENT.ja.md](ENVIRONMENT.ja.md) の Bedrock の節にもあります（[English](BEDROCK.md)）。

設定は環境変数で渡します。ふつうは作業フォルダの `.env` ファイルか、暗号化された設定置き場 `.env.sec` に入れます（ENVIRONMENT.ja.md の envsec の節を見てください）。ふつうの環境変数でも構いません。

## 3つの経路

`UAGENT_PROVIDER=bedrock` には3つの経路があり、`UAGENT_BEDROCK_API` で選びます。

| 値 | 経路 | 接続先 |
| --- | --- | --- |
| 未設定、`converse` | Converse API（既定） | boto3 経由で AWS Bedrock |
| `messages`、`anthropic`、`anthropic_messages` | InvokeModel の Messages 経路 | AnthropicBedrock SDK 経由で Bedrock の Claude モデル |
| `gateway`、`responses`、`openai`、`chat`、`chat_completions` | OpenAI 互換ゲートウェイ経路 | OpenAI 互換のエンドポイント（Bedrock の手前に置いたプロキシやゲートウェイ） |

知らない値を入れると Converse 経路になり、起動時にその値を名指しした警告が出ます。

多くの場合は既定の Converse 経路で足ります。Claude モデルでサーバー側のツール検索を使いたいときは Messages 経路を選んでください（Converse API にはありません）。Bedrock への接続が OpenAI 互換のプロキシやゲートウェイ経由なら、ゲートウェイ経路を選びます。

経路ごとに必要な SDK は、初回利用時に自動で入ります。Converse 経路は boto3、Messages 経路は `anthropic[bedrock]`、ゲートウェイ経路は OpenAI クライアントです。

## クイックスタート: Bedrock API キー

一番短い手順です。Bedrock API キーは AWS コンソールで発行する Bearer トークンで、AWS のアクセスキーは要りません。

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_API_KEY=<Bedrock API キー>
set UAGENT_BEDROCK_REGION=us-west-2
```

（POSIX シェルでは `set` の代わりに `export` を使ってください。）

`UAGENT_BEDROCK_DEPNAME` は未設定でも構いません。既定のモデルは `global.openai.gpt-6-luna` です。別のモデルを使うときだけ設定します。

```
set UAGENT_BEDROCK_DEPNAME=us.anthropic.claude-sonnet-4-20250514
```

`AWS_BEARER_TOKEN_BEDROCK` を自分で設定する必要はありません。UAG はキーを自分の boto3 セッションだけに渡します。Converse 経路では、AWS の資格情報がほかにあってもキーが優先されます。

## クイックスタート: AWS の資格情報チェーン

`UAGENT_BEDROCK_API_KEY` が無い場合、Converse 経路と Messages 経路は AWS の標準の資格情報チェーンで署名します。環境変数（`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`）、共有の設定ファイルと資格情報ファイル（`~/.aws/config`、`~/.aws/credentials`）、`UAGENT_BEDROCK_PROFILE` / `AWS_PROFILE` / `AWS_DEFAULT_PROFILE` で指定したプロファイル、SSO のセッション、インスタンスやタスクのロールが対象です。`aws configure` で設定しておけば、UAG は同じファイルを読みます。

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_REGION=us-west-2
```

起動時に必要なのは、リージョンがどこかで決まることだけです。どこにも無ければ、起動時に `UAGENT_BEDROCK_REGION` が不足として報告されます。

## クイックスタート: Messages 経路

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_API=messages
set UAGENT_BEDROCK_DEPNAME=us.anthropic.claude-sonnet-4-20250514
set UAGENT_BEDROCK_REGION=us-west-2
```

認証は Converse 経路と同じです。Bedrock API キーを設定してあれば SDK に渡されて Bearer トークンとして送られ、無ければ AWS の資格情報チェーンで署名します。`UAGENT_BEDROCK_BASE_URL` はこの経路では使いません。

## クイックスタート: ゲートウェイ経路

ゲートウェイ経路では、エンドポイントとキーの両方が必須です。

```
set UAGENT_PROVIDER=bedrock
set UAGENT_BEDROCK_API=gateway
set UAGENT_BEDROCK_BASE_URL=https://<gateway>/v1
set UAGENT_BEDROCK_API_KEY=<ゲートウェイの API キー>
```

AWS のリージョンも資格情報も関係しません。UAG はそのキーでエンドポイントへ HTTPS で送ります。ベース URL が AWS 自身の bedrock-runtime ホストを指す場合、ホストだけの指定には `/openai/v1` のパスが自動で付き、AWS のドキュメントからコピーしたリクエスト URL はベースの形に直ります。パスを明示したベース URL はそのまま使われ、それ以外のホスト（プロキシや他社のゲートウェイ）は手を加えずに渡ります。

## セットアップ

`uag setup` と `uag setup --cli` で3つの経路をすべて設定できます。経路の欄が `UAGENT_BEDROCK_API` になります。空欄の場合は、ベース URL があれば `gateway`、無ければ `converse` を書き込みます。ゲートウェイ経路ではベース URL と API キーが必須です。ほかの経路では、AWS の設定からリージョンが決まる場合を除いてリージョンが必須です。

## リージョン

Converse 経路と Messages 経路では、リージョンは次の順で決まります。

1. `UAGENT_BEDROCK_REGION`
2. `AWS_REGION`
3. `AWS_DEFAULT_REGION`
4. 有効な AWS プロファイルのリージョン（boto3 が入っていれば boto3 経由、無ければ共有の AWS 設定ファイルと資格情報ファイルを直接読む）

ゲートウェイ経路ではリージョンは使いません。

## エンドポイントの上書き

`UAGENT_BEDROCK_BASE_URL` の意味は経路ごとに違います。

- **Converse**: bedrock-runtime のエンドポイントになります。VPC エンドポイントやプロキシ向けです。ホストだけの指定で構いません。AWS コンソールからコピーしたリクエスト URL（末尾が `/model/<id>/converse-stream` のような形）も自動でエンドポイントの形に直ります。末尾の `/openai/v1` も取り除かれます。
- **Messages**: 使いません。
- **ゲートウェイ**: OpenAI クライアントのベース URL です。上記のゲートウェイのクイックスタートのとおりに直ります。

## 起動時の表示

Bedrock プロバイダでは、起動バナーに経路と使っている認証が出ます。最初のリクエストの前に両方を確認できます。

```
[INFO] LLM API mode = Bedrock Converse
[INFO] base_url = (not set)
[INFO] auth = API key (Bearer)
```

モードの行は、Messages 経路では `Bedrock Messages API (InvokeModel)` になります。認証の行は、API キーが無ければ `AWS credential chain (SigV4)` になります。ゲートウェイ経路では、認証の行はキーを設定したときだけ出ます。

## プロンプトキャッシュ（Converse 経路）

Converse 経路ではプロンプトキャッシュが既定で有効です。UAG はシステム文とツール定義の後ろ、それと会話の末尾にキャッシュポイントを置きます。安定したキャッシュポイントの TTL は既定で1時間です。`UAGENT_BEDROCK_CACHE_TTL=5m` とすると Bedrock の既定の5分になります。`UAGENT_BEDROCK_PROMPT_CACHE=off`（`0`、`false`、`no` でも可）で無効にできます。

モデルの llmcapa カタログにプロンプトキャッシュの記録がある場合は、その記録が優先されます。この経路で明示のキャッシュポイントが使えないと記録されたモデルにはキャッシュポイントを送りません（自動キャッシュは働きます）。TTL の許される値があれば、送る値はその範囲に収めます。記録が無いモデルでは、エラーから学びます。1時間の TTL が断られたら既定の TTL で送り直し、キャッシュポイント自体が断られたら付けずに送り直します。学んだ結果はプロセスの間だけモデルごとに覚えるので、次の周回からは断られるリクエストを先に送ることはありません。再起動すると学び直します。

## ツール検索

- **Converse 経路**: Converse API にはサーバー側のツール検索が無いので、ツールは選ばれたスキーマの組で送ります。これを変える設定はありません。サーバー側のツール検索が要るときは Messages 経路を使ってください。
- **Messages 経路**: モデルの llmcapa の記録に Messages API での対応が書かれている場合に、サーバー側のツール検索を使います。`UAGENT_BEDROCK_TOOL_SEARCH` で検索の種類を選べます。`bm25` か `regex` です（未設定なら記録側の既定が優先され、bm25 が先に選ばれます）。`off`（`0`、`false`、`no`、`legacy`、`old` でも可）で無効になります。未設定の場合は、共通の `UAGENT_GPT54_TOOL_SEARCH` が代わりに効きます。
- **ゲートウェイ経路**: Responses の面のツール検索はサーバー側ではなく、クライアント側で実行します。UAG は検索ツールを `execution="client"` で宣言し、検索を自分の側で処理します。Bedrock の Responses エンドポイントにホスト型（サーバー側）の検索はありません。要るときは Messages 経路を使ってください。UAG はすべての面で確かな根拠があるときだけ、このクライアント実行の検索を有効にします。検索モードが native であること（Messages 経路と同じスイッチ）、モデルの記録に Responses API でのツール検索の対応とクライアント実行であることが書かれていること、ベース URL が Bedrock の公式エンドポイント（`bedrock-runtime.<region>.amazonaws.com` か `bedrock-mantle.<region>.api.aws`）であることです。プロキシの後ろに公式ホストが隠れる場合は、`UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1` で公式エンドポイントであることを示してください。確かめられないものは有効になりません。

## IAM の権限

AWS ネイティブの経路は Converse API を呼びます。AWS では通常の InvokeModel のアクションとして認可されます。資格情報の持ち主（API キーのプリンシパル、または資格情報チェーンの IAM ユーザーやロール）には次が必要です。

- `bedrock:InvokeModel`（1回だけの呼び出し）
- `bedrock:InvokeModelWithResponseStream`（ストリーミングの周回）

`bedrock:Converse` というアクションは別にはありません。モデル自体も、選んだリージョンでアカウントに有効化されている必要があります（Bedrock コンソールのモデルアクセス）。これは IAM とは別の話です。

## 埋め込み

意味検索の埋め込みに、Bedrock 名義の埋め込みエンドポイントを使えます。`UAGENT_EMBEDDING_PROVIDER=bedrock` のとき、次の3つがすべて必須です。埋め込みは OpenAI 互換の HTTP で、`<ベース URL>/embeddings` へキーを Bearer トークンとして送ります。

- `UAGENT_BEDROCK_EMBEDDING_BASE_URL`
- `UAGENT_BEDROCK_EMBEDDING_API_KEY`
- `UAGENT_BEDROCK_EMBEDDING_DEPNAME`

## リアルタイム音声

リアルタイム音声は、任意パッケージ `aws_sdk_bedrock_runtime` を使って Amazon Nova Sonic につなぎます（別に入れてください。無い場合は UAG がその旨をエラーで知らせます）。資格情報は、ほかの経路と違い AWS の資格情報チェーンではなく環境変数からだけ取ります。そのため、上記のクイックスタートで設定した共有プロファイル、SSO のセッション、インスタンスやタスクのロールはここでは効きません。`AWS_ACCESS_KEY_ID` と `AWS_SECRET_ACCESS_KEY` を設定してください（一時的な資格情報の場合は `AWS_SESSION_TOKEN` も）。どちらかのキーが無ければ、`uag realtime` は起動時にその名前を表示して止まります。

- `UAGENT_BEDROCK_REALTIME_DEPNAME`（省略可、既定: `amazon.nova-sonic-v1:0`）
- `UAGENT_BEDROCK_REALTIME_VOICE`（省略可、既定: `matthew`）

- `UAGENT_BEDROCK_REALTIME_REGION`（省略可）: リアルタイム音声だけに使うリージョン。チャットのモデルを使うリージョンで Nova Sonic が使えないときに設定します。

リアルタイムのリージョンは、`UAGENT_BEDROCK_REALTIME_REGION`、`UAGENT_BEDROCK_REGION`、`AWS_REGION`、`AWS_DEFAULT_REGION`、`us-east-1` の順で決まります。

## 設定一覧

| 設定 | 経路 | 必須 | 既定 |
| --- | --- | --- | --- |
| `UAGENT_BEDROCK_API` | 全部 | いいえ | `converse` |
| `UAGENT_BEDROCK_DEPNAME` | 全部 | いいえ | `global.openai.gpt-6-luna` |
| `UAGENT_BEDROCK_API_KEY` | 全部 | ゲートウェイ経路だけ | なし |
| `UAGENT_BEDROCK_REGION` | converse、messages、リアルタイム | converse と messages では必須（どこかでリージョンが決まれば不要） | なし |
| `UAGENT_BEDROCK_PROFILE` | converse、messages（API キーが無いとき） | いいえ | AWS の既定のプロファイル |
| `UAGENT_BEDROCK_BASE_URL` | converse、gateway | ゲートウェイ経路だけ | なし |
| `UAGENT_BEDROCK_OFFICIAL_ENDPOINT` | gateway | いいえ | 無効（ホストから判定） |
| `UAGENT_BEDROCK_PROMPT_CACHE` | converse | いいえ | 有効 |
| `UAGENT_BEDROCK_CACHE_TTL` | converse | いいえ | 安定したキャッシュポイントは `1h` |
| `UAGENT_BEDROCK_TOOL_SEARCH` | messages、gateway | いいえ | モデルの記録に従う |
| `UAGENT_BEDROCK_TEMPERATURE` | converse | いいえ | 送らない（代わりに `UAGENT_TEMPERATURE` を見る） |
| `UAGENT_BEDROCK_EMBEDDING_BASE_URL` | 埋め込み | `UAGENT_EMBEDDING_PROVIDER=bedrock` のとき必須 | なし |
| `UAGENT_BEDROCK_EMBEDDING_API_KEY` | 埋め込み | 同じ条件で必須 | なし |
| `UAGENT_BEDROCK_EMBEDDING_DEPNAME` | 埋め込み | 同じ条件で必須 | なし |
| `UAGENT_BEDROCK_REALTIME_DEPNAME` | リアルタイム | いいえ | `amazon.nova-sonic-v1:0` |
| `UAGENT_BEDROCK_REALTIME_VOICE` | リアルタイム | いいえ | `matthew` |
| `UAGENT_BEDROCK_REALTIME_REGION` | リアルタイム | いいえ | `UAGENT_BEDROCK_REGION`、AWS の変数、`us-east-1` の順 |

## 困ったとき

- **起動時に `UAGENT_BEDROCK_REGION` が不足と言われる**（Converse 経路か Messages 経路）: `UAGENT_BEDROCK_REGION`、`AWS_REGION`、`AWS_DEFAULT_REGION`、有効なプロファイルのどこにもリージョンがありませんでした。どれかを設定するか、`aws configure` でプロファイルにリージョンを入れてください。
- **起動時に `UAGENT_BEDROCK_API` の知らない値だと警告が出る**: 書かれた値のどれでもなく、Converse 経路が使われます。タイプミスを確認してください。使える値は上の経路の表のとおりです。
- **認証で失敗する（AccessDenied、403、署名のエラー）**: まずバナーの `auth =` の行を見てください。UAG がどちらの資格情報を選んだかが出ています。API キーを設定してあれば、AWS の資格情報があってもキーが使われます。キーが無ければ資格情報チェーンで署名するので、チェーン自体を確認してください（例: `aws sts get-caller-identity`）。そのうえで、上の IAM の権限と、リージョンでモデルが有効化されているかを確認してください。
- **ゲートウェイ経路が起動しない**: この経路では `UAGENT_BEDROCK_BASE_URL` と `UAGENT_BEDROCK_API_KEY` の両方が必須です。
- **ゲートウェイ経路で返事が空になる**: エンドポイントのパスが原因のことが多いです。AWS の公式ホストでは、ホストだけの指定に `/openai/v1` が自動で付きます。自分のプロキシの後ろではベース URL がそのまま渡るので、プロキシが期待するパスを含めてください。
- **ツール検索が働かない**: Converse 経路では働きません（ツール検索の節を見てください）。Messages 経路とゲートウェイ経路では、カタログの記録に対応が書かれたモデルが必要です。ゲートウェイ経路では公式エンドポイントであること（または `UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1`）も要ります。
- **新しいモデルでプロンプトキャッシュのエラーが出る**: 何もしなくて構いません。UAG は断られた TTL を外すか、キャッシュポイント無しで送り直し、結果をプロセスの間覚えます。
