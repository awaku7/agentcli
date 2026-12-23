<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>

<h1 align="center">UAG</h1>

<p align="center">
  <strong>Universal AI Gateway</strong><br>
  Your AI models. Your tools. Your environment.
</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="https://github.com/awaku7/agentcli/blob/main/LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#interfaces">Interfaces</a> ·
  <a href="#safety-and-your-data">Safety</a> ·
  <a href="#what-uag-can-do">Capabilities</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="https://github.com/awaku7/agentcli/blob/main/docs/README.ja.md">日本語</a> ·
  <a href="https://github.com/awaku7/agentcli/blob/main/docs/README.translations.md">Other languages</a>
</p>

---

**UAG is an open-source AI agent that runs on your own machine.** You choose the
language model; UAG gives it tools to work with your files, code, browser,
connected services, and devices. Switch models without changing your tools or
the way you work.

- **Any model.** 30+ providers, from OpenAI, Claude, and Gemini to local models
  through Ollama, llama.cpp, or LM Studio.
- **Real tools.** 200+ built in, plus MCP servers, Agent Skills, and plugins.
- **One agent, several interfaces.** Terminal, desktop app, browser, or another
  agent.

UAG does not provide a model. You need an API key for a hosted provider, or a
model running locally.

## Quick start
<!-- README-SYNC:quick-start -->

You need **Python 3.11 or later**. Install UAG from
[PyPI](https://pypi.org/project/uag/) and start it in the folder you want to
work in:

```bash
python -m pip install --upgrade uag
uag
```

If no provider is configured yet, `uag` starts a setup wizard. To run setup
yourself:

| Command | Opens |
| :--- | :--- |
| `uag setup` | A setup window. It saves your settings to the encrypted file `.env.sec` by default. |
| `uag setup --cli` | The terminal wizard that `uag` starts on first run. Unless you choose encryption, it saves API keys as plain text in `.env`. |

Then ask for something:

```text
> What changed in this Git repository? Summarize the risks.
> Find the migration guide for this library and list the steps that affect us.
> Read the files in this folder and write a one-page report.
```

Type `:help` for commands and `:exit` to quit. Press **F12** to stop a response.

**Packages install on first use.** The base package is small, so UAG runs `pip`
to add an optional package when a feature first needs it. Set
`UAGENT_AUTO_INSTALL=prompt` to be asked first, or `off` to prevent it. To
install the main groups up front:

```bash
python -m pip install "uag[core,providers,tools]"
```

On Windows, the [installation walkthrough](https://github.com/awaku7/agentcli/blob/main/docs/QUICKSTART.md) covers each step,
including the virtual environment.

## Interfaces
<!-- README-SYNC:interfaces -->

All of them use the same agent and the same tools.

| Interface | Start with | Notes |
| :--- | :--- | :--- |
| **CLI** | `uag` | Terminal work, scripts, and automation |
| **Desktop** | `uagg` | Native window |
| **Web** | `uagw` | Browser chat and rooms, on this computer only by default |
| **A2A server** | `uaga` | Lets other agents call UAG; requires `UAGENT_A2A_TOKEN` |
| **VS Code** | [Extension guide](https://github.com/awaku7/agentcli/blob/main/docs/VSCODE.md) (Japanese) | Built from this repository |

Configure a provider before starting anything other than the CLI. The desktop
and Web interfaces need extra packages:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

See [startup options](https://github.com/awaku7/agentcli/blob/main/docs/USAGE.md) and [keyboard shortcuts](https://github.com/awaku7/agentcli/blob/main/docs/KEYBOARD.md).

## Safety and your data
<!-- README-SYNC:safety -->

UAG can change files, run commands, and call outside services. Know these
defaults before you give it work:

- **Tools run with your permissions.** The CLI, the desktop app, the Web
  interface on this computer, and the A2A server are **not sandboxed by
  default**.
- **Your data goes to the model you choose.** Prompts, and the file contents and
  tool results the agent reads, are sent to that provider. With a local model
  they stay on your machine, unless a tool calls an outside service.
- **Sensitive operations can ask first.** Tools use `human_ask` to request
  confirmation. Auto-pilot skips these questions unless you mark a tool as
  [always confirm](https://github.com/awaku7/agentcli/blob/main/docs/auto-pilot-absconfirm.md) (Japanese).
- **Credentials can be encrypted**, in `.env.sec` or your operating system's
  credential manager.
- **OpenTelemetry is off** until you enable it.

Opening the Web interface to a network turns on the MXC sandbox, and tools do
not run if it is unavailable. The A2A server listens on all network interfaces by
default and uses a sandbox only if you select one. Before exposing either, read:

- [Sandbox defaults for remote Web and A2A](https://github.com/awaku7/agentcli/blob/main/docs/REMOTE_MXC_DEFAULT.md)
- [Sandbox support by platform](https://github.com/awaku7/agentcli/blob/main/docs/SANDBOX_MXC.md)
- [Web sign-in and rooms](https://github.com/awaku7/agentcli/blob/main/docs/WEB_IDENTITY_MEMORY.md)
- [Policies for organizations](https://github.com/awaku7/agentcli/blob/main/docs/ENTERPRISE_POLICY.md)

## What UAG can do
<!-- README-SYNC:capabilities -->

| Area | Examples |
| :--- | :--- |
| **Code** | Search a repository, inspect Git history, edit files, run linters and tests |
| **Documents and media** | Read and write Office files and PDFs, analyze and generate images, transcribe audio |
| **Web** | Search, fetch pages, and automate a browser |
| **Services** | Cloud platforms, messaging, and any MCP server |
| **Devices** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, and OPC UA |
| **Voice** | Optional realtime conversation |

### Models and providers
<!-- README-SYNC:providers -->

Set `UAGENT_PROVIDER` to switch providers; your tools stay the same.

- **Hosted:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock,
  Grok, DeepSeek, Qwen, OpenRouter, and more
- **Local:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, and vLLM

See [all provider settings](https://github.com/awaku7/agentcli/blob/main/docs/ENVIRONMENT.md).

### Tools, skills, and plugins
<!-- README-SYNC:extensions -->

The agent finds tools with `tool_catalog` and loads them with `tool_load`, so a
large catalog does not fill the model's context. You can add more without
changing UAG itself:

| To add | Start with |
| :--- | :--- |
| Agent Skills from SkillsMP or ClawHub | `:skills mp_search <words>` |
| Claude Code-compatible plugins | `:plugin install <source>` |
| MCP servers | [MCP and OAuth guide](https://github.com/awaku7/agentcli/blob/main/docs/MCP_OAUTH_PROXY_GUIDE.md) |
| Your own tools in Python or Rust | [Tool Creator Guide](https://github.com/awaku7/agentcli/blob/main/TOOL_CREATOR_GUIDE.md) |

Plugins and custom tools are code that runs on your machine. Install only those
you trust.

### Long tasks and automation
<!-- README-SYNC:automation -->

- **[Auto-pilot](https://github.com/awaku7/agentcli/blob/main/docs/README_AUTO.md):** `:auto <goal>` keeps working over several
  rounds until the goal is met. **F12** stops it.
- **[Sub-agents](https://github.com/awaku7/agentcli/blob/main/docs/MULTI_AGENT_RUNTIME.md):** split work between agents, in
  parallel where possible.
- **[Scheduled tasks](https://github.com/awaku7/agentcli/blob/main/docs/SET_TIMER.md):** run a prompt later, even when UAG is
  not running.

### Sessions and memory
<!-- README-SYNC:context-memory -->

- **Sessions** are saved in SQLite, so you can search and resume past work.
- **[Memory](https://github.com/awaku7/agentcli/blob/main/docs/MEMORY.md)** keeps facts you want UAG to remember between
  sessions.
- **[Long results](https://github.com/awaku7/agentcli/blob/main/docs/CONTEXT_COMPRESSION.md)** are saved as files. The agent
  reads only the part it needs with `artifact_read`.

### Languages
<!-- README-SYNC:languages -->

UAG is available in 38 languages. The translation covers what the model reads as
well as the interface: the system prompt, tool descriptions, and tool search
terms.

## Documentation
<!-- README-SYNC:documentation -->

| Set up and use | Extend and develop |
| :--- | :--- |
| [Windows quick start](https://github.com/awaku7/agentcli/blob/main/docs/QUICKSTART.md) | [Tool Creator Guide](https://github.com/awaku7/agentcli/blob/main/TOOL_CREATOR_GUIDE.md) |
| [Startup options and commands](https://github.com/awaku7/agentcli/blob/main/docs/USAGE.md) | [Plugin development](https://github.com/awaku7/agentcli/blob/main/src/uagent/docs/DEVELOP_PLUGIN.md) (Japanese) |
| [Settings and providers](https://github.com/awaku7/agentcli/blob/main/docs/ENVIRONMENT.md) | [Architecture](https://github.com/awaku7/agentcli/blob/main/docs/ARCHITECTURE.md) |
| [Messaging tools](https://github.com/awaku7/agentcli/blob/main/docs/COMMUNICATION.md) | [Developer guide](https://github.com/awaku7/agentcli/blob/main/src/uagent/docs/DEVELOP.md) |
| [IoT devices](https://github.com/awaku7/agentcli/blob/main/docs/IOT_USECASE.md) | [Observability](https://github.com/awaku7/agentcli/blob/main/src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

The [documentation index](https://github.com/awaku7/agentcli/blob/main/docs/INDEX.md) lists everything. This README is also
available in [37 other languages](https://github.com/awaku7/agentcli/blob/main/docs/README.translations.md).

## Contributing
<!-- README-SYNC:contributing -->

Issues, documentation fixes, translations, tools, and focused pull requests are
welcome. To set up a development copy:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Before a pull request that changes Python code, run the checks and the tests
related to your change:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](https://github.com/awaku7/agentcli/blob/main/AGENTS.md) and the [developer guide](https://github.com/awaku7/agentcli/blob/main/src/uagent/docs/DEVELOP.md)
have the details.

## License
<!-- README-SYNC:license -->

UAG is released under the [Apache License 2.0](https://github.com/awaku7/agentcli/blob/main/LICENSE). Licenses for
dependencies and bundled data are listed in
[LICENSE-THIRD-PARTY.md](https://github.com/awaku7/agentcli/blob/main/LICENSE-THIRD-PARTY.md).
