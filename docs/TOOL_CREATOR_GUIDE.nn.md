# Rettleiing for å lage verktøy

Denne rettleiinga forklarer korleis du legg til eigne verktøy i uag **utan å endre sjølve uag**.
Dersom du vil leggje til eit verktøy direkte i kjeldetreet til uag, kan du sjå [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Innhaldsliste

0. [Snøggstart: kommandoen som lagar ein mal](#0-snøggstart-kommandoen-som-lagar-ein-mal)
1. [Grunnstrukturen til eit verktøy](#1-grunnstrukturen-til-eit-verktøy)
1. [Lage eit Python-verktøy](#2-lage-eit-python-verktøy)
1. [Lage eit verktøy med Rust og Python](#3-lage-eit-verktøy-med-rust-og-python)
1. [Referanse for TOOL_SPEC](#4-referanse-for-tool_spec)
1. [Internasjonalisering (i18n)](#5-internasjonalisering-i18n)
1. [Testing og feilsøking](#6-testing-og-feilsøking)
1. [Referansedøme](#7-referansedøme)

______________________________________________________________________

## 0. Snøggstart: kommandoen som lagar ein mal

Den enklaste måten å lage eit nytt verktøy på er å bruke kommandoen **`:tools create`** i CLI-leieteksten. Han genererer grunnfilene automatisk.

### Bruk

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Påkravd | Skildring |
|----------|----------|-------------|
| `<name>` | Ja | Namnet på verktøyet (t.d. `my_search`, `file_processor`) |
| `--lang` | Nei | `python` (standard) eller `rust` |
| `--description` | Nei | Kort skildring av verktøyet |
| `--output-dir` | Nei | Utdatakatalog (standard: den første stigen i `UAGENT_EXTERNAL_TOOLS_DIRS`, eller gjeldande katalog) |

### Døme

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Kva som vert generert

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementeringa av verktøyet med `TOOL_SPEC` og `run_tool()`
- `<name>_tool.json` — Mal for i18n-omsetjingar

Begge filene er klare til bruk. Legg dei i ein katalog frå `UAGENT_EXTERNAL_TOOLS_DIRS`, og start agenten på nytt (eller køyr `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-prosjektkatalog med `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-omslag som lastar den kompilerte `.pyd`

Bygg og installer når malen er oppretta:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Legg deretter `<name>_tool.py` og den bygde `.pyd` i ein katalog frå `UAGENT_EXTERNAL_TOOLS_DIRS`, og start agenten på nytt.

______________________________________________________________________

## 1. Grunnstrukturen til eit verktøy

Eit verktøy består av desse elementa:

| Element | Påkravd | Skildring |
|---------|----------|-------------|
| `TOOL_SPEC` | Ja | Dictionary som definerer namnet, skildringa og parametrane til verktøyet |
| `run_tool(args)` | Ja | Funksjon som vert køyrd når verktøyet vert kalla. `args` er ein dict, og returverdien er ein streng. |
| i18n JSON | Tilrådd | JSON-fil med omsetjingar (same basisnamn, `<name>_tool.json`) |

### Eit minimalt Python-verktøy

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

## 2. Lage eit Python-verktøy

### Framgangsmåte

1. **Set miljøvariabelen `UAGENT_EXTERNAL_TOOLS_DIRS`** (dersom han ikkje alt er sett)

   Døme:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Fleire katalogar vert skilde med `:` (Linux/macOS) eller `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (eintal) er òg støtta av omsyn til bakoverkompatibilitet.

1. **Opprett ei Python-fil**

   Du kan velje filnamnet fritt, men forma `<name>_tool.py` er tilrådd (t.d. `my_tool.py`).

1. **Implementer dei påkravde elementa**

   - Dictionaryen `TOOL_SPEC`
   - Funksjonen `run_tool(args)`
   - Eventuelt ei i18n-JSON-fil

1. **Start agenten på nytt** (eller køyr verktøyet `system_reload`)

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

Sjå [del 5](#5-internasjonalisering-i18n) for detaljar om i18n.

______________________________________________________________________

## 3. Lage eit verktøy med Rust og Python

Ei Rust-implementering er ideell for oppgåver der ytinga er kritisk (tung databehandling, kryptografi, filbehandling osb.).
uag kan laste ferdigbygde `.pyd`-filer direkte, så **sluttbrukarar treng ikkje `pip install`**.

### Oppbygginga av verktøyet

Eit Rust-verktøy består av desse filene:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Ved distribusjon legg du filene `_tool.py` + `_tool.json` + `.pyd` i ein katalog frå `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Framgangsmåte

#### Steg 1: Opprett Rust-prosjektet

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

**Viktige punkt:**

- Gjer funksjonar tilgjengelege med `#[pyfunction(name = "run_<name>")]`
- Returtypen er `PyResult<String>`
- Namnet på `#[pymodule]`-funksjonen må vere det same som crate-namnet (`my_rust_tools`)

#### Steg 3: Bygg

```bash
cd my_rust_tool
cargo build --release
```

Windows: gje `target/release/my_rust_tools.dll` det nye namnet `my_rust_tools.pyd`
Linux: gje `target/release/libmy_rust_tools.so` det nye namnet `my_rust_tools.so`
macOS: gje `target/release/libmy_rust_tools.dylib` det nye namnet `my_rust_tools.so`

Eller med maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Steg 4: Opprett Python-omslaget

Opprett `my_rust_tool.py` i ein katalog frå `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Søkjerekkjefølgja til `load_rust_pyd()`:**

1. Leitar etter `<module_name>.pyd` (eller `.so`) i same katalog som `.py`-fila til omslaget
1. Brukar elles ein modul som er installert med pip

#### Steg 5: Distribusjon

Berre desse 3 filene er nødvendige. Sluttbrukarar treng **ikkje** å køyre `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Merknader

- **Berre ved bygging:** Rust-verktøykjeda og `maturin` er påkravde
  ```bash
  pip install maturin
  ```
- Namnet på Rust-craten (`[lib] name`, `Cargo.toml`) må vere det same som det første argumentet til `load_rust_pyd()`
- Filnamna til omslaget og `.pyd`-fila kan vere ulike så lenge filene ligg i same katalog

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

### Eigenskapar

| Felt | Type | Skildring |
|-------|------|-------------|
| `type` | str | Alltid `"function"` |
| `x_build` | str | `"rust"` for Rust-implementering (vert utelate for Python) |
| `tool_level` | int | 0=aktivert, 1=på vilkår (standard), -1=deaktivert |
| `x_parallel_safe` | bool | Om uavhengige kall kan køyre samtidig |
| `function.name` | str | **Påkravd**. Namnet på verktøyet (små bokstavar + siffer + understrek) |
| `function.description` | str | **Påkravd**. Skildring |
| `function.x_search_terms` | list[str] | Søkjeord med i18n-støtte (vert omslutta med `_(...)`) |
| `function.x_search_terms_en` | list[str] | Faste engelske søkjeord |
| `function.parameters` | dict | Parameterdefinisjon (OpenAI-formatet for function calling) |

______________________________________________________________________

## 5. Internasjonalisering (i18n)

### Slik fungerer omsetjinga

Eit kall til `make_tool_translator(__file__)` lastar omsetjingar frå ei `.json`-fil med same basisnamn i same katalog.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Bruke omsetjingsnøklar

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formatet på JSON-fila

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON-fila til verktøyet inneheld berre omsetjingar til andre språk enn engelsk. Verdiane i `default=` i Python er den gjeldande engelske kjelda, og `x_search_terms_en` inneheld faste engelske søkjeord. Sjå dei eksisterande JSON-filene med omsetjingar for språkkodane som er støtta.

______________________________________________________________________

## 6. Testing og feilsøking

### Syntakskontroll

```bash
python -m py_compile my_tool.py
```

### Kontrollere at verktøyet vert lasta

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Feilloggar

Feil under lasting av verktøy vert skrivne til stderr. Dersom verktøyet ditt ikkje vert lasta, kan du sjå i oppstartsloggane til uag.

______________________________________________________________________

## 7. Referansedøme

### Døme på Python-verktøy

- `date_calc_tool.py` (`src/uagent/tools/`) — Datoutrekning. Kopier til ein ekstern katalog og tilpass.
- `calculator_tool.py` (`src/uagent/tools/`) — Kalkulator.

### Døme på Rust-verktøy

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generering av UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Konvertering til slug

Kopier filene `_tool.py` og `.pyd` til ein katalog frå `UAGENT_EXTERNAL_TOOLS_DIRS` for å bruke dei som eksterne verktøy.

### Setje opp katalogar for eksterne verktøy

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Fleire katalogar vert skilde med `:` (Linux/macOS) eller `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (eintal) er òg støtta av omsyn til bakoverkompatibilitet.
