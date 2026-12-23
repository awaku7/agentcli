# Quick start for Windows

This guide takes you from a clean Windows PC to a first conversation with `uag`
in the terminal. On macOS or Linux, follow the
[README quick start](../README.md#quick-start).

The commands work in both PowerShell and Command Prompt unless noted.

## 1. Install Python and Git

You need **Python 3.11 or later**. Check your version:

```text
python --version
```

If it is missing or older, install it from [python.org](https://www.python.org/downloads/)
and select the option to add Python to `PATH`.

Git is recommended. `uag` starts without it, but the Git tools and installing
Agent Skills from a Git URL need it. Install it from
[git-scm.com](https://git-scm.com/download/) or with winget, then open a new
terminal:

```text
winget install --id Git.Git -e
git --version
```

## 2. Create a virtual environment

This is recommended: it keeps the packages `uag` installs separate from your
other Python projects. Run this in the folder where you want to work:

```text
python -m venv .venv
.\.venv\Scripts\activate
```

If PowerShell refuses to run the activation script, allow local scripts for your
account and activate again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

Activate the environment again each time you open a new terminal.

## 3. Install uag

```text
python -m pip install --upgrade uag
```

The base package is small. `uag` installs optional packages with `pip` when a
feature first needs them. Set `UAGENT_AUTO_INSTALL` to `prompt` to be asked
first, or to `off` to prevent it. To install the main groups up front instead:

```text
python -m pip install "uag[core,providers,tools]"
```

Check the installation:

```text
python -m pip show uag
```

## 4. Set up a model provider

You need an API key for a hosted provider, or a model running on your PC. Run
setup in your working folder, because the settings are saved there:

| Command | What you get |
| :--- | :--- |
| `uag setup` | A setup window with the required settings. Its text is currently in Japanese only. |
| `uag setup --cli` | A longer wizard in the terminal. This is also what `uag` starts when no provider is configured. |

Both save to `.env.sec`, which is encrypted. If a plain `.env` file is already in
the folder, setup reads its settings, asks before replacing it, and then removes
it. The terminal wizard can also create `env.sh`, `env.ps1`, or `env.bat`; these
contain your API key as plain text, so do not commit or share them.

You can also skip setup and pass the settings as environment variables. `uag`
saves the `UAGENT_*` variables it finds at startup to an encrypted `.env.sec` in
the working folder, so later starts do not need them. For OpenAI in PowerShell:

```powershell
$env:UAGENT_PROVIDER = "openai"
$env:UAGENT_OPENAI_API_KEY = "YOUR_API_KEY"
uag
```

In Command Prompt:

```bat
set UAGENT_PROVIDER=openai
set UAGENT_OPENAI_API_KEY=YOUR_API_KEY
uag
```

[Environment variables](ENVIRONMENT.md) lists the settings for every provider.
If you edit `.env` by hand later, remember that values in `.env.sec` take
priority over it.

## 5. Start your first conversation

Start `uag` in the same folder:

```text
uag
```

Try a request that only reads files:

```text
> List the files in this folder and explain what each one is for.
```

Tools run with your Windows permissions and are not sandboxed by default. Read
[Safety and your data](../README.md#safety-and-your-data) before you ask `uag` to
change files or run commands.

These commands are enough to get around:

| Type or press | What it does |
| :--- | :--- |
| `:help` | Lists the commands |
| **F12** | Stops the current response |
| `:load` | Lists earlier sessions; `:load <number>` continues one |
| `:auto <goal>` | Works over several rounds until the goal is met ([guide](README_AUTO.md)) |
| `:exit` | Quits |

Auto-pilot does not stop to ask for confirmation unless you
[configure a tool to require it](auto-pilot-absconfirm.md) (Japanese).

## If something goes wrong

| Problem | What to do |
| :--- | :--- |
| `uag` is not found | Activate the virtual environment, or run `python -m uagent` |
| The setup wizard opens every time | Start `uag` in the folder that contains `.env` or `.env.sec` |
| A long conversation loses early details | `uag` summarizes older messages as the model's limit approaches. See [context compression](CONTEXT_COMPRESSION.md) |

## Next steps

- [Startup options and commands](USAGE.md)
- [Keyboard shortcuts](KEYBOARD.md)
- [Desktop, Web, and other interfaces](../README.md#interfaces)
- [Reasoning, verbosity, and other settings](ENVIRONMENT.md)
- [All documentation](INDEX.md)
