# Ghid pentru crearea instrumentelor

Acest ghid explică cum poți adăuga propriile instrumente în uag **fără a modifica uag în sine**.
Dacă vrei să adaugi un instrument direct în arborele surselor uag, consultă [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Cuprins

0. [Pornire rapidă: comanda de generare](#0-pornire-rapidă-comanda-de-generare)
1. [Structura de bază a unui instrument](#1-structura-de-bază-a-unui-instrument)
1. [Crearea unui instrument Python](#2-crearea-unui-instrument-python)
1. [Crearea unui instrument Rust + Python](#3-crearea-unui-instrument-rust--python)
1. [Referință TOOL_SPEC](#4-referință-tool_spec)
1. [Internaționalizare (i18n)](#5-internaționalizare-i18n)
1. [Testare și depanare](#6-testare-și-depanare)
1. [Exemple de referință](#7-exemple-de-referință)

______________________________________________________________________

## 0. Pornire rapidă: comanda de generare

Cel mai simplu mod de a crea un instrument nou este comanda **`:tools create`** din promptul CLI. Aceasta generează automat fișierele de bază.

### Utilizare

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Obligatoriu | Descriere |
|----------|----------|-------------|
| `<name>` | Da | Numele instrumentului (de ex. `my_search`, `file_processor`) |
| `--lang` | Nu | `python` (implicit) sau `rust` |
| `--description` | Nu | Scurtă descriere a instrumentului |
| `--output-dir` | Nu | Directorul de ieșire (implicit: prima cale din `UAGENT_EXTERNAL_TOOLS_DIRS` sau directorul curent) |

### Exemple

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Ce se generează

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementarea instrumentului cu `TOOL_SPEC` și `run_tool()`
- `<name>_tool.json` — Șablon pentru traducerile i18n

Ambele fișiere sunt gata de utilizare. Pune-le într-un director din `UAGENT_EXTERNAL_TOOLS_DIRS` și repornește agentul (sau rulează `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Directorul proiectului Cargo cu `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Wrapper Python care încarcă fișierul `.pyd` compilat

După generare, compilează și instalează:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Apoi pune `<name>_tool.py` și fișierul `.pyd` compilat într-un director din `UAGENT_EXTERNAL_TOOLS_DIRS` și repornește agentul.

______________________________________________________________________

## 1. Structura de bază a unui instrument

Un instrument este format din următoarele elemente:

| Element | Obligatoriu | Descriere |
|---------|----------|-------------|
| `TOOL_SPEC` | Da | Dicționar care definește numele, descrierea și parametrii instrumentului |
| `run_tool(args)` | Da | Funcție executată când instrumentul este apelat. `args` este un dicționar, iar valoarea returnată este un șir de caractere. |
| i18n JSON | Recomandat | Fișier JSON cu traduceri (același nume de bază, `<name>_tool.json`) |

### Instrument Python minimal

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

## 2. Crearea unui instrument Python

### Pași

1. **Setează variabila de mediu `UAGENT_EXTERNAL_TOOLS_DIRS`** (dacă nu este deja setată)

   Exemplu:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Mai multe directoare pot fi separate prin `:` (Linux/macOS) sau `;` (Windows). Pentru compatibilitate cu versiunile anterioare, este acceptată și `UAGENT_EXTERNAL_TOOLS_DIR` (la singular).

1. **Creează un fișier Python**

   Numele fișierului este la alegere, dar se recomandă forma `<name>_tool.py` (de ex. `my_tool.py`).

1. **Implementează elementele obligatorii**

   - Dicționarul `TOOL_SPEC`
   - Funcția `run_tool(args)`
   - Opțional, un fișier JSON i18n

1. **Repornește agentul** (sau rulează instrumentul `system_reload`)

### Șablon complet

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

Consultă [secțiunea 5](#5-internaționalizare-i18n) pentru detalii despre i18n.

______________________________________________________________________

## 3. Crearea unui instrument Rust + Python

O implementare în Rust este ideală pentru sarcini în care performanța este critică (prelucrare intensivă de date, criptografie, prelucrare de fișiere etc.).
uag poate încărca direct fișiere `.pyd` precompilate, așa că **utilizatorii finali nu au nevoie de `pip install`**.

### Structura instrumentului

Un instrument Rust este format din următoarele fișiere:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Pentru distribuire, pune fișierele `_tool.py` + `_tool.json` + `.pyd` într-un director din `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Pași

#### Pasul 1: Creează proiectul Rust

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

#### Pasul 2: Implementarea în Rust (src/lib.rs)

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

**Puncte cheie:**

- Expune funcțiile cu `#[pyfunction(name = "run_<name>")]`
- Tipul returnat este `PyResult<String>`
- Numele funcției `#[pymodule]` trebuie să coincidă cu numele crate-ului (`my_rust_tools`)

#### Pasul 3: Compilează

```bash
cd my_rust_tool
cargo build --release
```

Windows: redenumește `target/release/my_rust_tools.dll` în `my_rust_tools.pyd`
Linux: redenumește `target/release/libmy_rust_tools.so` în `my_rust_tools.so`
macOS: redenumește `target/release/libmy_rust_tools.dylib` în `my_rust_tools.so`

Sau cu maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Pasul 4: Creează wrapperul Python

Creează `my_rust_tool.py` într-un director din `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Ordinea de căutare pentru `load_rust_pyd()`:**

1. Caută `<module_name>.pyd` (sau `.so`) în același director cu fișierul `.py` al wrapperului
1. Dacă nu îl găsește, folosește un modul instalat cu pip

#### Pasul 5: Distribuire

Sunt necesare doar aceste 3 fișiere. Utilizatorii finali **nu** au nevoie de `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Observații

- **Doar la compilare:** sunt necesare setul de instrumente Rust și `maturin`
  ```bash
  pip install maturin
  ```
- Numele crate-ului Rust (`[lib] name`, `Cargo.toml`) trebuie să coincidă cu primul argument al `load_rust_pyd()`
- Numele wrapperului și cel al fișierului `.pyd` pot fi diferite, cu condiția ca ambele fișiere să fie în același director

______________________________________________________________________

## 4. Referință TOOL_SPEC

### Structura de bază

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

### Proprietăți

| Câmp | Tip | Descriere |
|-------|------|-------------|
| `type` | str | Întotdeauna `"function"` |
| `x_build` | str | `"rust"` pentru implementarea în Rust (se omite pentru Python) |
| `tool_level` | int | 0=activat, 1=condiționat (implicit), -1=dezactivat |
| `x_parallel_safe` | bool | Dacă apelurile independente pot rula simultan |
| `function.name` | str | **Obligatoriu**. Numele instrumentului (litere mici + cifre + liniuță de subliniere) |
| `function.description` | str | **Obligatoriu**. Descriere |
| `function.x_search_terms` | list[str] | Cuvinte cheie de căutare cu suport i18n (se încadrează în `_(...)`) |
| `function.x_search_terms_en` | list[str] | Cuvinte cheie de căutare fixe în engleză |
| `function.parameters` | dict | Definiția parametrilor (formatul function calling de la OpenAI) |

______________________________________________________________________

## 5. Internaționalizare (i18n)

### Mecanismul de traducere

Apelul `make_tool_translator(__file__)` încarcă traducerile dintr-un fișier `.json` cu același nume de bază din același director.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Utilizarea cheilor de traducere

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formatul fișierului JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Fișierul JSON al instrumentului conține doar traduceri în alte limbi decât engleza. Valorile `default=` din Python sunt sursa oficială în engleză, iar `x_search_terms_en` conține cuvinte cheie de căutare fixe în engleză. Consultă fișierele JSON de traducere existente pentru codurile de limbă acceptate.

______________________________________________________________________

## 6. Testare și depanare

### Verificarea sintaxei

```bash
python -m py_compile my_tool.py
```

### Verificarea încărcării instrumentului

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Jurnale de erori

Erorile apărute la încărcarea instrumentelor sunt afișate în stderr. Dacă instrumentul tău nu este încărcat, verifică jurnalele de pornire ale uag.

______________________________________________________________________

## 7. Exemple de referință

### Exemple de instrumente Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Calcul cu date calendaristice. Copiază-l într-un director extern și personalizează-l.
- `calculator_tool.py` (`src/uagent/tools/`) — Calculator.

### Exemple de instrumente Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generare de UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Conversie în slug

Copiază fișierele `_tool.py` și `.pyd` într-un director din `UAGENT_EXTERNAL_TOOLS_DIRS` pentru a le folosi ca instrumente externe.

### Configurarea directoarelor pentru instrumente externe

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Mai multe directoare pot fi separate prin `:` (Linux/macOS) sau `;` (Windows). Pentru compatibilitate cu versiunile anterioare, este acceptată și `UAGENT_EXTERNAL_TOOLS_DIR` (la singular).
