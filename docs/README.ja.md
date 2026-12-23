<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>

<h1 align="center">UAG</h1>

<p align="center">
  <strong>Universal AI Gateway</strong><br>
  あなたのAIモデル。あなたのツール。あなたの環境。
</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#クイックスタート">クイックスタート</a> ·
  <a href="#インターフェース">インターフェース</a> ·
  <a href="#安全性とデータの扱い">安全性</a> ·
  <a href="#uagでできること">できること</a> ·
  <a href="#ドキュメント">資料</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">その他の言語</a>
</p>

---

**UAGは、自分のパソコンで動く、オープンソースのAIエージェントです。** 使う言語モデルは自分で選べます。UAGはそのモデルに、ファイル、コード、ブラウザー、外部サービス、機器を扱うツールを渡します。モデルを替えても、ツールや使い方は変わりません。

- **モデルを選べる。** OpenAI、Claude、Geminiから、Ollama、llama.cpp、LM Studioで動かすローカルモデルまで、30以上のプロバイダーに対応します。
- **実際の作業ができる。** 200以上のツールを内蔵し、MCPサーバー、Agent Skills、プラグインで増やせます。
- **入口を選べる。** ターミナル、デスクトップアプリ、ブラウザー、ほかのエージェントから使えます。

UAGにモデルは付属しません。クラウドのプロバイダーのAPIキーか、手元で動くモデルが必要です。

## クイックスタート
<!-- README-SYNC:quick-start -->

**Python 3.11以上**が必要です。[PyPI](https://pypi.org/project/uag/)からインストールし、作業したいフォルダーで起動します。

```bash
python -m pip install --upgrade uag
uag
```

プロバイダーが未設定なら、`uag` がセットアップを始めます。自分で開くこともできます。

| コマンド | 開くもの |
| :--- | :--- |
| `uag setup` | 設定用の画面。設定は、既定で暗号化ファイル `.env.sec` に保存します |
| `uag setup --cli` | `uag` が初回に開く、ターミナルのウィザード。暗号化を選ばないと、APIキーは平文のまま `.env` に保存されます |

あとは、頼みたいことを入力します。

```text
> このGitリポジトリの変更点とリスクをまとめて。
> このライブラリの移行ガイドを探して、影響する手順を挙げて。
> このフォルダーのファイルを読んで、1ページのレポートを書いて。
```

`:help` でコマンドの一覧を表示し、`:exit` で終了します。応答を止めるには **F12** を押します。

**追加のパッケージは、最初に使うときに入ります。** 基本のパッケージは小さく、機能に必要なものはUAGが `pip` で追加します。事前に確認したいときは `UAGENT_AUTO_INSTALL=prompt`、止めたいときは `off` を設定します。主なものを先に入れておくこともできます。

```bash
python -m pip install "uag[core,providers,tools]"
```

Windowsの方は、仮想環境の準備から説明した[導入ガイド](QUICKSTART.md)（英語）もどうぞ。

## インターフェース
<!-- README-SYNC:interfaces -->

どれも同じエージェントで、同じツールを使います。

| インターフェース | 起動方法 | 補足 |
| :--- | :--- | :--- |
| **CLI** | `uag` | ターミナルでの作業、スクリプト、自動化 |
| **デスクトップ** | `uagg` | 専用のウィンドウ |
| **Web** | `uagw` | ブラウザーでの会話とルーム。既定ではこのパソコンからだけ使えます |
| **A2Aサーバー** | `uaga` | ほかのエージェントからUAGを呼び出せます。`UAGENT_A2A_TOKEN` が必要です |
| **VS Code** | [拡張機能ガイド](VSCODE.md) | このリポジトリからビルドします |

CLI以外は、先にプロバイダーを設定してから起動してください。デスクトップとWebには、追加のパッケージが必要です。

```bash
# デスクトップ
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[起動オプション](USAGE.ja.md)と[キー操作](KEYBOARD.ja.md)も参照してください。

## 安全性とデータの扱い
<!-- README-SYNC:safety -->

UAGは、ファイルの変更、コマンドの実行、外部サービスの呼び出しができます。仕事を任せる前に、次の既定の動作を知っておいてください。

- **ツールは、あなたの権限で動きます。** CLI、デスクトップ、このパソコンだけで使うWeb、A2Aサーバーは、**既定ではサンドボックスで隔離されません**。
- **データは、選んだモデルに送られます。** 入力した文章と、エージェントが読んだファイルの内容やツールの結果は、そのプロバイダーに届きます。ローカルモデルなら、ツールが外部サービスを呼ばない限り、パソコンの外に出ません。
- **重要な操作の前に確認できます。** ツールは `human_ask` で確認を求めます。ただし、オートパイロット中はこの確認を省きます。[必ず確認する設定](auto-pilot-absconfirm.md)にしたツールは、その間も確認します。
- **認証情報は暗号化して保存できます。** 保存先は `.env.sec` か、OSの認証情報マネージャーです。
- **OpenTelemetryによる記録は、既定で無効です。**

Webをネットワークに公開すると、MXCサンドボックスが有効になります。使えない環境では、ツールは動きません。A2Aサーバーは、既定ですべてのネットワークから接続を受け付け、サンドボックスは選んだときだけ使います。どちらも、公開する前に次の資料を読んでください。

- [リモートWebとA2Aのサンドボックスの既定値](REMOTE_MXC_DEFAULT.md)（英語）
- [OSごとのサンドボックスの対応状況](SANDBOX_MXC.md)（英語）
- [Webのサインインとルーム](WEB_IDENTITY_MEMORY.ja.md)
- [組織向けのポリシー](ENTERPRISE_POLICY.md)（英語）

## UAGでできること
<!-- README-SYNC:capabilities -->

| 分野 | 例 |
| :--- | :--- |
| **コード** | リポジトリの検索、Gitの履歴の調査、ファイルの編集、Lintとテストの実行 |
| **文書とメディア** | OfficeファイルとPDFの読み書き、画像の分析と生成、音声の文字起こし |
| **Web** | 検索、ページの取得、ブラウザーの自動操作 |
| **サービス** | クラウド、メッセージ、MCPサーバー |
| **機器** | SwitchBot、Matter、ECHONET Lite、BACnet、Modbus TCP、OPC UA |
| **音声** | リアルタイムの会話（オプション） |

### モデルとプロバイダー
<!-- README-SYNC:providers -->

`UAGENT_PROVIDER` でプロバイダーを切り替えます。ツールはそのまま使えます。

- **クラウド:** OpenAI、Claude、Gemini、Vertex AI、Azure OpenAI、Amazon Bedrock、Grok、DeepSeek、Qwen、OpenRouterなど
- **ローカル:** Ollama、llama.cpp、LM Studio、Microsoft Foundry Local、vLLM

すべての設定は[環境変数とプロバイダー](ENVIRONMENT.ja.md)にあります。

### ツール、スキル、プラグイン
<!-- README-SYNC:extensions -->

エージェントは、必要なツールを `tool_catalog` で探し、`tool_load` で読み込みます。ツールが多くても、モデルのコンテキストを圧迫しません。UAG本体を変えずに、機能を追加できます。

| 追加するもの | 始め方 |
| :--- | :--- |
| SkillsMPやClawHubのAgent Skills | `:skills mp_search <検索語>` |
| Claude Code互換のプラグイン | `:plugin install <入手元>` |
| MCPサーバー | [MCPとOAuthのガイド](MCP_OAUTH_PROXY_GUIDE.ja.md) |
| PythonやRustで作る自作ツール | [ツール作成ガイド](TOOL_CREATOR_GUIDE.ja.md) |

プラグインと自作ツールは、パソコン上で動くプログラムです。信頼できるものだけを入れてください。

### 長い作業と自動化
<!-- README-SYNC:automation -->

- **[オートパイロット](README_AUTO.ja.md):** `:auto <目標>` で、目標を達成するまで複数ラウンドにわたって作業を続けます。**F12** で止まります。
- **[サブエージェント](MULTI_AGENT_RUNTIME.md)（英語）:** 作業を複数のエージェントに分け、できるものは並列に進めます。
- **[予約実行](SET_TIMER.ja.md):** 決めた時刻に指示を実行します。UAGを起動していなくても動かせます。

### セッションとメモリー
<!-- README-SYNC:context-memory -->

- **セッション**はSQLiteに保存されるので、過去の作業を検索して再開できます。
- **[メモリー](MEMORY.ja.md)** には、次のセッションでも覚えておいてほしいことを残せます。
- **[長い結果](CONTEXT_COMPRESSION.ja.md)** はファイルに保存し、エージェントは必要な部分だけを`artifact_read` で読みます。

### 対応言語
<!-- README-SYNC:languages -->

UAGは38言語で使えます。画面の表示だけでなく、モデルが読むシステムプロンプト、ツールの説明、ツールの検索語も訳しています。

## ドキュメント
<!-- README-SYNC:documentation -->

| 導入と使い方 | 拡張と開発 |
| :--- | :--- |
| [Windowsでの導入](QUICKSTART.md)（英語） | [ツール作成ガイド](TOOL_CREATOR_GUIDE.ja.md) |
| [起動オプションとコマンド](USAGE.ja.md) | [プラグイン開発](../src/uagent/docs/DEVELOP_PLUGIN.md) |
| [環境変数とプロバイダー](ENVIRONMENT.ja.md) | [アーキテクチャ](ARCHITECTURE.md)（英語） |
| [メッセージツール](COMMUNICATION.md)（英語） | [開発者ガイド](../src/uagent/docs/DEVELOP.ja.md) |
| [IoT機器](IOT_USECASE.md)（英語） | [可観測性](../src/uagent/docs/DEVELOP_OBSERVABILITY.md)（英語） |

すべての資料は[ドキュメントの目次](INDEX.ja.md)にあります。このREADMEは[ほかの言語](README.translations.md)でも読めます。

## 開発への参加
<!-- README-SYNC:contributing -->

Issue、ドキュメントの修正、翻訳、ツール、焦点を絞ったPRを歓迎します。開発環境は次のように用意します。

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Pythonのコードを変えるPRでは、出す前にチェックと、変更に関係するテストを実行してください。

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

詳しくは[AGENTS.md](../AGENTS.md)と[開発者ガイド](../src/uagent/docs/DEVELOP.ja.md)にあります。

## ライセンス
<!-- README-SYNC:license -->

UAGは[Apache License 2.0](../LICENSE)で提供しています。依存パッケージと同梱データのライセンスは[LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)にあります。
