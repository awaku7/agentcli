# Eszközkészítési útmutató

Ez az útmutató bemutatja, hogyan adhatsz saját eszközöket az uaghoz **magának az uagnak a módosítása nélkül**.
Ha közvetlenül az uag forrásfájába szeretnél eszközt felvenni, lásd: [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Tartalomjegyzék

0. [Gyors kezdés: a vázat létrehozó parancs](#0-gyors-kezdés-a-vázat-létrehozó-parancs)
1. [Az eszközök alapszerkezete](#1-az-eszközök-alapszerkezete)
1. [Python-eszköz készítése](#2-python-eszköz-készítése)
1. [Rust + Python eszköz készítése](#3-rust--python-eszköz-készítése)
1. [TOOL_SPEC-referencia](#4-tool_spec-referencia)
1. [Nemzetköziesítés (i18n)](#5-nemzetköziesítés-i18n)
1. [Tesztelés és hibakeresés](#6-tesztelés-és-hibakeresés)
1. [Példák](#7-példák)

______________________________________________________________________

## 0. Gyors kezdés: a vázat létrehozó parancs

Új eszközt a legegyszerűbben a CLI promptjában kiadott **`:tools create`** paranccsal hozhatsz létre. A parancs automatikusan elkészíti az alapfájlokat.

### Használat

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argumentum | Kötelező | Leírás |
|----------|----------|-------------|
| `<name>` | Igen | Az eszköz neve (pl. `my_search`, `file_processor`) |
| `--lang` | Nem | `python` (alapértelmezett) vagy `rust` |
| `--description` | Nem | Az eszköz rövid leírása |
| `--output-dir` | Nem | Kimeneti könyvtár (alapértelmezés: az `UAGENT_EXTERNAL_TOOLS_DIRS` első útvonala vagy az aktuális könyvtár) |

### Példák

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Mi jön létre

**Python (`--lang python`)**:

- `<name>_tool.py` — Az eszköz megvalósítása a következőkkel: `TOOL_SPEC` és `run_tool()`
- `<name>_tool.json` — i18n fordítási sablon

Mindkét fájl azonnal használható. Helyezd őket az `UAGENT_EXTERNAL_TOOLS_DIRS` egyik könyvtárába, majd indítsd újra az ügynököt (vagy futtasd ezt: `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo projektkönyvtár a következőkkel: `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-burkoló, amely betölti a lefordított `.pyd` fájlt

A váz létrehozása után fordítsd le és telepítsd:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Ezután helyezd a következőket az `UAGENT_EXTERNAL_TOOLS_DIRS` egyik könyvtárába: `<name>_tool.py` és a lefordított `.pyd`, majd indítsd újra az ügynököt.

______________________________________________________________________

## 1. Az eszközök alapszerkezete

Egy eszköz a következő elemekből áll:

| Elem | Kötelező | Leírás |
|---------|----------|-------------|
| `TOOL_SPEC` | Igen | Az eszköz nevét, leírását és paramétereit meghatározó szótár |
| `run_tool(args)` | Igen | Az eszköz hívásakor végrehajtott függvény. Az `args` szótár, a visszatérési érték karakterlánc. |
| i18n JSON | Ajánlott | Fordításokat tartalmazó JSON-fájl (azonos alapnév, `<name>_tool.json`) |

### Minimális Python-eszköz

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

## 2. Python-eszköz készítése

### Lépések

1. **Állítsd be az `UAGENT_EXTERNAL_TOOLS_DIRS` környezeti változót** (ha még nincs beállítva)

   Példa:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Több könyvtárat `:` (Linux/macOS) vagy `;` (Windows) jellel lehet elválasztani. A visszafelé kompatibilitás érdekében az egyes számú `UAGENT_EXTERNAL_TOOLS_DIR` is támogatott.

1. **Hozz létre egy Python-fájlt**

   A fájlnév szabadon választható, de a következő forma ajánlott: `<name>_tool.py` (pl. `my_tool.py`).

1. **Valósítsd meg a kötelező elemeket**

   - `TOOL_SPEC` szótár
   - `run_tool(args)` függvény
   - Szükség esetén egy i18n JSON-fájl

1. **Indítsd újra az ügynököt** (vagy futtasd a `system_reload` eszközt)

### Teljes sablon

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

Az i18n részleteit lásd az [5. szakaszban](#5-nemzetköziesítés-i18n).

______________________________________________________________________

## 3. Rust + Python eszköz készítése

A Rust-megvalósítás ideális a teljesítménykritikus feladatokhoz (nagy mennyiségű adat feldolgozása, kriptográfia, fájlfeldolgozás stb.).
Az uag közvetlenül be tudja tölteni az előre lefordított `.pyd` fájlokat, így **a végfelhasználóknak nincs szükségük erre: `pip install`**.

### Az eszköz felépítése

Egy Rust-eszköz a következő fájlokból áll:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Terjesztéshez helyezd a(z) `_tool.py` + `_tool.json` + `.pyd` fájlokat az `UAGENT_EXTERNAL_TOOLS_DIRS` egyik könyvtárába.

### Lépések

#### 1. lépés: A Rust-projekt létrehozása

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

#### 2. lépés: Rust-megvalósítás (src/lib.rs)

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

**Fontos tudnivalók:**

- A függvényeket így teheted elérhetővé: `#[pyfunction(name = "run_<name>")]`
- A visszatérési típus `PyResult<String>`
- Az `#[pymodule]` függvény nevének meg kell egyeznie a crate nevével (`my_rust_tools`)

#### 3. lépés: Fordítás

```bash
cd my_rust_tool
cargo build --release
```

Windows: nevezd át: `target/release/my_rust_tools.dll` → `my_rust_tools.pyd`
Linux: nevezd át: `target/release/libmy_rust_tools.so` → `my_rust_tools.so`
macOS: nevezd át: `target/release/libmy_rust_tools.dylib` → `my_rust_tools.so`

Vagy a maturin használatával:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### 4. lépés: A Python-burkoló létrehozása

Hozd létre a `my_rust_tool.py` fájlt az `UAGENT_EXTERNAL_TOOLS_DIRS` egyik könyvtárában:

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

**A(z) `load_rust_pyd()` keresési sorrendje:**

1. A burkoló `.py` fájljával azonos könyvtárban keresi ezt: `<module_name>.pyd` (vagy `.so`)
1. Ha nem találja, a pippel telepített modult használja

#### 5. lépés: Terjesztés

Csak erre a 3 fájlra van szükség. A végfelhasználóknak **nem** kell futtatniuk ezt: `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Megjegyzések

- **Csak fordításkor:** a Rust eszközlánc és a `maturin` szükséges
  ```bash
  pip install maturin
  ```
- A Rust crate nevének (`[lib] name`, `Cargo.toml`) meg kell egyeznie a(z) `load_rust_pyd()` első argumentumával
- A burkoló és a `.pyd` fájl neve eltérhet, ha mindkettő ugyanabban a könyvtárban van

______________________________________________________________________

## 4. TOOL_SPEC-referencia

### Alapszerkezet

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

### Tulajdonságok

| Mező | Típus | Leírás |
|-------|------|-------------|
| `type` | str | Mindig `"function"` |
| `x_build` | str | `"rust"` Rust-megvalósítás esetén (Python esetén elhagyható) |
| `tool_level` | int | 0=engedélyezve, 1=feltételes (alapértelmezett), -1=letiltva |
| `x_parallel_safe` | bool | Futhatnak-e egyszerre az egymástól független hívások |
| `function.name` | str | **Kötelező**. Az eszköz neve (kisbetűk + számjegyek + aláhúzás) |
| `function.description` | str | **Kötelező**. Leírás |
| `function.x_search_terms` | list[str] | i18n-t támogató keresőszavak (ezzel kell körülvenni: `_(...)`) |
| `function.x_search_terms_en` | list[str] | Rögzített angol keresőszavak |
| `function.parameters` | dict | Paraméterdefiníció (OpenAI function calling formátum) |

______________________________________________________________________

## 5. Nemzetköziesítés (i18n)

### A fordítás működése

A(z) `make_tool_translator(__file__)` hívás az azonos könyvtárban lévő, azonos alapnevű `.json` fájlból tölti be a fordításokat.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Fordítási kulcsok használata

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### A JSON-fájl formátuma

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Az eszköz JSON-fájlja csak a nem angol fordításokat tartalmazza. Az irányadó angol szöveg a Python `default=` értékeiben van, a(z) `x_search_terms_en` pedig rögzített angol keresőszavakat tárol. A támogatott nyelvkódokat a meglévő fordítási JSON-fájlokban találod.

______________________________________________________________________

## 6. Tesztelés és hibakeresés

### Szintaxis-ellenőrzés

```bash
python -m py_compile my_tool.py
```

### Az eszköz betöltésének ellenőrzése

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Hibanaplók

Az eszközök betöltésekor fellépő hibák az stderr kimeneten jelennek meg. Ha az eszközöd nem töltődik be, nézd meg az uag indítási naplóit.

______________________________________________________________________

## 7. Példák

### Példák Python-eszközökre

- `date_calc_tool.py` (`src/uagent/tools/`) — Dátumszámítás. Másold egy külső könyvtárba, és szabd testre.
- `calculator_tool.py` (`src/uagent/tools/`) — Számológép.

### Példák Rust-eszközökre

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID létrehozása
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Átalakítás sluggá

Másold a `_tool.py` és a `.pyd` fájlokat az `UAGENT_EXTERNAL_TOOLS_DIRS` egyik könyvtárába, hogy külső eszközként használhasd őket.

### Külső eszközök könyvtárainak beállítása

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Több könyvtárat `:` (Linux/macOS) vagy `;` (Windows) jellel lehet elválasztani. A visszafelé kompatibilitás érdekében az egyes számú `UAGENT_EXTERNAL_TOOLS_DIR` is támogatott.
