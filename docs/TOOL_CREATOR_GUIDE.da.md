# Guide til oprettelse af værktøjer

Denne guide forklarer, hvordan du tilføjer dine egne værktøjer til uag **uden at ændre selve uag**.
Hvis du vil tilføje et værktøj direkte i uags kildetræ, så se
[DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Indholdsfortegnelse

0. [Hurtig start: Kommandoen til at oprette en skabelon](#0-hurtig-start-kommandoen-til-at-oprette-en-skabelon)
1. [Et værktøjs grundstruktur](#1-et-værktøjs-grundstruktur)
1. [Opret et Python-værktøj](#2-opret-et-python-værktøj)
1. [Opret et værktøj med Rust og Python](#3-opret-et-værktøj-med-rust-og-python)
1. [Reference til TOOL_SPEC](#4-reference-til-tool_spec)
1. [Internationalisering (i18n)](#5-internationalisering-i18n)
1. [Test og fejlfinding](#6-test-og-fejlfinding)
1. [Referenceeksempler](#7-referenceeksempler)

______________________________________________________________________

## 0. Hurtig start: Kommandoen til at oprette en skabelon

Den nemmeste måde at oprette et nyt værktøj på er at bruge kommandoen **`:tools create`**
ved CLI-prompten. Den genererer automatisk grundfilerne.

### Brug

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Påkrævet | Beskrivelse |
|----------|----------|-------------|
| `<name>` | Ja | Værktøjets navn (f.eks. `my_search`, `file_processor`) |
| `--lang` | Nej | `python` (standard) eller `rust` |
| `--description` | Nej | Kort beskrivelse af værktøjet |
| `--output-dir` | Nej | Outputmappe (standard: den første sti i `UAGENT_EXTERNAL_TOOLS_DIRS` eller den aktuelle mappe) |

### Eksempler

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Hvad der genereres

**Python (`--lang python`)**:

- `<name>_tool.py` — Værktøjets implementering med `TOOL_SPEC` og `run_tool()`
- `<name>_tool.json` — Skabelon til i18n-oversættelser

Begge filer er klar til brug. Læg dem i en mappe fra `UAGENT_EXTERNAL_TOOLS_DIRS`,
og genstart agenten (eller kør `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-projektmappe med `Cargo.toml`, `pyproject.toml` og `src/lib.rs`
- `<name>_tool.py` — Python-wrapper, der indlæser den kompilerede `.pyd`

Når skabelonen er oprettet, skal du bygge og installere:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Læg derefter `<name>_tool.py` og den byggede `.pyd` i en mappe fra
`UAGENT_EXTERNAL_TOOLS_DIRS`, og genstart agenten.

______________________________________________________________________

## 1. Et værktøjs grundstruktur

Et værktøj består af følgende elementer:

| Element | Påkrævet | Beskrivelse |
|---------|----------|-------------|
| `TOOL_SPEC` | Ja | Dictionary, der definerer værktøjets navn, beskrivelse og parametre |
| `run_tool(args)` | Ja | Funktion, der udføres, når værktøjet kaldes. `args` er en dict, og returværdien er en streng. |
| i18n-JSON | Anbefales | JSON-fil med oversættelser (samme basisnavn, `<name>_tool.json`) |

### Et minimalt Python-værktøj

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

## 2. Opret et Python-værktøj

### Fremgangsmåde

1. **Angiv miljøvariablen `UAGENT_EXTERNAL_TOOLS_DIRS`** (hvis den ikke allerede er angivet)

   Eksempel:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Flere mapper adskilles med `:` (Linux/macOS) eller `;` (Windows).
   `UAGENT_EXTERNAL_TOOLS_DIR` (ental) understøttes også af hensyn til bagudkompatibilitet.

1. **Opret en Python-fil**

   Du kan frit vælge filnavnet, men navngivningen `<name>_tool.py` anbefales (f.eks. `my_tool.py`).

1. **Implementer de påkrævede elementer**

   - Dictionaryen `TOOL_SPEC`
   - Funktionen `run_tool(args)`
   - Eventuelt en i18n-JSON-fil

1. **Genstart agenten** (eller kør værktøjet `system_reload`)

### Komplet skabelon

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

Se [afsnit 5](#5-internationalisering-i18n) for detaljer om i18n.

______________________________________________________________________

## 3. Opret et værktøj med Rust og Python

En Rust-implementering er ideel til opgaver, hvor ydeevnen er afgørende (tung databehandling, kryptografi, filbehandling osv.).
uag kan indlæse færdigbyggede `.pyd`-filer direkte, så **slutbrugere behøver ikke `pip install`**.

### Værktøjets struktur

Et Rust-værktøj består af følgende filer:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Ved distribution skal du lægge filerne `_tool.py` + `_tool.json` + `.pyd` i
en mappe fra `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Fremgangsmåde

#### Trin 1: Opret Rust-projektet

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

#### Trin 2: Rust-implementering (src/lib.rs)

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

**Vigtige punkter:**

- Gør funktioner tilgængelige med `#[pyfunction(name = "run_<name>")]`
- Returtypen er `PyResult<String>`
- Navnet på `#[pymodule]`-funktionen skal være det samme som crate-navnet (`my_rust_tools`)

#### Trin 3: Byg

```bash
cd my_rust_tool
cargo build --release
```

Windows: omdøb `target/release/my_rust_tools.dll` til `my_rust_tools.pyd`
Linux: omdøb `target/release/libmy_rust_tools.so` til `my_rust_tools.so`
macOS: omdøb `target/release/libmy_rust_tools.dylib` til `my_rust_tools.so`

Eller med maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Trin 4: Opret Python-wrapperen

Opret `my_rust_tool.py` i en mappe fra `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Den rækkefølge, `load_rust_pyd()` søger i:**

1. Leder efter `<module_name>.pyd` (eller `.so`) i samme mappe som wrapperens `.py`
1. Bruger ellers et modul, der er installeret med pip

#### Trin 5: Distribution

Kun disse 3 filer er nødvendige. Slutbrugere behøver **ikke** køre `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Bemærkninger

- **Kun ved bygning:** Rust-værktøjskæden og `maturin` er påkrævet
  ```bash
  pip install maturin
  ```
- Rust-crate-navnet (`[lib] name` i `Cargo.toml`) skal være det samme som det første argument til `load_rust_pyd()`
- Wrapperens filnavn og `.pyd`-filens navn er uafhængige af hinanden, så længe filerne ligger i samme mappe

______________________________________________________________________

## 4. Reference til TOOL_SPEC

### Grundlæggende struktur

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

### Egenskaber

| Felt | Type | Beskrivelse |
|-------|------|-------------|
| `type` | str | Altid `"function"` |
| `x_build` | str | `"rust"` ved Rust-implementering (udelades for Python) |
| `tool_level` | int | 0=aktiveret, 1=betinget (standard), -1=deaktiveret |
| `x_parallel_safe` | bool | Om uafhængige kald må køre samtidigt |
| `function.name` | str | **Påkrævet**. Værktøjets navn (små bogstaver + cifre + understregning) |
| `function.description` | str | **Påkrævet**. Beskrivelse |
| `function.x_search_terms` | list[str] | Søgeord med i18n-understøttelse (omsluttes af `_(...)`) |
| `function.x_search_terms_en` | list[str] | Faste engelske søgeord |
| `function.parameters` | dict | Parameterdefinition (OpenAI-formatet til function calling) |

______________________________________________________________________

## 5. Internationalisering (i18n)

### Sådan fungerer oversættelser

Et kald til `make_tool_translator(__file__)` indlæser oversættelser fra en `.json`-fil
med samme basisnavn i samme mappe.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Brug af oversættelsesnøgler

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

Værktøjets JSON indeholder kun oversættelser til andre sprog end engelsk. Værdierne i Pythons `default=` er den autoritative engelske kilde, og `x_search_terms_en` indeholder faste engelske søgeord. Se de eksisterende JSON-filer med oversættelser for de understøttede sprogkoder.

______________________________________________________________________

## 6. Test og fejlfinding

### Syntakskontrol

```bash
python -m py_compile my_tool.py
```

### Kontrollér, at værktøjet indlæses

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Fejllogge

Fejl under indlæsning af værktøjer skrives til stderr. Hvis dit værktøj ikke indlæses,
så se i uags opstartslogge.

______________________________________________________________________

## 7. Referenceeksempler

### Eksempler på Python-værktøjer

- `date_calc_tool.py` (i `src/uagent/tools/`) — Datoberegning. Kopiér filen til din egen mappe, og tilpas den.
- `calculator_tool.py` (i `src/uagent/tools/`) — Lommeregner.

### Eksempler på Rust-værktøjer

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (i `src/uagent/tools_rust/`) — Generering af UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (i `src/uagent/tools_rust/`) — Konvertering til slug

Kopiér `_tool.py`- og `.pyd`-filerne til en mappe fra `UAGENT_EXTERNAL_TOOLS_DIRS` for at bruge dem som eksterne værktøjer.

### Opsætning af mapper til eksterne værktøjer

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Flere mapper adskilles med `:` (Linux/macOS) eller `;` (Windows).
`UAGENT_EXTERNAL_TOOLS_DIR` (ental) understøttes også af hensyn til bagudkompatibilitet.
