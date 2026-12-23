# Handleiding voor het maken van tools

Deze handleiding legt uit hoe je je eigen tools aan uag toevoegt **zonder uag zelf aan te passen**.
Wil je een tool rechtstreeks aan de broncode van uag toevoegen, zie dan [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Inhoudsopgave

0. [Snel aan de slag: het scaffold-commando](#0-snel-aan-de-slag-het-scaffold-commando)
1. [Basisstructuur van een tool](#1-basisstructuur-van-een-tool)
1. [Een Python-tool maken](#2-een-python-tool-maken)
1. [Een tool met Rust en Python maken](#3-een-tool-met-rust-en-python-maken)
1. [TOOL_SPEC-referentie](#4-tool_spec-referentie)
1. [Internationalisering (i18n)](#5-internationalisering-i18n)
1. [Testen en debuggen](#6-testen-en-debuggen)
1. [Referentievoorbeelden](#7-referentievoorbeelden)

______________________________________________________________________

## 0. Snel aan de slag: het scaffold-commando

De eenvoudigste manier om een nieuwe tool te maken is met het commando **`:tools create`** in de CLI-prompt. Het genereert de basisbestanden automatisch.

### Gebruik

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Verplicht | Beschrijving |
|----------|----------|-------------|
| `<name>` | Ja | Naam van de tool (bijv. `my_search`, `file_processor`) |
| `--lang` | Nee | `python` (standaard) of `rust` |
| `--description` | Nee | Korte beschrijving van de tool |
| `--output-dir` | Nee | Uitvoermap (standaard: het eerste pad in `UAGENT_EXTERNAL_TOOLS_DIRS`, of de huidige map) |

### Voorbeelden

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Wat er wordt gegenereerd

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementatie van de tool met `TOOL_SPEC` en `run_tool()`
- `<name>_tool.json` — Sjabloon voor i18n-vertalingen

Beide bestanden zijn klaar voor gebruik. Plaats ze in een map uit `UAGENT_EXTERNAL_TOOLS_DIRS` en herstart de agent (of voer `system_reload` uit).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-projectmap met `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-wrapper die de gecompileerde `.pyd` laadt

Bouw en installeer na het genereren van de basis:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Plaats daarna `<name>_tool.py` en de gebouwde `.pyd` in een map uit `UAGENT_EXTERNAL_TOOLS_DIRS` en herstart de agent.

______________________________________________________________________

## 1. Basisstructuur van een tool

Een tool bestaat uit de volgende onderdelen:

| Onderdeel | Verplicht | Beschrijving |
|---------|----------|-------------|
| `TOOL_SPEC` | Ja | Dictionary met de naam, beschrijving en parameters van de tool |
| `run_tool(args)` | Ja | Functie die wordt uitgevoerd wanneer de tool wordt aangeroepen. `args` is een dict, de retourwaarde is een string. |
| i18n JSON | Aanbevolen | JSON-bestand met vertalingen (zelfde basisnaam, `<name>_tool.json`) |

### Minimale Python-tool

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

## 2. Een Python-tool maken

### Stappen

1. **Stel de omgevingsvariabele `UAGENT_EXTERNAL_TOOLS_DIRS` in** (als dat nog niet is gebeurd)

   Voorbeeld:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Meerdere mappen kun je scheiden met `:` (Linux/macOS) of `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (enkelvoud) wordt ook ondersteund voor achterwaartse compatibiliteit.

1. **Maak een Python-bestand**

   De bestandsnaam is vrij te kiezen, maar de vorm `<name>_tool.py` wordt aanbevolen (bijv. `my_tool.py`).

1. **Implementeer de verplichte onderdelen**

   - De dictionary `TOOL_SPEC`
   - De functie `run_tool(args)`
   - Optioneel een i18n-JSON-bestand

1. **Herstart de agent** (of voer de tool `system_reload` uit)

### Volledig sjabloon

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

Zie [sectie 5](#5-internationalisering-i18n) voor meer informatie over i18n.

______________________________________________________________________

## 3. Een tool met Rust en Python maken

Een implementatie in Rust is ideaal voor taken waarbij prestaties belangrijk zijn (zware gegevensverwerking, cryptografie, bestandsverwerking enz.).
uag kan vooraf gebouwde `.pyd`-bestanden rechtstreeks laden, dus **eindgebruikers hebben geen `pip install` nodig**.

### Opbouw van de tool

Een Rust-tool bestaat uit de volgende bestanden:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Plaats voor distributie de bestanden `_tool.py` + `_tool.json` + `.pyd` in een map uit `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Stappen

#### Stap 1: Maak het Rust-project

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

#### Stap 2: Implementatie in Rust (src/lib.rs)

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

**Belangrijke punten:**

- Stel functies beschikbaar met `#[pyfunction(name = "run_<name>")]`
- Het retourtype is `PyResult<String>`
- De naam van de `#[pymodule]`-functie moet gelijk zijn aan de naam van de crate (`my_rust_tools`)

#### Stap 3: Bouwen

```bash
cd my_rust_tool
cargo build --release
```

Windows: hernoem `target/release/my_rust_tools.dll` naar `my_rust_tools.pyd`
Linux: hernoem `target/release/libmy_rust_tools.so` naar `my_rust_tools.so`
macOS: hernoem `target/release/libmy_rust_tools.dylib` naar `my_rust_tools.so`

Of met maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Stap 4: Maak de Python-wrapper

Maak `my_rust_tool.py` in een map uit `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Zoekvolgorde van `load_rust_pyd()`:**

1. Zoekt `<module_name>.pyd` (of `.so`) in dezelfde map als de `.py` van de wrapper
1. Gebruikt anders een module die met pip is geïnstalleerd

#### Stap 5: Distributie

Alleen deze 3 bestanden zijn nodig. Eindgebruikers hebben **geen** `pip install` nodig.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Opmerkingen

- **Alleen tijdens het bouwen:** de Rust-toolchain en `maturin` zijn vereist
  ```bash
  pip install maturin
  ```
- De naam van de Rust-crate (`[lib] name`, `Cargo.toml`) moet gelijk zijn aan het eerste argument van `load_rust_pyd()`
- De bestandsnamen van de wrapper en de `.pyd` mogen verschillen, zolang beide in dezelfde map staan

______________________________________________________________________

## 4. TOOL_SPEC-referentie

### Basisstructuur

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

### Eigenschappen

| Veld | Type | Beschrijving |
|-------|------|-------------|
| `type` | str | Altijd `"function"` |
| `x_build` | str | `"rust"` voor een Rust-implementatie (weglaten voor Python) |
| `tool_level` | int | 0=ingeschakeld, 1=voorwaardelijk (standaard), -1=uitgeschakeld |
| `x_parallel_safe` | bool | Of onafhankelijke aanroepen gelijktijdig mogen worden uitgevoerd |
| `function.name` | str | **Verplicht**. Naam van de tool (kleine letters + cijfers + underscore) |
| `function.description` | str | **Verplicht**. Beschrijving |
| `function.x_search_terms` | list[str] | Zoekwoorden met i18n-ondersteuning (omsluiten met `_(...)`) |
| `function.x_search_terms_en` | list[str] | Vaste Engelse zoekwoorden |
| `function.parameters` | dict | Definitie van de parameters (OpenAI-indeling voor function calling) |

______________________________________________________________________

## 5. Internationalisering (i18n)

### Hoe vertalen werkt

Een aanroep van `make_tool_translator(__file__)` laadt vertalingen uit een `.json`-bestand met dezelfde basisnaam in dezelfde map.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Vertaalsleutels gebruiken

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Indeling van het JSON-bestand

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

De tool-JSON bevat alleen vertalingen in andere talen dan het Engels. De `default=`-waarden in Python zijn de leidende Engelse bron en `x_search_terms_en` bevat vaste Engelse zoekwoorden. Bekijk de bestaande JSON-vertaalbestanden voor de ondersteunde taalcodes.

______________________________________________________________________

## 6. Testen en debuggen

### Syntaxiscontrole

```bash
python -m py_compile my_tool.py
```

### Controleren of de tool wordt geladen

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Foutlogboeken

Fouten tijdens het laden van tools worden naar stderr geschreven. Wordt je tool niet geladen, bekijk dan de opstartlogboeken van uag.

______________________________________________________________________

## 7. Referentievoorbeelden

### Voorbeelden van Python-tools

- `date_calc_tool.py` (`src/uagent/tools/`) — Datumberekening. Kopieer naar een externe map en pas aan.
- `calculator_tool.py` (`src/uagent/tools/`) — Rekenmachine.

### Voorbeelden van Rust-tools

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID's genereren
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Omzetten naar slugs

Kopieer de bestanden `_tool.py` en `.pyd` naar een map uit `UAGENT_EXTERNAL_TOOLS_DIRS` om ze als externe tools te gebruiken.

### Mappen voor externe tools instellen

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Meerdere mappen kun je scheiden met `:` (Linux/macOS) of `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (enkelvoud) wordt ook ondersteund voor achterwaartse compatibiliteit.
