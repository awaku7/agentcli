# Guida alla creazione di strumenti

Questa guida spiega come aggiungere i tuoi strumenti a uag **senza modificare uag stesso**.
Se vuoi aggiungere uno strumento direttamente all'albero dei sorgenti di uag, consulta [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Indice

0. [Avvio rapido: il comando di generazione](#0-avvio-rapido-il-comando-di-generazione)
1. [Struttura di base di uno strumento](#1-struttura-di-base-di-uno-strumento)
1. [Creare uno strumento Python](#2-creare-uno-strumento-python)
1. [Creare uno strumento Rust + Python](#3-creare-uno-strumento-rust--python)
1. [Riferimento di TOOL_SPEC](#4-riferimento-di-tool_spec)
1. [Internazionalizzazione (i18n)](#5-internazionalizzazione-i18n)
1. [Test e debug](#6-test-e-debug)
1. [Esempi di riferimento](#7-esempi-di-riferimento)

______________________________________________________________________

## 0. Avvio rapido: il comando di generazione

Il modo più semplice per creare un nuovo strumento è usare il comando **`:tools create`** dal prompt della CLI. Genera automaticamente i file di base.

### Utilizzo

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argomento | Obbligatorio | Descrizione |
|----------|----------|-------------|
| `<name>` | Sì | Nome dello strumento (ad es. `my_search`, `file_processor`) |
| `--lang` | No | `python` (predefinito) o `rust` |
| `--description` | No | Breve descrizione dello strumento |
| `--output-dir` | No | Directory di output (predefinita: il primo percorso in `UAGENT_EXTERNAL_TOOLS_DIRS` o la directory corrente) |

### Esempi

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Che cosa viene generato

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementazione dello strumento con `TOOL_SPEC` e `run_tool()`
- `<name>_tool.json` — Modello per le traduzioni i18n

Entrambi i file sono pronti all'uso. Inseriscili in una directory di `UAGENT_EXTERNAL_TOOLS_DIRS` e riavvia l'agente (oppure esegui `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Directory del progetto Cargo con `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Wrapper Python che carica il file `.pyd` compilato

Dopo la generazione, compila e installa:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Inserisci poi `<name>_tool.py` e il file `.pyd` compilato in una directory di `UAGENT_EXTERNAL_TOOLS_DIRS` e riavvia l'agente.

______________________________________________________________________

## 1. Struttura di base di uno strumento

Uno strumento è composto dai seguenti elementi:

| Elemento | Obbligatorio | Descrizione |
|---------|----------|-------------|
| `TOOL_SPEC` | Sì | Dizionario che definisce nome, descrizione e parametri dello strumento |
| `run_tool(args)` | Sì | Funzione eseguita quando lo strumento viene chiamato. `args` è un dizionario e il valore restituito è una stringa. |
| i18n JSON | Consigliato | File JSON di traduzione (stesso nome di base, `<name>_tool.json`) |

### Strumento Python minimo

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

## 2. Creare uno strumento Python

### Passaggi

1. **Imposta la variabile d'ambiente `UAGENT_EXTERNAL_TOOLS_DIRS`** (se non è già impostata)

   Esempio:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Più directory possono essere separate da `:` (Linux/macOS) o `;` (Windows). Per retrocompatibilità è supportata anche `UAGENT_EXTERNAL_TOOLS_DIR` (al singolare).

1. **Crea un file Python**

   Il nome del file è libero, ma è consigliata la forma `<name>_tool.py` (ad es. `my_tool.py`).

1. **Implementa gli elementi obbligatori**

   - Il dizionario `TOOL_SPEC`
   - La funzione `run_tool(args)`
   - Facoltativamente, un file JSON i18n

1. **Riavvia l'agente** (oppure esegui lo strumento `system_reload`)

### Modello completo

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

Consulta la [sezione 5](#5-internazionalizzazione-i18n) per i dettagli su i18n.

______________________________________________________________________

## 3. Creare uno strumento Rust + Python

Un'implementazione in Rust è ideale per le attività in cui le prestazioni sono fondamentali (elaborazione intensiva di dati, crittografia, elaborazione di file e così via).
uag può caricare direttamente i file `.pyd` precompilati, quindi **gli utenti finali non hanno bisogno di `pip install`**.

### Struttura dello strumento

Uno strumento Rust è composto dai seguenti file:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Per la distribuzione, inserisci i file `_tool.py` + `_tool.json` + `.pyd` in una directory di `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Passaggi

#### Passaggio 1: Creare il progetto Rust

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

#### Passaggio 2: Implementazione in Rust (src/lib.rs)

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

**Punti chiave:**

- Esponi le funzioni con `#[pyfunction(name = "run_<name>")]`
- Il tipo restituito è `PyResult<String>`
- Il nome della funzione `#[pymodule]` deve corrispondere al nome del crate (`my_rust_tools`)

#### Passaggio 3: Compilare

```bash
cd my_rust_tool
cargo build --release
```

Windows: rinomina `target/release/my_rust_tools.dll` in `my_rust_tools.pyd`
Linux: rinomina `target/release/libmy_rust_tools.so` in `my_rust_tools.so`
macOS: rinomina `target/release/libmy_rust_tools.dylib` in `my_rust_tools.so`

Oppure con maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Passaggio 4: Creare il wrapper Python

Crea `my_rust_tool.py` in una directory di `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Ordine di ricerca di `load_rust_pyd()`:**

1. Cerca `<module_name>.pyd` (o `.so`) nella stessa directory del file `.py` del wrapper
1. In alternativa usa un modulo installato con pip

#### Passaggio 5: Distribuzione

Servono solo questi 3 file. Gli utenti finali **non** hanno bisogno di alcun `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Note

- **Solo in fase di compilazione:** sono necessari la toolchain Rust e `maturin`
  ```bash
  pip install maturin
  ```
- Il nome del crate Rust (`[lib] name`, `Cargo.toml`) deve corrispondere al primo argomento di `load_rust_pyd()`
- I nomi del wrapper e del file `.pyd` possono essere diversi, purché entrambi si trovino nella stessa directory

______________________________________________________________________

## 4. Riferimento di TOOL_SPEC

### Struttura di base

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

### Proprietà

| Campo | Tipo | Descrizione |
|-------|------|-------------|
| `type` | str | Sempre `"function"` |
| `x_build` | str | `"rust"` per un'implementazione in Rust (da omettere per Python) |
| `tool_level` | int | 0=attivo, 1=condizionale (predefinito), -1=disattivato |
| `x_parallel_safe` | bool | Se le chiamate indipendenti possono essere eseguite contemporaneamente |
| `function.name` | str | **Obbligatorio**. Nome dello strumento (minuscole + cifre + trattino basso) |
| `function.description` | str | **Obbligatorio**. Descrizione |
| `function.x_search_terms` | list[str] | Parole chiave di ricerca con supporto i18n (da racchiudere in `_(...)`) |
| `function.x_search_terms_en` | list[str] | Parole chiave di ricerca fisse in inglese |
| `function.parameters` | dict | Definizione dei parametri (formato function calling di OpenAI) |

______________________________________________________________________

## 5. Internazionalizzazione (i18n)

### Meccanismo di traduzione

La chiamata a `make_tool_translator(__file__)` carica le traduzioni da un file `.json` con lo stesso nome di base nella stessa directory.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Usare le chiavi di traduzione

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formato del file JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Il JSON dello strumento contiene solo le traduzioni in lingue diverse dall'inglese. I valori `default=` in Python sono la fonte inglese di riferimento e `x_search_terms_en` contiene parole chiave di ricerca fisse in inglese. Per i codici lingua supportati, consulta i file JSON di traduzione esistenti.

______________________________________________________________________

## 6. Test e debug

### Controllo della sintassi

```bash
python -m py_compile my_tool.py
```

### Verificare il caricamento dello strumento

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Log degli errori

Gli errori durante il caricamento degli strumenti vengono scritti su stderr. Se il tuo strumento non viene caricato, controlla i log di avvio di uag.

______________________________________________________________________

## 7. Esempi di riferimento

### Esempi di strumenti Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Calcolo delle date. Copialo in una directory esterna e personalizzalo.
- `calculator_tool.py` (`src/uagent/tools/`) — Calcolatrice.

### Esempi di strumenti Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generazione di UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Conversione in slug

Copia i file `_tool.py` e `.pyd` in una directory di `UAGENT_EXTERNAL_TOOLS_DIRS` per usarli come strumenti esterni.

### Configurare le directory degli strumenti esterni

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Più directory possono essere separate da `:` (Linux/macOS) o `;` (Windows). Per retrocompatibilità è supportata anche `UAGENT_EXTERNAL_TOOLS_DIR` (al singolare).
