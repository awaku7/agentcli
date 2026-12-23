# Leitfaden zum Erstellen von Tools

Dieser Leitfaden erklärt, wie du uag eigene Tools hinzufügst, **ohne uag selbst zu verändern**.
Wenn du ein Tool direkt in den Quellbaum von uag aufnehmen möchtest, siehe [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Inhaltsverzeichnis

0. [Schnellstart: Befehl zum Erzeugen eines Grundgerüsts](#0-schnellstart-befehl-zum-erzeugen-eines-grundgerüsts)
1. [Grundstruktur eines Tools](#1-grundstruktur-eines-tools)
1. [Ein Python-Tool erstellen](#2-ein-python-tool-erstellen)
1. [Ein Tool mit Rust und Python erstellen](#3-ein-tool-mit-rust-und-python-erstellen)
1. [TOOL_SPEC-Referenz](#4-tool_spec-referenz)
1. [Internationalisierung (i18n)](#5-internationalisierung-i18n)
1. [Testen und Debuggen](#6-testen-und-debuggen)
1. [Referenzbeispiele](#7-referenzbeispiele)

______________________________________________________________________

## 0. Schnellstart: Befehl zum Erzeugen eines Grundgerüsts

Am einfachsten erstellst du ein neues Tool mit dem Befehl **`:tools create`** an der CLI-Eingabeaufforderung. Er erzeugt die Grunddateien automatisch.

### Verwendung

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Erforderlich | Beschreibung |
|----------|----------|-------------|
| `<name>` | Ja | Name des Tools (z. B. `my_search`, `file_processor`) |
| `--lang` | Nein | `python` (Standard) oder `rust` |
| `--description` | Nein | Kurze Beschreibung des Tools |
| `--output-dir` | Nein | Ausgabeverzeichnis (Standard: erster Pfad in `UAGENT_EXTERNAL_TOOLS_DIRS` oder das aktuelle Verzeichnis) |

### Beispiele

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Was erzeugt wird

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementierung des Tools mit `TOOL_SPEC` und `run_tool()`
- `<name>_tool.json` — Vorlage für i18n-Übersetzungen

Beide Dateien sind sofort einsatzbereit. Lege sie in einem Verzeichnis aus `UAGENT_EXTERNAL_TOOLS_DIRS` ab und starte den Agenten neu (oder führe `system_reload` aus).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-Projektverzeichnis mit `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-Wrapper, der die kompilierte `.pyd`-Datei lädt

Nach dem Erzeugen des Grundgerüsts bauen und installieren:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Lege anschließend `<name>_tool.py` und die gebaute `.pyd`-Datei in einem Verzeichnis aus `UAGENT_EXTERNAL_TOOLS_DIRS` ab und starte den Agenten neu.

______________________________________________________________________

## 1. Grundstruktur eines Tools

Ein Tool besteht aus den folgenden Elementen:

| Element | Erforderlich | Beschreibung |
|---------|----------|-------------|
| `TOOL_SPEC` | Ja | Dictionary, das Name, Beschreibung und Parameter des Tools definiert |
| `run_tool(args)` | Ja | Funktion, die beim Aufruf des Tools ausgeführt wird. `args` ist ein Dict, der Rückgabewert ist ein String. |
| i18n JSON | Empfohlen | JSON-Datei mit Übersetzungen (gleicher Basisname, `<name>_tool.json`) |

### Minimales Python-Tool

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

## 2. Ein Python-Tool erstellen

### Schritte

1. **Setze die Umgebungsvariable `UAGENT_EXTERNAL_TOOLS_DIRS`** (falls noch nicht geschehen)

   Beispiel:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Mehrere Verzeichnisse werden mit `:` (Linux/macOS) oder `;` (Windows) getrennt. Aus Gründen der Abwärtskompatibilität wird auch `UAGENT_EXTERNAL_TOOLS_DIR` (Singular) unterstützt.

1. **Erstelle eine Python-Datei**

   Der Dateiname ist frei wählbar, empfohlen wird jedoch das Schema `<name>_tool.py` (z. B. `my_tool.py`).

1. **Implementiere die erforderlichen Elemente**

   - Das Dictionary `TOOL_SPEC`
   - Die Funktion `run_tool(args)`
   - Optional eine i18n-JSON-Datei

1. **Starte den Agenten neu** (oder führe das Tool `system_reload` aus)

### Vollständige Vorlage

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

Einzelheiten zu i18n findest du in [Abschnitt 5](#5-internationalisierung-i18n).

______________________________________________________________________

## 3. Ein Tool mit Rust und Python erstellen

Eine Rust-Implementierung eignet sich ideal für leistungskritische Aufgaben (umfangreiche Datenverarbeitung, Kryptografie, Dateiverarbeitung usw.).
uag kann vorgebaute `.pyd`-Dateien direkt laden, daher **benötigen Endnutzer kein `pip install`**.

### Aufbau des Tools

Ein Rust-Tool besteht aus den folgenden Dateien:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Lege zur Weitergabe die Dateien `_tool.py` + `_tool.json` + `.pyd` in einem Verzeichnis aus `UAGENT_EXTERNAL_TOOLS_DIRS` ab.

### Schritte

#### Schritt 1: Das Rust-Projekt anlegen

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

#### Schritt 2: Rust-Implementierung (src/lib.rs)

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

**Wichtige Punkte:**

- Funktionen werden mit `#[pyfunction(name = "run_<name>")]` bereitgestellt
- Der Rückgabetyp ist `PyResult<String>`
- Der Name der `#[pymodule]`-Funktion muss mit dem Crate-Namen übereinstimmen (`my_rust_tools`)

#### Schritt 3: Bauen

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll` in `my_rust_tools.pyd` umbenennen
Linux: `target/release/libmy_rust_tools.so` in `my_rust_tools.so` umbenennen
macOS: `target/release/libmy_rust_tools.dylib` in `my_rust_tools.so` umbenennen

Oder mit maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Schritt 4: Den Python-Wrapper erstellen

Erstelle `my_rust_tool.py` in einem Verzeichnis aus `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Suchreihenfolge von `load_rust_pyd()`:**

1. Sucht `<module_name>.pyd` (oder `.so`) im selben Verzeichnis wie die `.py`-Datei des Wrappers
1. Verwendet andernfalls ein mit pip installiertes Modul

#### Schritt 5: Weitergabe

Nur diese 3 Dateien werden benötigt. Endnutzer brauchen **kein** `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Hinweise

- **Nur beim Bauen:** Die Rust-Toolchain und `maturin` werden benötigt
  ```bash
  pip install maturin
  ```
- Der Name des Rust-Crates (`[lib] name`, `Cargo.toml`) muss mit dem ersten Argument von `load_rust_pyd()` übereinstimmen
- Die Dateinamen des Wrappers und der `.pyd`-Datei dürfen sich unterscheiden, solange beide im selben Verzeichnis liegen

______________________________________________________________________

## 4. TOOL_SPEC-Referenz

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

### Eigenschaften

| Feld | Typ | Beschreibung |
|-------|------|-------------|
| `type` | str | Immer `"function"` |
| `x_build` | str | `"rust"` bei Rust-Implementierung (bei Python weglassen) |
| `tool_level` | int | 0=aktiviert, 1=bedingt (Standard), -1=deaktiviert |
| `x_parallel_safe` | bool | Ob voneinander unabhängige Aufrufe gleichzeitig laufen dürfen |
| `function.name` | str | **Erforderlich**. Name des Tools (Kleinbuchstaben + Ziffern + Unterstrich) |
| `function.description` | str | **Erforderlich**. Beschreibung |
| `function.x_search_terms` | list[str] | i18n-fähige Suchbegriffe (mit `_(...)` umschließen) |
| `function.x_search_terms_en` | list[str] | Feste englische Suchbegriffe |
| `function.parameters` | dict | Parameterdefinition (Format des OpenAI Function Calling) |

______________________________________________________________________

## 5. Internationalisierung (i18n)

### Funktionsweise der Übersetzung

Der Aufruf von `make_tool_translator(__file__)` lädt Übersetzungen aus einer `.json`-Datei mit gleichem Basisnamen im selben Verzeichnis.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Übersetzungsschlüssel verwenden

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Format der JSON-Datei

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Das Tool-JSON enthält nur nicht englische Übersetzungen. Die `default=`-Werte in Python sind die maßgebliche englische Quelle, und `x_search_terms_en` enthält feste englische Suchbegriffe. Die unterstützten Sprachcodes findest du in den vorhandenen JSON-Übersetzungsdateien.

______________________________________________________________________

## 6. Testen und Debuggen

### Syntaxprüfung

```bash
python -m py_compile my_tool.py
```

### Prüfen, ob das Tool geladen wird

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Fehlerprotokolle

Fehler beim Laden von Tools werden auf stderr ausgegeben. Wenn dein Tool nicht geladen wird, sieh in den Startprotokollen von uag nach.

______________________________________________________________________

## 7. Referenzbeispiele

### Beispiele für Python-Tools

- `date_calc_tool.py` (`src/uagent/tools/`) — Datumsberechnung. In ein externes Verzeichnis kopieren und anpassen.
- `calculator_tool.py` (`src/uagent/tools/`) — Taschenrechner.

### Beispiele für Rust-Tools

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID-Erzeugung
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Umwandlung in Slugs

Kopiere die Dateien `_tool.py` und `.pyd` in ein Verzeichnis aus `UAGENT_EXTERNAL_TOOLS_DIRS`, um sie als externe Tools zu verwenden.

### Verzeichnisse für externe Tools einrichten

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Mehrere Verzeichnisse werden mit `:` (Linux/macOS) oder `;` (Windows) getrennt. Aus Gründen der Abwärtskompatibilität wird auch `UAGENT_EXTERNAL_TOOLS_DIR` (Singular) unterstützt.
