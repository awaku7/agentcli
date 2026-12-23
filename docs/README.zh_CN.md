<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>你的 AI 模型。你的工具。你的环境。</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#使用界面">使用界面</a> ·
  <a href="#安全与数据">安全</a> ·
  <a href="#uag-能做什么">功能</a> ·
  <a href="#文档">文档</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">其他语言</a>
</p>

---

**UAG 是在您自己的电脑上运行的开源 AI 智能体。** 您选择语言模型，UAG 为它提供工具，用来处理文件、代码、浏览器、已连接的服务和设备。更换模型时，工具和工作方式都不用变。

- **模型任选。** 支持 30 多家提供商，从 OpenAI、Claude、Gemini 到通过 Ollama、llama.cpp 或 LM Studio 运行的本地模型。
- **工具实用。** 内置 200 多个工具，还可接入 MCP 服务器、Agent Skills 和插件。
- **一个智能体，多种界面。** 终端、桌面应用、浏览器，或另一个智能体。

UAG 不附带模型。您需要云端提供商的 API 密钥，或在本地运行的模型。

## 快速开始
<!-- README-SYNC:quick-start -->

需要 **Python 3.11 或更高版本**。从 [PyPI](https://pypi.org/project/uag/) 安装 UAG，然后在要工作的文件夹中启动：

```bash
python -m pip install --upgrade uag
uag
```

如果尚未配置提供商，`uag` 会启动设置向导。也可以自行打开设置：

| 命令 | 打开的内容 |
| :--- | :--- |
| `uag setup` | 设置窗口。默认将设置保存到加密文件 `.env.sec`。 |
| `uag setup --cli` | 终端中的向导，也就是 `uag` 首次启动时打开的向导。如果不选择加密，API 密钥会以明文保存在 `.env` 中。 |

然后提出要求：

```text
> 这个 Git 仓库有哪些改动？总结一下风险。
> 找到这个库的迁移指南，列出对我们有影响的步骤。
> 阅读这个文件夹里的文件，写一份一页的报告。
```

输入 `:help` 查看命令，输入 `:exit` 退出。按 **F12** 可停止回答。

**软件包在首次使用时安装。** 基础包很小，某项功能需要可选包时，UAG 会运行 `pip` 来安装。设置 `UAGENT_AUTO_INSTALL=prompt` 可在安装前询问，设置为 `off` 则禁止安装。如需提前安装主要的包组：

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows 用户可参阅[安装指南](QUICKSTART.md)，其中说明了包括虚拟环境在内的每个步骤。

## 使用界面
<!-- README-SYNC:interfaces -->

所有界面都使用同一个智能体和同一套工具。

| 界面 | 启动方式 | 说明 |
| :--- | :--- | :--- |
| **CLI** | `uag` | 终端工作、脚本和自动化 |
| **桌面** | `uagg` | 独立窗口 |
| **Web** | `uagw` | 在浏览器中聊天和使用房间，默认仅限本机访问 |
| **A2A 服务器** | `uaga` | 供其他智能体调用 UAG；需要 `UAGENT_A2A_TOKEN` |
| **VS Code** | [扩展指南](VSCODE.md)（日语） | 从本仓库构建 |

启动 CLI 以外的界面之前，请先配置提供商。桌面和 Web 界面需要额外的软件包：

```bash
# 桌面
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

请参阅[启动选项](USAGE.zh_CN.md)和[键盘快捷键](KEYBOARD.md)。

## 安全与数据
<!-- README-SYNC:safety -->

UAG 可以修改文件、运行命令并调用外部服务。交给它工作之前，请先了解以下默认行为：

- **工具以您的权限运行。** CLI、桌面应用、本机 Web 界面和 A2A 服务器**默认不在沙箱中运行**。
- **数据会发送给您选择的模型。** 您的提示，以及智能体读取的文件内容和工具结果，都会发送给该提供商。使用本地模型时，除非工具调用外部服务，否则数据会留在您的电脑上。
- **敏感操作可以先询问。** 工具通过 `human_ask` 请求确认。Auto-pilot 会跳过这些询问，除非您将某个工具设为[始终确认](auto-pilot-absconfirm.md)（日语）。
- **凭据可以加密保存**，存放在 `.env.sec` 或操作系统的凭据管理器中。
- **OpenTelemetry 默认关闭**，需要您自行启用。

将 Web 界面开放到网络时会启用 MXC 沙箱；沙箱不可用时，工具不会运行。A2A 服务器默认监听所有网络接口，只有在您选择沙箱时才会使用。开放其中任何一个之前，请先阅读：

- [远程 Web 和 A2A 的沙箱默认设置](REMOTE_MXC_DEFAULT.md)
- [各平台的沙箱支持情况](SANDBOX_MXC.md)
- [Web 登录与房间](WEB_IDENTITY_MEMORY.md)
- [面向组织的策略](ENTERPRISE_POLICY.md)

## UAG 能做什么
<!-- README-SYNC:capabilities -->

| 领域 | 示例 |
| :--- | :--- |
| **代码** | 搜索仓库、查看 Git 历史、编辑文件、运行代码检查和测试 |
| **文档与媒体** | 读写 Office 文件和 PDF、分析和生成图像、转写音频 |
| **Web** | 搜索、获取网页、自动操作浏览器 |
| **服务** | 云平台、消息服务和任意 MCP 服务器 |
| **设备** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **语音** | 实时对话（可选） |

### 模型与提供商
<!-- README-SYNC:providers -->

设置 `UAGENT_PROVIDER` 即可切换提供商，工具保持不变。

- **云端:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, 等
- **本地:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

请参阅[所有提供商设置](ENVIRONMENT.md)。

### 工具、技能和插件
<!-- README-SYNC:extensions -->

智能体用 `tool_catalog` 查找工具，用 `tool_load` 加载工具，因此工具再多也不会占满模型的上下文。您无需修改 UAG 本身即可添加更多工具：

| 要添加的内容 | 入口 |
| :--- | :--- |
| 来自 SkillsMP 或 ClawHub 的 Agent Skills | `:skills mp_search <关键词>` |
| 兼容 Claude Code 的插件 | `:plugin install <来源>` |
| MCP 服务器 | [MCP 与 OAuth 指南](MCP_OAUTH_PROXY_GUIDE.md) |
| 用 Python 或 Rust 编写的自定义工具 | [工具创建指南](TOOL_CREATOR_GUIDE.zh_CN.md) |

插件和自定义工具是在您的电脑上运行的代码。请只安装您信任的内容。

### 长时间任务与自动化
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <目标>` 会连续工作多轮，直到达成目标。按 **F12** 可停止。
- **[子智能体](MULTI_AGENT_RUNTIME.md):** 在多个智能体之间分配工作，并尽可能并行处理。
- **[定时任务](SET_TIMER.md):** 稍后执行指令，即使 UAG 没有运行也可以。

### 会话与记忆
<!-- README-SYNC:context-memory -->

- **会话**保存在 SQLite 中，因此可以搜索并继续以前的工作。
- **[记忆](MEMORY.md)** 保存您希望 UAG 跨会话记住的内容。
- **[较长的结果](CONTEXT_COMPRESSION.zh_CN.md)** 会保存为文件，智能体用 `artifact_read` 只读取需要的部分。

### 语言
<!-- README-SYNC:languages -->

UAG 支持 38 种语言。翻译不仅涵盖界面，还包括模型读取的内容：系统提示、工具说明和工具搜索词。

## 文档
<!-- README-SYNC:documentation -->

| 设置与使用 | 扩展与开发 |
| :--- | :--- |
| [Windows 快速入门](QUICKSTART.md) | [工具创建指南](TOOL_CREATOR_GUIDE.zh_CN.md) |
| [启动选项与命令](USAGE.zh_CN.md) | [插件开发](../src/uagent/docs/DEVELOP_PLUGIN.md) （日语） |
| [设置与提供商](ENVIRONMENT.md) | [架构](ARCHITECTURE.md) |
| [消息工具](COMMUNICATION.md) | [开发者指南](../src/uagent/docs/DEVELOP.md) |
| [物联网设备](IOT_USECASE.md) | [可观测性](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[文档索引](INDEX.md)列出了全部内容。本 README 还提供[其他语言](README.translations.md)版本。

## 参与贡献
<!-- README-SYNC:contributing -->

欢迎提交 Issue、文档修正、翻译、工具以及目标明确的 Pull Request。准备开发环境：

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

提交修改 Python 代码的 Pull Request 之前，请运行检查以及与改动相关的测试：

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

详情请参阅 [AGENTS.md](../AGENTS.md) 和[开发者指南](../src/uagent/docs/DEVELOP.md)。

## 许可证
<!-- README-SYNC:license -->

UAG 依据 [Apache License 2.0](../LICENSE) 发布。依赖项和随附数据的许可证见 [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)。
