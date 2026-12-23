# Przewodnik tworzenia narzędzi

Ten przewodnik wyjaśnia, jak dodać własne narzędzia do uag **bez modyfikowania samego uag**.
Jeśli chcesz dodać narzędzie bezpośrednio do drzewa źródeł uag, zobacz [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Spis treści

0. [Szybki start: polecenie tworzące szkielet](#0-szybki-start-polecenie-tworzące-szkielet)
1. [Podstawowa struktura narzędzia](#1-podstawowa-struktura-narzędzia)
1. [Tworzenie narzędzia w Pythonie](#2-tworzenie-narzędzia-w-pythonie)
1. [Tworzenie narzędzia w Rust + Python](#3-tworzenie-narzędzia-w-rust--python)
1. [Dokumentacja TOOL_SPEC](#4-dokumentacja-tool_spec)
1. [Internacjonalizacja (i18n)](#5-internacjonalizacja-i18n)
1. [Testowanie i debugowanie](#6-testowanie-i-debugowanie)
1. [Przykłady referencyjne](#7-przykłady-referencyjne)

______________________________________________________________________

## 0. Szybki start: polecenie tworzące szkielet

Najprostszym sposobem utworzenia nowego narzędzia jest użycie polecenia **`:tools create`** w wierszu poleceń CLI. Automatycznie generuje ono pliki podstawowe.

### Użycie

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Wymagany | Opis |
|----------|----------|-------------|
| `<name>` | Tak | Nazwa narzędzia (np. `my_search`, `file_processor`) |
| `--lang` | Nie | `python` (domyślnie) lub `rust` |
| `--description` | Nie | Krótki opis narzędzia |
| `--output-dir` | Nie | Katalog wyjściowy (domyślnie: pierwsza ścieżka z `UAGENT_EXTERNAL_TOOLS_DIRS` lub bieżący katalog) |

### Przykłady

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Co zostaje wygenerowane

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementacja narzędzia z `TOOL_SPEC` i `run_tool()`
- `<name>_tool.json` — Szablon tłumaczeń i18n

Oba pliki są gotowe do użycia. Umieść je w katalogu z `UAGENT_EXTERNAL_TOOLS_DIRS` i uruchom agenta ponownie (albo uruchom `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Katalog projektu Cargo zawierający `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Wrapper Pythona, który ładuje skompilowany plik `.pyd`

Po utworzeniu szkieletu zbuduj i zainstaluj:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Następnie umieść `<name>_tool.py` i zbudowany plik `.pyd` w katalogu z `UAGENT_EXTERNAL_TOOLS_DIRS` i uruchom agenta ponownie.

______________________________________________________________________

## 1. Podstawowa struktura narzędzia

Narzędzie składa się z następujących elementów:

| Element | Wymagany | Opis |
|---------|----------|-------------|
| `TOOL_SPEC` | Tak | Słownik określający nazwę, opis i parametry narzędzia |
| `run_tool(args)` | Tak | Funkcja wykonywana po wywołaniu narzędzia. `args` to słownik, a zwracana wartość to ciąg znaków. |
| i18n JSON | Zalecane | Plik JSON z tłumaczeniami (ta sama nazwa bazowa, `<name>_tool.json`) |

### Minimalne narzędzie w Pythonie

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

## 2. Tworzenie narzędzia w Pythonie

### Kroki

1. **Ustaw zmienną środowiskową `UAGENT_EXTERNAL_TOOLS_DIRS`** (jeśli nie jest jeszcze ustawiona)

   Przykład:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Wiele katalogów można oddzielić znakiem `:` (Linux/macOS) lub `;` (Windows). Dla zgodności wstecznej obsługiwana jest także zmienna `UAGENT_EXTERNAL_TOOLS_DIR` (w liczbie pojedynczej).

1. **Utwórz plik Pythona**

   Nazwa pliku jest dowolna, ale zalecana jest postać `<name>_tool.py` (np. `my_tool.py`).

1. **Zaimplementuj wymagane elementy**

   - Słownik `TOOL_SPEC`
   - Funkcja `run_tool(args)`
   - Opcjonalnie plik JSON i18n

1. **Uruchom agenta ponownie** (albo uruchom narzędzie `system_reload`)

### Pełny szablon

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

Szczegóły dotyczące i18n znajdziesz w [sekcji 5](#5-internacjonalizacja-i18n).

______________________________________________________________________

## 3. Tworzenie narzędzia w Rust + Python

Implementacja w języku Rust idealnie nadaje się do zadań wymagających dużej wydajności (intensywne przetwarzanie danych, kryptografia, przetwarzanie plików itp.).
uag może bezpośrednio ładować gotowe pliki `.pyd`, więc **użytkownicy końcowi nie potrzebują `pip install`**.

### Struktura narzędzia

Narzędzie w języku Rust składa się z następujących plików:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Na potrzeby dystrybucji umieść pliki `_tool.py` + `_tool.json` + `.pyd` w katalogu z `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Kroki

#### Krok 1: Utwórz projekt Rust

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

#### Krok 2: Implementacja w Rust (src/lib.rs)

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

**Najważniejsze informacje:**

- Udostępniaj funkcje za pomocą `#[pyfunction(name = "run_<name>")]`
- Typ zwracany to `PyResult<String>`
- Nazwa funkcji `#[pymodule]` musi być zgodna z nazwą crate'a (`my_rust_tools`)

#### Krok 3: Zbuduj

```bash
cd my_rust_tool
cargo build --release
```

Windows: zmień nazwę `target/release/my_rust_tools.dll` na `my_rust_tools.pyd`
Linux: zmień nazwę `target/release/libmy_rust_tools.so` na `my_rust_tools.so`
macOS: zmień nazwę `target/release/libmy_rust_tools.dylib` na `my_rust_tools.so`

Albo za pomocą maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Krok 4: Utwórz wrapper Pythona

Utwórz `my_rust_tool.py` w katalogu z `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Kolejność wyszukiwania w `load_rust_pyd()`:**

1. Szuka `<module_name>.pyd` (lub `.so`) w tym samym katalogu co plik `.py` wrappera
1. W przeciwnym razie używa modułu zainstalowanego przez pip

#### Krok 5: Dystrybucja

Potrzebne są tylko te 3 pliki. Użytkownicy końcowi **nie** potrzebują `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Uwagi

- **Tylko podczas budowania:** wymagane są narzędzia Rust i `maturin`
  ```bash
  pip install maturin
  ```
- Nazwa crate'a Rust (`[lib] name`, `Cargo.toml`) musi być zgodna z pierwszym argumentem `load_rust_pyd()`
- Nazwy wrappera i pliku `.pyd` mogą się różnić, o ile oba pliki znajdują się w tym samym katalogu

______________________________________________________________________

## 4. Dokumentacja TOOL_SPEC

### Podstawowa struktura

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

### Właściwości

| Pole | Typ | Opis |
|-------|------|-------------|
| `type` | str | Zawsze `"function"` |
| `x_build` | str | `"rust"` dla implementacji w Rust (pomiń dla Pythona) |
| `tool_level` | int | 0=włączone, 1=warunkowe (domyślnie), -1=wyłączone |
| `x_parallel_safe` | bool | Czy niezależne wywołania mogą działać równocześnie |
| `function.name` | str | **Wymagany**. Nazwa narzędzia (małe litery + cyfry + podkreślenie) |
| `function.description` | str | **Wymagany**. Opis |
| `function.x_search_terms` | list[str] | Słowa kluczowe wyszukiwania z obsługą i18n (umieść w `_(...)`) |
| `function.x_search_terms_en` | list[str] | Stałe angielskie słowa kluczowe wyszukiwania |
| `function.parameters` | dict | Definicja parametrów (format function calling OpenAI) |

______________________________________________________________________

## 5. Internacjonalizacja (i18n)

### Mechanizm tłumaczeń

Wywołanie `make_tool_translator(__file__)` ładuje tłumaczenia z pliku `.json` o tej samej nazwie bazowej w tym samym katalogu.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Używanie kluczy tłumaczeń

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Format pliku JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON narzędzia zawiera tylko tłumaczenia na języki inne niż angielski. Wartości `default=` w Pythonie są źródłem obowiązującego tekstu angielskiego, a `x_search_terms_en` zawiera stałe angielskie słowa kluczowe wyszukiwania. Obsługiwane kody języków znajdziesz w istniejących plikach JSON z tłumaczeniami.

______________________________________________________________________

## 6. Testowanie i debugowanie

### Sprawdzanie składni

```bash
python -m py_compile my_tool.py
```

### Sprawdzanie, czy narzędzie się ładuje

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Dzienniki błędów

Błędy podczas ładowania narzędzi są wypisywane na stderr. Jeśli narzędzie się nie ładuje, sprawdź dzienniki startowe uag.

______________________________________________________________________

## 7. Przykłady referencyjne

### Przykłady narzędzi w Pythonie

- `date_calc_tool.py` (`src/uagent/tools/`) — Obliczenia na datach. Skopiuj do katalogu zewnętrznego i dostosuj.
- `calculator_tool.py` (`src/uagent/tools/`) — Kalkulator.

### Przykłady narzędzi w Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generowanie UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Konwersja na slug

Skopiuj pliki `_tool.py` i `.pyd` do katalogu z `UAGENT_EXTERNAL_TOOLS_DIRS`, aby używać ich jako narzędzi zewnętrznych.

### Konfigurowanie katalogów narzędzi zewnętrznych

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Wiele katalogów można oddzielić znakiem `:` (Linux/macOS) lub `;` (Windows). Dla zgodności wstecznej obsługiwana jest także zmienna `UAGENT_EXTERNAL_TOOLS_DIR` (w liczbie pojedynczej).
