# Gabay sa Paggawa ng Tool

Ipinapaliwanag ng gabay na ito kung paano magdagdag ng sarili mong mga tool sa uag **nang hindi binabago ang uag mismo**.
Kung gusto mong magdagdag ng tool nang direkta sa source tree ng uag, tingnan ang
[DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Talaan ng Nilalaman

0. [Mabilis na Simula: Scaffold Command](#0-mabilis-na-simula-scaffold-command)
1. [Pangunahing Istruktura ng Tool](#1-pangunahing-istruktura-ng-tool)
1. [Paggawa ng Python Tool](#2-paggawa-ng-python-tool)
1. [Paggawa ng Rust + Python Tool](#3-paggawa-ng-rust--python-tool)
1. [Sanggunian ng TOOL_SPEC](#4-sanggunian-ng-tool_spec)
1. [Internationalization (i18n)](#5-internationalization-i18n)
1. [Pagsubok at Pag-debug](#6-pagsubok-at-pag-debug)
1. [Mga Halimbawang Sanggunian](#7-mga-halimbawang-sanggunian)

______________________________________________________________________

## 0. Mabilis na Simula: Scaffold Command

Ang pinakamadaling paraan ng paggawa ng bagong tool ay ang command na **`:tools create`**
sa CLI prompt. Awtomatiko nitong ginagawa ang mga panimulang file.

### Paggamit

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Kinakailangan | Paglalarawan |
|----------|----------|-------------|
| `<name>` | Oo | Pangalan ng tool (hal., `my_search`, `file_processor`) |
| `--lang` | Hindi | `python` (default) o `rust` |
| `--description` | Hindi | Maikling paglalarawan ng tool |
| `--output-dir` | Hindi | Output directory (default: unang path sa `UAGENT_EXTERNAL_TOOLS_DIRS`, o ang kasalukuyang directory) |

### Mga Halimbawa

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Ano ang Nagagawa

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementasyon ng tool na may `TOOL_SPEC` at `run_tool()`
- `<name>_tool.json` — Template para sa mga salin ng i18n

Handa nang gamitin ang dalawang file. Ilagay ang mga ito sa isang directory na nasa `UAGENT_EXTERNAL_TOOLS_DIRS`
at i-restart ang agent (o patakbuhin ang `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Directory ng Cargo project na may `Cargo.toml`, `pyproject.toml`, at `src/lib.rs`
- `<name>_tool.py` — Python wrapper na naglo-load ng na-compile na `.pyd`

Pagkatapos ng scaffolding, mag-build at mag-install:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Pagkatapos, ilagay ang `<name>_tool.py` at ang na-build na `.pyd` sa isang directory na nasa
`UAGENT_EXTERNAL_TOOLS_DIRS` at i-restart ang agent.

______________________________________________________________________

## 1. Pangunahing Istruktura ng Tool

Binubuo ang isang tool ng mga sumusunod na elemento:

| Elemento | Kinakailangan | Paglalarawan |
|---------|----------|-------------|
| `TOOL_SPEC` | Oo | Dictionary na nagtatakda ng pangalan, paglalarawan, at mga parameter ng tool |
| `run_tool(args)` | Oo | Function na pinapatakbo kapag tinawag ang tool. Ang `args` ay dict, at string ang ibinabalik. |
| i18n JSON | Inirerekomenda | JSON file ng mga salin (parehong basename, `<name>_tool.json`) |

### Pinakasimpleng Python Tool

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

## 2. Paggawa ng Python Tool

### Mga Hakbang

1. **Itakda ang environment variable na `UAGENT_EXTERNAL_TOOLS_DIRS`** (kung hindi pa ito nakatakda)

   Halimbawa:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Maaaring paghiwalayin ang maraming directory gamit ang `:` (Linux/macOS) o `;` (Windows).
   Sinusuportahan din ang `UAGENT_EXTERNAL_TOOLS_DIR` (isahan) para sa backward compatibility.

1. **Gumawa ng Python file**

   Malaya kang pumili ng pangalan ng file, pero inirerekomenda ang anyong `<name>_tool.py` (hal., `my_tool.py`).

1. **I-implement ang mga kinakailangang elemento**

   - Ang dictionary na `TOOL_SPEC`
   - Ang function na `run_tool(args)`
   - Opsyonal, isang i18n JSON file

1. **I-restart ang agent** (o patakbuhin ang tool na `system_reload`)

### Buong Template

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

Tingnan ang [Seksyon 5](#5-internationalization-i18n) para sa mga detalye ng i18n.

______________________________________________________________________

## 3. Paggawa ng Rust + Python Tool

Mainam ang implementasyon sa Rust para sa mga gawaing nangangailangan ng bilis (mabigat na pagproseso ng data, cryptography, pagproseso ng file, atbp.).
Direktang kayang i-load ng uag ang mga na-build nang `.pyd` file, kaya **hindi kailangan ng mga end-user ang `pip install`**.

### Istruktura ng Tool

Binubuo ang isang Rust tool ng mga sumusunod na file:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Para sa distribusyon, ilagay ang mga file na `_tool.py` + `_tool.json` + `.pyd` sa
isang directory na nasa `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Mga Hakbang

#### Hakbang 1: Gawin ang Rust project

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

#### Hakbang 2: Implementasyon sa Rust (src/lib.rs)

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

**Mahahalagang punto:**

- Ilantad ang mga function gamit ang `#[pyfunction(name = "run_<name>")]`
- `PyResult<String>` ang uri ng ibinabalik
- Dapat tumugma ang pangalan ng `#[pymodule]` function sa pangalan ng crate (`my_rust_tools`)

#### Hakbang 3: Mag-build

```bash
cd my_rust_tool
cargo build --release
```

Windows: palitan ang pangalan ng `target/release/my_rust_tools.dll` at gawing `my_rust_tools.pyd`
Linux: palitan ang pangalan ng `target/release/libmy_rust_tools.so` at gawing `my_rust_tools.so`
macOS: palitan ang pangalan ng `target/release/libmy_rust_tools.dylib` at gawing `my_rust_tools.so`

O gamit ang maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Hakbang 4: Gawin ang Python wrapper

Gumawa ng `my_rust_tool.py` sa isang directory na nasa `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Pagkakasunod-sunod ng paghahanap ng `load_rust_pyd()`:**

1. Hinahanap ang `<module_name>.pyd` (o `.so`) sa parehong directory ng wrapper na `.py`
1. Kung wala, ginagamit ang module na na-install gamit ang pip

#### Hakbang 5: Distribusyon

Ang 3 file lang na ito ang kailangan. **Hindi** kailangan ng mga end-user ng anumang `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Mga Paalala

- **Sa pag-build lang:** Kailangan ang Rust toolchain at `maturin`
  ```bash
  pip install maturin
  ```
- Dapat tumugma ang pangalan ng Rust crate (`[lib] name` sa `Cargo.toml`) sa unang argument ng `load_rust_pyd()`
- Hindi kailangang magkapareho ang pangalan ng wrapper file at ng `.pyd` basta nasa iisang directory ang mga ito

______________________________________________________________________

## 4. Sanggunian ng TOOL_SPEC

### Pangunahing Istruktura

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

### Mga Property

| Field | Uri | Paglalarawan |
|-------|------|-------------|
| `type` | str | Palaging `"function"` |
| `x_build` | str | `"rust"` para sa implementasyon sa Rust (huwag ilagay para sa Python) |
| `tool_level` | int | 0=naka-enable, 1=may kondisyon (default), -1=naka-disable |
| `x_parallel_safe` | bool | Kung maaaring sabay-sabay na patakbuhin ang magkakahiwalay na tawag |
| `function.name` | str | **Kinakailangan**. Pangalan ng tool (maliliit na titik + mga numero + underscore) |
| `function.description` | str | **Kinakailangan**. Paglalarawan |
| `function.x_search_terms` | list[str] | Mga keyword sa paghahanap na may suporta sa i18n (balutin ng `_(...)`) |
| `function.x_search_terms_en` | list[str] | Mga nakapirming keyword sa paghahanap sa Ingles |
| `function.parameters` | dict | Kahulugan ng mga parameter (format ng OpenAI function calling) |

______________________________________________________________________

## 5. Internationalization (i18n)

### Paano Gumagana ang Pagsasalin

Kapag tinawag ang `make_tool_translator(__file__)`, nilo-load nito ang mga salin mula sa `.json` file
na may parehong basename sa parehong directory.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Paggamit ng mga Translation Key

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Format ng JSON File

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Mga salin lang na hindi Ingles ang nasa JSON ng tool. Ang mga value ng `default=` sa Python ang opisyal na pinagmulan ng tekstong Ingles, at nasa `x_search_terms_en` ang mga nakapirming keyword sa Ingles. Tingnan ang mga umiiral na JSON file ng salin para sa mga sinusuportahang language code.

______________________________________________________________________

## 6. Pagsubok at Pag-debug

### Pagsusuri ng Syntax

```bash
python -m py_compile my_tool.py
```

### Tiyaking Nalo-load ang Tool

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Mga Log ng Error

Ipinapakita sa stderr ang mga error habang nilo-load ang mga tool. Kung hindi na-load ang tool mo,
tingnan ang mga startup log ng uag.

______________________________________________________________________

## 7. Mga Halimbawang Sanggunian

### Mga Halimbawa ng Python Tool

- `date_calc_tool.py` (nasa `src/uagent/tools/`) — Pagkalkula ng petsa. Kopyahin sa sarili mong directory at i-customize.
- `calculator_tool.py` (nasa `src/uagent/tools/`) — Calculator.

### Mga Halimbawa ng Rust Tool

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (nasa `src/uagent/tools_rust/`) — Pagbuo ng UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (nasa `src/uagent/tools_rust/`) — Pag-convert sa slug

Kopyahin ang mga `_tool.py` at `.pyd` file sa isang directory na nasa `UAGENT_EXTERNAL_TOOLS_DIRS` para magamit ang mga ito bilang external tool.

### Pag-set Up ng mga Directory ng External Tool

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Maaaring paghiwalayin ang maraming directory gamit ang `:` (Linux/macOS) o `;` (Windows).
Sinusuportahan din ang `UAGENT_EXTERNAL_TOOLS_DIR` (isahan) para sa backward compatibility.
