<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>你的 AI 模型。你的工具。你的環境。</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#快速開始">快速開始</a> ·
  <a href="#使用介面">使用介面</a> ·
  <a href="#安全性與資料">安全性</a> ·
  <a href="#uag-能做什麼">功能</a> ·
  <a href="#文件">文件</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">其他語言</a>
</p>

---

**UAG 是在您自己的電腦上執行的開源 AI 代理。** 您選擇語言模型，UAG 為它提供工具，用來處理檔案、程式碼、瀏覽器、已連接的服務和裝置。更換模型時，工具和工作方式都不必改變。

- **模型任選。** 支援 30 多家供應商，從 OpenAI、Claude、Gemini 到透過 Ollama、llama.cpp 或 LM Studio 執行的本機模型。
- **工具實用。** 內建 200 多個工具，還可接上 MCP 伺服器、Agent Skills 和外掛程式。
- **一個代理，多種介面。** 終端機、桌面應用程式、瀏覽器，或另一個代理。

UAG 不附帶模型。您需要雲端供應商的 API 金鑰，或在本機執行的模型。

## 快速開始
<!-- README-SYNC:quick-start -->

需要 **Python 3.11 或更新版本**。從 [PyPI](https://pypi.org/project/uag/) 安裝 UAG，然後在要工作的資料夾中啟動：

```bash
python -m pip install --upgrade uag
uag
```

如果尚未設定供應商，`uag` 會啟動設定精靈。您也可以自行開啟設定：

| 指令 | 開啟的內容 |
| :--- | :--- |
| `uag setup` | 設定視窗。預設會將設定儲存到加密檔案 `.env.sec`。 |
| `uag setup --cli` | 終端機中的精靈，也就是 `uag` 首次啟動時開啟的精靈。如果不選擇加密，API 金鑰會以明文儲存在 `.env` 中。 |

接著提出要求：

```text
> 這個 Git 儲存庫有哪些變更？總結一下風險。
> 找出這個函式庫的遷移指南，列出對我們有影響的步驟。
> 閱讀這個資料夾裡的檔案，寫一份一頁的報告。
```

輸入 `:help` 查看指令，輸入 `:exit` 離開。按 **F12** 可停止回應。

**套件會在首次使用時安裝。** 基本套件很小，某項功能需要選用套件時，UAG 會執行 `pip` 來安裝。設定 `UAGENT_AUTO_INSTALL=prompt` 可在安裝前詢問，設為 `off` 則禁止安裝。若要事先安裝主要的套件群組：

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows 使用者可參閱[安裝指南](QUICKSTART.md)，其中說明了包括虛擬環境在內的每個步驟。

## 使用介面
<!-- README-SYNC:interfaces -->

所有介面都使用同一個代理和同一套工具。

| 介面 | 啟動方式 | 說明 |
| :--- | :--- | :--- |
| **CLI** | `uag` | 終端機工作、指令碼和自動化 |
| **桌面** | `uagg` | 獨立視窗 |
| **Web** | `uagw` | 在瀏覽器中聊天和使用聊天室，預設僅限本機存取 |
| **A2A 伺服器** | `uaga` | 供其他代理呼叫 UAG；需要 `UAGENT_A2A_TOKEN` |
| **VS Code** | [擴充功能指南](VSCODE.md)（日文） | 從本儲存庫建置 |

啟動 CLI 以外的介面之前，請先設定供應商。桌面和 Web 介面需要額外的套件：

```bash
# 桌面
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

請參閱[啟動選項](USAGE.zh_TW.md)和[鍵盤快速鍵](KEYBOARD.md)。

## 安全性與資料
<!-- README-SYNC:safety -->

UAG 可以修改檔案、執行指令並呼叫外部服務。交付工作之前，請先了解以下預設行為：

- **工具以您的權限執行。** CLI、桌面應用程式、本機 Web 介面和 A2A 伺服器**預設不在沙箱中執行**。
- **資料會傳送給您選擇的模型。** 您的提示，以及代理讀取的檔案內容和工具結果，都會傳送給該供應商。使用本機模型時，除非工具呼叫外部服務，否則資料會留在您的電腦上。
- **敏感操作可以先詢問。** 工具透過 `human_ask` 要求確認。Auto-pilot 會略過這些詢問，除非您將某個工具設為[一律確認](auto-pilot-absconfirm.md)（日文）。
- **認證資訊可以加密儲存**，存放在 `.env.sec` 或作業系統的認證管理員中。
- **OpenTelemetry 預設關閉**，需要您自行啟用。

將 Web 介面開放到網路時會啟用 MXC 沙箱；沙箱無法使用時，工具不會執行。A2A 伺服器預設監聽所有網路介面，只有在您選擇沙箱時才會使用。開放其中任何一個之前，請先閱讀：

- [遠端 Web 和 A2A 的沙箱預設值](REMOTE_MXC_DEFAULT.md)
- [各平台的沙箱支援情況](SANDBOX_MXC.md)
- [Web 登入與聊天室](WEB_IDENTITY_MEMORY.md)
- [適用於組織的原則](ENTERPRISE_POLICY.md)

## UAG 能做什麼
<!-- README-SYNC:capabilities -->

| 領域 | 範例 |
| :--- | :--- |
| **程式碼** | 搜尋儲存庫、查看 Git 歷史、編輯檔案、執行程式碼檢查和測試 |
| **文件與媒體** | 讀寫 Office 檔案和 PDF、分析和產生影像、轉錄音訊 |
| **Web** | 搜尋、擷取網頁、自動操作瀏覽器 |
| **服務** | 雲端平台、訊息服務和任何 MCP 伺服器 |
| **裝置** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **語音** | 即時對話（選用） |

### 模型與供應商
<!-- README-SYNC:providers -->

設定 `UAGENT_PROVIDER` 即可切換供應商，工具維持不變。

- **雲端:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, 等
- **本機:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

請參閱[所有供應商設定](ENVIRONMENT.md)。

### 工具、技能和外掛程式
<!-- README-SYNC:extensions -->

代理用 `tool_catalog` 尋找工具，用 `tool_load` 載入工具，因此工具再多也不會占滿模型的上下文。您不必修改 UAG 本身即可加入更多工具：

| 要加入的項目 | 入口 |
| :--- | :--- |
| 來自 SkillsMP 或 ClawHub 的 Agent Skills | `:skills mp_search <關鍵字>` |
| 相容於 Claude Code 的外掛程式 | `:plugin install <來源>` |
| MCP 伺服器 | [MCP 與 OAuth 指南](MCP_OAUTH_PROXY_GUIDE.md) |
| 用 Python 或 Rust 撰寫的自訂工具 | [工具建立指南](TOOL_CREATOR_GUIDE.zh_TW.md) |

外掛程式和自訂工具是在您的電腦上執行的程式碼。請只安裝您信任的項目。

### 長時間工作與自動化
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <目標>` 會連續工作多輪，直到達成目標。按 **F12** 可停止。
- **[子代理](MULTI_AGENT_RUNTIME.md):** 在多個代理之間分配工作，並盡可能平行處理。
- **[排程工作](SET_TIMER.md):** 稍後執行指示，即使 UAG 沒有執行也可以。

### 工作階段與記憶
<!-- README-SYNC:context-memory -->

- **工作階段**儲存在 SQLite 中，因此可以搜尋並繼續先前的工作。
- **[記憶](MEMORY.md)** 保存您希望 UAG 跨工作階段記住的內容。
- **[較長的結果](CONTEXT_COMPRESSION.zh_TW.md)** 會儲存為檔案，代理用 `artifact_read` 只讀取需要的部分。

### 語言
<!-- README-SYNC:languages -->

UAG 支援 38 種語言。翻譯不只涵蓋介面，也包括模型讀取的內容：系統提示、工具說明和工具搜尋詞。

## 文件
<!-- README-SYNC:documentation -->

| 設定與使用 | 擴充與開發 |
| :--- | :--- |
| [Windows 快速入門](QUICKSTART.md) | [工具建立指南](TOOL_CREATOR_GUIDE.zh_TW.md) |
| [啟動選項與指令](USAGE.zh_TW.md) | [外掛程式開發](../src/uagent/docs/DEVELOP_PLUGIN.md) （日文） |
| [設定與供應商](ENVIRONMENT.md) | [架構](ARCHITECTURE.md) |
| [訊息工具](COMMUNICATION.md) | [開發者指南](../src/uagent/docs/DEVELOP.md) |
| [物聯網裝置](IOT_USECASE.md) | [可觀測性](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[文件索引](INDEX.md)列出了全部內容。本 README 也提供[其他語言](README.translations.md)版本。

## 參與貢獻
<!-- README-SYNC:contributing -->

歡迎提交 Issue、文件修正、翻譯、工具以及目標明確的 Pull Request。準備開發環境：

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

提交修改 Python 程式碼的 Pull Request 之前，請執行檢查以及與變更相關的測試：

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

詳情請參閱 [AGENTS.md](../AGENTS.md) 和[開發者指南](../src/uagent/docs/DEVELOP.md)。

## 授權
<!-- README-SYNC:license -->

UAG 依據 [Apache License 2.0](../LICENSE) 發布。相依套件和隨附資料的授權見 [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)。
