# Veiledning for å lage verktøy

Denne veiledningen forklarer hvordan du legger til dine egne verktøy i uag **uten å endre selve uag**.
Hvis du vil legge til et verktøy direkte i kildetreet til uag, kan du se [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Innholdsfortegnelse

0. [Hurtigstart: kommandoen som lager en mal](#0-hurtigstart-kommandoen-som-lager-en-mal)
1. [Grunnstrukturen til et verktøy](#1-grunnstrukturen-til-et-verktøy)
1. [Lage et Python-verktøy](#2-lage-et-python-verktøy)
1. [Lage et verktøy med Rust og Python](#3-lage-et-verktøy-med-rust-og-python)
1. [Referanse for TOOL_SPEC](#4-referanse-for-tool_spec)
1. [Internasjonalisering (i18n)](#5-internasjonalisering-i18n)
1. [Testing og feilsøking](#6-testing-og-feilsøking)
1. [Referanseeksempler](#7-referanseeksempler)

______________________________________________________________________

## 0. Hurtigstart: kommandoen som lager en mal

Den enkleste måten å lage et nytt verktøy på er å bruke kommandoen **`:tools create`** i CLI-ledeteksten. Den genererer grunnfilene automatisk.

### Bruk

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Påkrevd | Beskrivelse |
|----------|----------|-------------|
| `<name>` | Ja | Navnet på verktøyet (f.eks. `my_search`, `file_processor`) |
| `--lang` | Nei | `python` (standard) eller `rust` |
| `--description` | Nei | Kort beskrivelse av verktøyet |
| `--output-dir` | Nei | Utdatakatalog (standard: den første banen i `UAGENT_EXTERNAL_TOOLS_DIRS`, eller gjeldende katalog) |

### Eksempler

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Hva som genereres

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementeringen av verktøyet med `TOOL_SPEC` og `run_tool()`
- `<name>_tool.json` — Mal for i18n-oversettelser

Begge filene er klare til bruk. Legg dem i en katalog fra `UAGENT_EXTERNAL_TOOLS_DIRS`, og start agenten på nytt (eller kjør `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-prosjektkatalog med `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-omslag som laster den kompilerte `.pyd`

Bygg og installer når malen er opprettet:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Legg deretter `<name>_tool.py` og den bygde `.pyd` i en katalog fra `UAGENT_EXTERNAL_TOOLS_DIRS`, og start agenten på nytt.

______________________________________________________________________

## 1. Grunnstrukturen til et verktøy

Et verktøy består av følgende elementer:

| Element | Påkrevd | Beskrivelse |
|---------|----------|-------------|
| `TOOL_SPEC` | Ja | Dictionary som definerer verktøyets navn, beskrivelse og parametere |
| `run_tool(args)` | Ja | Funksjon som kjøres når verktøyet kalles. `args` er en dict, og returverdien er en streng. |
| i18n JSON | Anbefalt | JSON-fil med oversettelser (samme basisnavn, `<name>_tool.json`) |

### Et minimalt Python-verktøy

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

## 2. Lage et Python-verktøy

### Fremgangsmåte

1. **Angi miljøvariabelen `UAGENT_EXTERNAL_TOOLS_DIRS`** (hvis den ikke allerede er angitt)

   Eksempel:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Flere kataloger skilles med `:` (Linux/macOS) eller `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (entall) støttes også av hensyn til bakoverkompatibilitet.

1. **Opprett en Python-fil**

   Du kan velge filnavnet fritt, men formen `<name>_tool.py` anbefales (f.eks. `my_tool.py`).

1. **Implementer de påkrevde elementene**

   - Dictionaryen `TOOL_SPEC`
   - Funksjonen `run_tool(args)`
   - Eventuelt en i18n-JSON-fil

1. **Start agenten på nytt** (eller kjør verktøyet `system_reload`)

### Fullstendig mal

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

Se [del 5](#5-internasjonalisering-i18n) for detaljer om i18n.

______________________________________________________________________

## 3. Lage et verktøy med Rust og Python

En Rust-implementering er ideell for oppgaver der ytelsen er kritisk (tung databehandling, kryptografi, filbehandling osv.).
uag kan laste ferdigbygde `.pyd`-filer direkte, så **sluttbrukere trenger ikke `pip install`**.

### Oppbygningen av verktøyet

Et Rust-verktøy består av følgende filer:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Ved distribusjon legger du filene `_tool.py` + `_tool.json` + `.pyd` i en katalog fra `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Fremgangsmåte

#### Trinn 1: Opprett Rust-prosjektet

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

#### Trinn 2: Rust-implementering (src/lib.rs)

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

**Viktige punkter:**

- Gjør funksjoner tilgjengelige med `#[pyfunction(name = "run_<name>")]`
- Returtypen er `PyResult<String>`
- Navnet på `#[pymodule]`-funksjonen må være det samme som crate-navnet (`my_rust_tools`)

#### Trinn 3: Bygg

```bash
cd my_rust_tool
cargo build --release
```

Windows: gi `target/release/my_rust_tools.dll` det nye navnet `my_rust_tools.pyd`
Linux: gi `target/release/libmy_rust_tools.so` det nye navnet `my_rust_tools.so`
macOS: gi `target/release/libmy_rust_tools.dylib` det nye navnet `my_rust_tools.so`

Eller med maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Trinn 4: Opprett Python-omslaget

Opprett `my_rust_tool.py` i en katalog fra `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Søkerekkefølgen til `load_rust_pyd()`:**

1. Leter etter `<module_name>.pyd` (eller `.so`) i samme katalog som omslagets `.py`
1. Bruker ellers en modul som er installert med pip

#### Trinn 5: Distribusjon

Bare disse 3 filene er nødvendige. Sluttbrukere trenger **ikke** å kjøre `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Merknader

- **Bare ved bygging:** Rust-verktøykjeden og `maturin` kreves
  ```bash
  pip install maturin
  ```
- Navnet på Rust-craten (`[lib] name`, `Cargo.toml`) må være det samme som det første argumentet til `load_rust_pyd()`
- Filnavnene til omslaget og `.pyd`-filen kan være forskjellige så lenge filene ligger i samme katalog

______________________________________________________________________

## 4. Referanse for TOOL_SPEC

### Grunnstruktur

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

| Felt | Type | Beskrivelse |
|-------|------|-------------|
| `type` | str | Alltid `"function"` |
| `x_build` | str | `"rust"` for Rust-implementering (utelates for Python) |
| `tool_level` | int | 0=aktivert, 1=betinget (standard), -1=deaktivert |
| `x_parallel_safe` | bool | Om uavhengige kall kan kjøres samtidig |
| `function.name` | str | **Påkrevd**. Navnet på verktøyet (små bokstaver + sifre + understrek) |
| `function.description` | str | **Påkrevd**. Beskrivelse |
| `function.x_search_terms` | list[str] | Søkeord med i18n-støtte (omsluttes med `_(...)`) |
| `function.x_search_terms_en` | list[str] | Faste engelske søkeord |
| `function.parameters` | dict | Parameterdefinisjon (OpenAI-formatet for function calling) |

______________________________________________________________________

## 5. Internasjonalisering (i18n)

### Slik fungerer oversettelsen

Et kall til `make_tool_translator(__file__)` laster oversettelser fra en `.json`-fil med samme basisnavn i samme katalog.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Bruke oversettelsesnøkler

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formatet på JSON-filen

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Verktøyets JSON inneholder bare oversettelser til andre språk enn engelsk. Verdiene i Pythons `default=` er den gjeldende engelske kilden, og `x_search_terms_en` inneholder faste engelske søkeord. Se de eksisterende JSON-filene med oversettelser for språkkodene som støttes.

______________________________________________________________________

## 6. Testing og feilsøking

### Syntakskontroll

```bash
python -m py_compile my_tool.py
```

### Kontrollere at verktøyet lastes

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Feillogger

Feil under lasting av verktøy skrives til stderr. Hvis verktøyet ditt ikke lastes, kan du se i oppstartsloggene til uag.

______________________________________________________________________

## 7. Referanseeksempler

### Eksempler på Python-verktøy

- `date_calc_tool.py` (`src/uagent/tools/`) — Datoberegning. Kopier til en ekstern katalog og tilpass.
- `calculator_tool.py` (`src/uagent/tools/`) — Kalkulator.

### Eksempler på Rust-verktøy

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generering av UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Konvertering til slug

Kopier filene `_tool.py` og `.pyd` til en katalog fra `UAGENT_EXTERNAL_TOOLS_DIRS` for å bruke dem som eksterne verktøy.

### Sette opp kataloger for eksterne verktøy

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Flere kataloger skilles med `:` (Linux/macOS) eller `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (entall) støttes også av hensyn til bakoverkompatibilitet.
