# Průvodce tvorbou nástrojů

Tento průvodce vysvětluje, jak do uag přidat vlastní nástroje **bez úprav samotného uag**.
Pokud chcete nástroj přidat přímo do zdrojového stromu uag, podívejte se na [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Obsah

0. [Rychlý start: příkaz pro vytvoření kostry](#0-rychlý-start-příkaz-pro-vytvoření-kostry)
1. [Základní struktura nástroje](#1-základní-struktura-nástroje)
1. [Vytvoření nástroje v Pythonu](#2-vytvoření-nástroje-v-pythonu)
1. [Vytvoření nástroje v Rustu a Pythonu](#3-vytvoření-nástroje-v-rustu-a-pythonu)
1. [Referenční popis TOOL_SPEC](#4-referenční-popis-tool_spec)
1. [Internacionalizace (i18n)](#5-internacionalizace-i18n)
1. [Testování a ladění](#6-testování-a-ladění)
1. [Referenční příklady](#7-referenční-příklady)

______________________________________________________________________

## 0. Rychlý start: příkaz pro vytvoření kostry

Nejjednodušší způsob, jak vytvořit nový nástroj, je použít příkaz **`:tools create`** v příkazovém řádku CLI. Základní soubory vygeneruje automaticky.

### Použití

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Povinné | Popis |
|----------|----------|-------------|
| `<name>` | Ano | Název nástroje (např. `my_search`, `file_processor`) |
| `--lang` | Ne | `python` (výchozí) nebo `rust` |
| `--description` | Ne | Krátký popis nástroje |
| `--output-dir` | Ne | Výstupní adresář (výchozí: první cesta v `UAGENT_EXTERNAL_TOOLS_DIRS`, nebo aktuální adresář) |

### Příklady

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Co se vygeneruje

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementace nástroje s `TOOL_SPEC` a `run_tool()`
- `<name>_tool.json` — Šablona překladů i18n

Oba soubory jsou připravené k použití. Umístěte je do adresáře z `UAGENT_EXTERNAL_TOOLS_DIRS` a restartujte agenta (nebo spusťte `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Adresář projektu Cargo obsahující `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Pythonový wrapper, který načte zkompilovaný soubor `.pyd`

Po vytvoření kostry proveďte sestavení a instalaci:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Potom umístěte `<name>_tool.py` a sestavený soubor `.pyd` do adresáře z `UAGENT_EXTERNAL_TOOLS_DIRS` a restartujte agenta.

______________________________________________________________________

## 1. Základní struktura nástroje

Nástroj se skládá z těchto prvků:

| Prvek | Povinné | Popis |
|---------|----------|-------------|
| `TOOL_SPEC` | Ano | Slovník definující název, popis a parametry nástroje |
| `run_tool(args)` | Ano | Funkce, která se provede při zavolání nástroje. `args` je slovník a návratová hodnota je řetězec. |
| i18n JSON | Doporučeno | Soubor JSON s překlady (stejný základní název, `<name>_tool.json`) |

### Minimální nástroj v Pythonu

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

## 2. Vytvoření nástroje v Pythonu

### Postup

1. **Nastavte proměnnou prostředí `UAGENT_EXTERNAL_TOOLS_DIRS`** (pokud ještě není nastavena)

   Příklad:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Více adresářů lze oddělit znakem `:` (Linux/macOS) nebo `;` (Windows). Kvůli zpětné kompatibilitě je podporována i proměnná `UAGENT_EXTERNAL_TOOLS_DIR` (v jednotném čísle).

1. **Vytvořte soubor v Pythonu**

   Název souboru je libovolný, ale doporučuje se tvar `<name>_tool.py` (např. `my_tool.py`).

1. **Implementujte povinné prvky**

   - Slovník `TOOL_SPEC`
   - Funkce `run_tool(args)`
   - Volitelně soubor JSON pro i18n

1. **Restartujte agenta** (nebo spusťte nástroj `system_reload`)

### Úplná šablona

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

Podrobnosti o i18n najdete v [části 5](#5-internacionalizace-i18n).

______________________________________________________________________

## 3. Vytvoření nástroje v Rustu a Pythonu

Implementace v Rustu je ideální pro úlohy náročné na výkon (rozsáhlé zpracování dat, kryptografie, zpracování souborů atd.).
uag umí předem sestavené soubory `.pyd` načítat přímo, takže **koncoví uživatelé nepotřebují `pip install`**.

### Struktura nástroje

Nástroj v Rustu se skládá z těchto souborů:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Pro distribuci umístěte soubory `_tool.py` + `_tool.json` + `.pyd` do adresáře z `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Postup

#### Krok 1: Vytvořte projekt v Rustu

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

#### Krok 2: Implementace v Rustu (src/lib.rs)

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

**Důležité body:**

- Funkce zpřístupněte pomocí `#[pyfunction(name = "run_<name>")]`
- Návratový typ je `PyResult<String>`
- Název funkce `#[pymodule]` se musí shodovat s názvem cratu (`my_rust_tools`)

#### Krok 3: Sestavte

```bash
cd my_rust_tool
cargo build --release
```

Windows: přejmenujte `target/release/my_rust_tools.dll` na `my_rust_tools.pyd`
Linux: přejmenujte `target/release/libmy_rust_tools.so` na `my_rust_tools.so`
macOS: přejmenujte `target/release/libmy_rust_tools.dylib` na `my_rust_tools.so`

Nebo pomocí nástroje maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Krok 4: Vytvořte pythonový wrapper

Vytvořte `my_rust_tool.py` v adresáři z `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Pořadí hledání funkce `load_rust_pyd()`:**

1. Hledá `<module_name>.pyd` (nebo `.so`) ve stejném adresáři jako soubor `.py` wrapperu
1. Jinak použije modul nainstalovaný pomocí pip

#### Krok 5: Distribuce

Potřeba jsou jen tyto 3 soubory. Koncoví uživatelé **nepotřebují** žádný `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Poznámky

- **Pouze při sestavování:** je potřeba sada nástrojů Rust a `maturin`
  ```bash
  pip install maturin
  ```
- Název cratu v Rustu (`[lib] name`, `Cargo.toml`) se musí shodovat s prvním argumentem funkce `load_rust_pyd()`
- Názvy wrapperu a souboru `.pyd` se mohou lišit, pokud jsou oba soubory ve stejném adresáři

______________________________________________________________________

## 4. Referenční popis TOOL_SPEC

### Základní struktura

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

### Vlastnosti

| Pole | Typ | Popis |
|-------|------|-------------|
| `type` | str | Vždy `"function"` |
| `x_build` | str | `"rust"` pro implementaci v Rustu (u Pythonu vynechte) |
| `tool_level` | int | 0=povoleno, 1=podmíněně (výchozí), -1=zakázáno |
| `x_parallel_safe` | bool | Zda mohou nezávislá volání běžet souběžně |
| `function.name` | str | **Povinné**. Název nástroje (malá písmena + číslice + podtržítko) |
| `function.description` | str | **Povinné**. Popis |
| `function.x_search_terms` | list[str] | Klíčová slova pro hledání s podporou i18n (obalte pomocí `_(...)`) |
| `function.x_search_terms_en` | list[str] | Pevná anglická klíčová slova pro hledání |
| `function.parameters` | dict | Definice parametrů (formát function calling od OpenAI) |

______________________________________________________________________

## 5. Internacionalizace (i18n)

### Jak překlady fungují

Volání `make_tool_translator(__file__)` načte překlady ze souboru `.json` se stejným základním názvem ve stejném adresáři.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Použití překladových klíčů

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formát souboru JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON nástroje obsahuje pouze překlady do jiných jazyků než angličtiny. Hodnoty `default=` v Pythonu jsou závazným anglickým zdrojem a `x_search_terms_en` obsahuje pevná anglická klíčová slova pro hledání. Podporované kódy jazyků najdete v existujících souborech JSON s překlady.

______________________________________________________________________

## 6. Testování a ladění

### Kontrola syntaxe

```bash
python -m py_compile my_tool.py
```

### Ověření načtení nástroje

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Protokoly chyb

Chyby při načítání nástrojů se vypisují na stderr. Pokud se váš nástroj nenačte, zkontrolujte protokoly spuštění uag.

______________________________________________________________________

## 7. Referenční příklady

### Příklady nástrojů v Pythonu

- `date_calc_tool.py` (`src/uagent/tools/`) — Výpočty s daty. Zkopírujte do externího adresáře a upravte.
- `calculator_tool.py` (`src/uagent/tools/`) — Kalkulačka.

### Příklady nástrojů v Rustu

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generování UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Převod na slug

Zkopírujte soubory `_tool.py` a `.pyd` do adresáře z `UAGENT_EXTERNAL_TOOLS_DIRS` a používejte je jako externí nástroje.

### Nastavení adresářů externích nástrojů

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Více adresářů lze oddělit znakem `:` (Linux/macOS) nebo `;` (Windows). Kvůli zpětné kompatibilitě je podporována i proměnná `UAGENT_EXTERNAL_TOOLS_DIR` (v jednotném čísle).
