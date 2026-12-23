# Guide för att skapa verktyg

Den här guiden förklarar hur du lägger till egna verktyg i uag **utan att ändra själva uag**.
Om du vill lägga till ett verktyg direkt i uags källträd, se [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Innehållsförteckning

0. [Snabbstart: kommandot som skapar en mall](#0-snabbstart-kommandot-som-skapar-en-mall)
1. [Ett verktygs grundstruktur](#1-ett-verktygs-grundstruktur)
1. [Skapa ett Python-verktyg](#2-skapa-ett-python-verktyg)
1. [Skapa ett verktyg med Rust och Python](#3-skapa-ett-verktyg-med-rust-och-python)
1. [Referens för TOOL_SPEC](#4-referens-för-tool_spec)
1. [Internationalisering (i18n)](#5-internationalisering-i18n)
1. [Testning och felsökning](#6-testning-och-felsökning)
1. [Referensexempel](#7-referensexempel)

______________________________________________________________________

## 0. Snabbstart: kommandot som skapar en mall

Det enklaste sättet att skapa ett nytt verktyg är kommandot **`:tools create`** i CLI-prompten. Det skapar grundfilerna automatiskt.

### Användning

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Obligatoriskt | Beskrivning |
|----------|----------|-------------|
| `<name>` | Ja | Verktygets namn (t.ex. `my_search`, `file_processor`) |
| `--lang` | Nej | `python` (standard) eller `rust` |
| `--description` | Nej | Kort beskrivning av verktyget |
| `--output-dir` | Nej | Utdatakatalog (standard: den första sökvägen i `UAGENT_EXTERNAL_TOOLS_DIRS`, eller den aktuella katalogen) |

### Exempel

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Vad som skapas

**Python (`--lang python`)**:

- `<name>_tool.py` — Verktygets implementering med `TOOL_SPEC` och `run_tool()`
- `<name>_tool.json` — Mall för i18n-översättningar

Båda filerna är färdiga att använda. Lägg dem i en katalog från `UAGENT_EXTERNAL_TOOLS_DIRS` och starta om agenten (eller kör `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-projektkatalog med `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-omslag som läser in den kompilerade `.pyd`

Bygg och installera när mallen har skapats:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Lägg sedan `<name>_tool.py` och den byggda `.pyd` i en katalog från `UAGENT_EXTERNAL_TOOLS_DIRS` och starta om agenten.

______________________________________________________________________

## 1. Ett verktygs grundstruktur

Ett verktyg består av följande delar:

| Del | Obligatoriskt | Beskrivning |
|---------|----------|-------------|
| `TOOL_SPEC` | Ja | Dictionary som definierar verktygets namn, beskrivning och parametrar |
| `run_tool(args)` | Ja | Funktion som körs när verktyget anropas. `args` är en dict och returvärdet är en sträng. |
| i18n JSON | Rekommenderas | JSON-fil med översättningar (samma basnamn, `<name>_tool.json`) |

### Minimalt Python-verktyg

```python
# my_tool.py
from typing import Any

def run_tool(args: dict[str, Any]) -> str:
    name = args.get("name", "World")
    return f"Hello, {name}!"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_parallel_safe": True,       # Safe to run concurrently when True
    "function": {
        "name": "my_tool",
        "description": "Says hello.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Name to greet",
                },
            },
        },
    },
}
```

______________________________________________________________________

## 2. Skapa ett Python-verktyg

### Steg

1. **Ange miljövariabeln `UAGENT_EXTERNAL_TOOLS_DIRS`** (om den inte redan är angiven)

   Exempel:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Flera kataloger avgränsas med `:` (Linux/macOS) eller `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (singular) stöds också för bakåtkompatibilitet.

1. **Skapa en Python-fil**

   Du kan välja filnamnet fritt, men formen `<name>_tool.py` rekommenderas (t.ex. `my_tool.py`).

1. **Implementera de obligatoriska delarna**

   - Dictionaryn `TOOL_SPEC`
   - Funktionen `run_tool(args)`
   - Eventuellt en i18n-JSON-fil

1. **Starta om agenten** (eller kör verktyget `system_reload`)

### Fullständig mall

```python
from __future__ import annotations

from typing import Any

from uagent.tools.i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)


def run_tool(args: dict[str, Any]) -> str:
    """Execute the tool."""
    input_text = args.get("input", "")
    result = f"Processed: {input_text}"
    return result


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "my_tool",
        "description": _(
            "tool.description",
            default="Description of my_tool",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["my_tool", "keyword1"],
        ),
        "x_search_terms_en": ["my_tool", "keyword1"],
        "parameters": {
            "type": "object",
            "properties": {
                "input": {
                    "type": "string",
                    "description": _("param.input", default="Input text"),
                },
            },
        },
    },
}
```

Se [avsnitt 5](#5-internationalisering-i18n) för mer information om i18n.

______________________________________________________________________

## 3. Skapa ett verktyg med Rust och Python

En Rust-implementering passar utmärkt för prestandakritiska uppgifter (tung databehandling, kryptografi, filbehandling med mera).
uag kan läsa in färdigbyggda `.pyd`-filer direkt, så **slutanvändare behöver inte `pip install`**.

### Verktygets uppbyggnad

Ett Rust-verktyg består av följande filer:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Vid distribution lägger du filerna `_tool.py` + `_tool.json` + `.pyd` i en katalog från `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Steg

#### Steg 1: Skapa Rust-projektet

**Cargo.toml**

```toml
[package]
name = "my_rust_tools"
version = "0.1.0"
edition = "2021"

[lib]
name = "my_rust_tools"
crate-type = ["cdylib"]

[dependencies]
pyo3 = { version = "0.29", features = ["extension-module", "abi3-py311"] }
```

**pyproject.toml**

```toml
[build-system]
requires = ["maturin>=1.0"]
build-backend = "maturin"

[project]
name = "my_rust_tools"
version = "0.1.0"
requires-python = ">=3.11"
```

#### Steg 2: Rust-implementering (src/lib.rs)

```rust
use pyo3::prelude::*;
use std::collections::HashMap;

#[pyfunction(name = "run_my_operation")]
pub fn run(args: HashMap<String, Py<PyAny>>) -> PyResult<String> {
    let py = unsafe { Python::assume_attached() };

    let input: String = args
        .get("input")
        .and_then(|v: &Py<PyAny>| v.bind(py).extract::<String>().ok())
        .unwrap_or_default();

    let result = format!("Rust says: {}", input);
    Ok(result)
}

#[pymodule]
fn my_rust_tools(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(run, m)?)?;
    Ok(())
}
```

**Viktiga punkter:**

- Exponera funktioner med `#[pyfunction(name = "run_<name>")]`
- Returtypen är `PyResult<String>`
- Namnet på `#[pymodule]`-funktionen måste vara detsamma som crate-namnet (`my_rust_tools`)

#### Steg 3: Bygg

```bash
cd my_rust_tool
cargo build --release
```

Windows: byt namn på `target/release/my_rust_tools.dll` till `my_rust_tools.pyd`
Linux: byt namn på `target/release/libmy_rust_tools.so` till `my_rust_tools.so`
macOS: byt namn på `target/release/libmy_rust_tools.dylib` till `my_rust_tools.so`

Eller med maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Steg 4: Skapa Python-omslaget

Skapa `my_rust_tool.py` i en katalog från `UAGENT_EXTERNAL_TOOLS_DIRS`:

```python
from __future__ import annotations

from typing import Any

from uagent.tools.i18n_helper import make_tool_translator
from uagent.tools.rust_helper import load_rust_pyd

_ = make_tool_translator(__file__)

# Place .pyd in the same directory — auto-detected
_rust_mod = load_rust_pyd("my_rust_tools")
run_tool = _rust_mod.run_my_operation

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_build": "rust",
    "function": {
        "name": "my_operation",
        "description": _("tool.description", default="My Rust operation"),
        "x_search_terms": _("x_search_terms", default=["my_operation"]),
        "x_search_terms_en": ["my_operation"],
        "parameters": {
            "type": "object",
            "properties": {
                "input": {
                    "type": "string",
                    "description": _("param.input", default="Input text"),
                },
            },
        },
    },
}
```

**Sökordning för `load_rust_pyd()`:**

1. Letar efter `<module_name>.pyd` (eller `.so`) i samma katalog som omslagets `.py`
1. Använder annars en modul som installerats med pip

#### Steg 5: Distribution

Endast dessa 3 filer behövs. Slutanvändare behöver **inte** köra `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Anmärkningar

- **Endast vid bygge:** Rust-verktygskedjan och `maturin` krävs
  ```bash
  pip install maturin
  ```
- Rust-cratens namn (`[lib] name`, `Cargo.toml`) måste vara detsamma som det första argumentet till `load_rust_pyd()`
- Omslagets och `.pyd`-filens namn får skilja sig åt så länge filerna ligger i samma katalog

______________________________________________________________________

## 4. Referens för TOOL_SPEC

### Grundstruktur

```python
TOOL_SPEC: dict[str, Any] = {
    "type": "function",                     # Fixed
    "x_build": "rust",                      # Only for Rust implementation
    "tool_level": 0,                        # 0=enabled, 1=conditional, -1=disabled
    "function": {
        "name": "tool_name",                # Tool name (snake_case)
        "description": "...",               # Description
        "x_search_terms": [...],            # Search keywords (i18n-aware)
        "x_search_terms_en": [...],         # English search keywords (fixed)
        "parameters": {
            "type": "object",
            "properties": {
                "param1": {
                    "type": "string",
                    "description": "...",
                },
                "param2": {
                    "type": "integer",
                    "description": "...",
                    "enum": [1, 2, 3],
                },
            },
            "required": ["param1"],
        },
    },
}
```

### Egenskaper

| Fält | Typ | Beskrivning |
|-------|------|-------------|
| `type` | str | Alltid `"function"` |
| `x_build` | str | `"rust"` för Rust-implementering (utelämnas för Python) |
| `tool_level` | int | 0=aktiverat, 1=villkorligt (standard), -1=inaktiverat |
| `x_parallel_safe` | bool | Om oberoende anrop får köras samtidigt |
| `function.name` | str | **Obligatoriskt**. Verktygets namn (små bokstäver + siffror + understreck) |
| `function.description` | str | **Obligatoriskt**. Beskrivning |
| `function.x_search_terms` | list[str] | Sökord med stöd för i18n (omslut med `_(...)`) |
| `function.x_search_terms_en` | list[str] | Fasta engelska sökord |
| `function.parameters` | dict | Parameterdefinition (OpenAI-format för function calling) |

______________________________________________________________________

## 5. Internationalisering (i18n)

### Så fungerar översättningen

Anropet `make_tool_translator(__file__)` läser in översättningar från en `.json`-fil med samma basnamn i samma katalog.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Använda översättningsnycklar

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON-filens format

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Verktygets JSON innehåller bara översättningar till andra språk än engelska. Värdena i Pythons `default=` är den gällande engelska källan, och `x_search_terms_en` innehåller fasta engelska sökord. Se befintliga JSON-filer med översättningar för de språkkoder som stöds.

______________________________________________________________________

## 6. Testning och felsökning

### Syntaxkontroll

```bash
python -m py_compile my_tool.py
```

### Kontrollera att verktyget läses in

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Felloggar

Fel vid inläsning av verktyg skrivs till stderr. Om ditt verktyg inte läses in, kontrollera uags startloggar.

______________________________________________________________________

## 7. Referensexempel

### Exempel på Python-verktyg

- `date_calc_tool.py` (`src/uagent/tools/`) — Datumberäkning. Kopiera till en extern katalog och anpassa.
- `calculator_tool.py` (`src/uagent/tools/`) — Miniräknare.

### Exempel på Rust-verktyg

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generering av UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Omvandling till slug

Kopiera filerna `_tool.py` och `.pyd` till en katalog från `UAGENT_EXTERNAL_TOOLS_DIRS` för att använda dem som externa verktyg.

### Konfigurera kataloger för externa verktyg

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Flera kataloger avgränsas med `:` (Linux/macOS) eller `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (singular) stöds också för bakåtkompatibilitet.
