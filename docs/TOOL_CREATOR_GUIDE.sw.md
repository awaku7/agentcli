# Mwongozo wa Kuunda Zana

Mwongozo huu unaeleza jinsi ya kuongeza zana zako mwenyewe kwenye uag **bila kubadilisha uag yenyewe**.
Ukitaka kuongeza zana moja kwa moja kwenye msimbo chanzo wa uag, angalia [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Yaliyomo

0. [Kuanza Haraka: Amri ya Kuunda Kiunzi](#0-kuanza-haraka-amri-ya-kuunda-kiunzi)
1. [Muundo wa Msingi wa Zana](#1-muundo-wa-msingi-wa-zana)
1. [Kuunda Zana ya Python](#2-kuunda-zana-ya-python)
1. [Kuunda Zana ya Rust + Python](#3-kuunda-zana-ya-rust--python)
1. [Marejeleo ya TOOL_SPEC](#4-marejeleo-ya-tool_spec)
1. [Utayarishaji wa Lugha Nyingi (i18n)](#5-utayarishaji-wa-lugha-nyingi-i18n)
1. [Majaribio na Utatuzi](#6-majaribio-na-utatuzi)
1. [Mifano ya Marejeleo](#7-mifano-ya-marejeleo)

______________________________________________________________________

## 0. Kuanza Haraka: Amri ya Kuunda Kiunzi

Njia rahisi zaidi ya kuunda zana mpya ni kutumia amri ya **`:tools create`** kwenye kidokezo cha CLI. Amri hii huunda faili za msingi kiotomatiki.

### Matumizi

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Hoja | Inahitajika | Maelezo |
|----------|----------|-------------|
| `<name>` | Ndiyo | Jina la zana (k.m. `my_search`, `file_processor`) |
| `--lang` | Hapana | `python` (chaguo-msingi) au `rust` |
| `--description` | Hapana | Maelezo mafupi ya zana |
| `--output-dir` | Hapana | Saraka ya matokeo (chaguo-msingi: njia ya kwanza katika `UAGENT_EXTERNAL_TOOLS_DIRS`, au saraka ya sasa) |

### Mifano

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Kinachoundwa

**Python (`--lang python`)**:

- `<name>_tool.py` — Utekelezaji wa zana wenye `TOOL_SPEC` na `run_tool()`
- `<name>_tool.json` — Kiolezo cha tafsiri za i18n

Faili zote mbili ziko tayari kutumika. Ziweke kwenye mojawapo ya saraka za `UAGENT_EXTERNAL_TOOLS_DIRS` kisha uanzishe wakala upya (au endesha `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Saraka ya mradi wa Cargo yenye `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Kifungashio cha Python kinachopakia `.pyd` iliyokompailiwa

Baada ya kuunda kiunzi, jenga na usakinishe:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Kisha weka `<name>_tool.py` na `.pyd` iliyojengwa kwenye mojawapo ya saraka za `UAGENT_EXTERNAL_TOOLS_DIRS` na uanzishe wakala upya.

______________________________________________________________________

## 1. Muundo wa Msingi wa Zana

Zana ina vipengele vifuatavyo:

| Kipengele | Inahitajika | Maelezo |
|---------|----------|-------------|
| `TOOL_SPEC` | Ndiyo | Kamusi inayobainisha jina, maelezo na vigezo vya zana |
| `run_tool(args)` | Ndiyo | Chaguo la kukokotoa linaloendeshwa zana inapoitwa. `args` ni kamusi, na thamani inayorudishwa ni mfuatano wa herufi. |
| i18n JSON | Inapendekezwa | Faili ya JSON ya tafsiri (jina la msingi lilelile, `<name>_tool.json`) |

### Zana Ndogo Kabisa ya Python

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

## 2. Kuunda Zana ya Python

### Hatua

1. **Weka kigezo cha mazingira `UAGENT_EXTERNAL_TOOLS_DIRS`** (ikiwa bado hakijawekwa)

   Mfano:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Saraka nyingi zinaweza kutenganishwa kwa `:` (Linux/macOS) au `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (umoja) pia inatumika kwa ajili ya uoanifu na matoleo ya awali.

1. **Unda faili ya Python**

   Unaweza kuchagua jina lolote la faili, lakini muundo wa `<name>_tool.py` unapendekezwa (k.m. `my_tool.py`).

1. **Tekeleza vipengele vinavyohitajika**

   - Kamusi ya `TOOL_SPEC`
   - Chaguo la kukokotoa la `run_tool(args)`
   - Kwa hiari, faili ya JSON ya i18n

1. **Anzisha wakala upya** (au endesha zana ya `system_reload`)

### Kiolezo Kamili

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

Angalia [Sehemu ya 5](#5-utayarishaji-wa-lugha-nyingi-i18n) kwa maelezo zaidi kuhusu i18n.

______________________________________________________________________

## 3. Kuunda Zana ya Rust + Python

Utekelezaji wa Rust unafaa sana kwa kazi zinazohitaji utendaji wa juu (uchakataji mzito wa data, kriptografia, uchakataji wa faili, n.k.).
uag inaweza kupakia moja kwa moja faili za `.pyd` zilizojengwa awali, kwa hivyo **watumiaji wa mwisho hawahitaji `pip install`**.

### Muundo wa Zana

Zana ya Rust ina faili zifuatazo:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Kwa usambazaji, weka faili za `_tool.py` + `_tool.json` + `.pyd` kwenye mojawapo ya saraka za `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Hatua

#### Hatua ya 1: Unda mradi wa Rust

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

#### Hatua ya 2: Utekelezaji wa Rust (src/lib.rs)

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

**Mambo muhimu:**

- Weka wazi chaguo za kukokotoa kwa `#[pyfunction(name = "run_<name>")]`
- Aina ya thamani inayorudishwa ni `PyResult<String>`
- Jina la chaguo la kukokotoa la `#[pymodule]` lazima lilingane na jina la crate (`my_rust_tools`)

#### Hatua ya 3: Jenga

```bash
cd my_rust_tool
cargo build --release
```

Windows: badilisha jina la `target/release/my_rust_tools.dll` liwe `my_rust_tools.pyd`
Linux: badilisha jina la `target/release/libmy_rust_tools.so` liwe `my_rust_tools.so`
macOS: badilisha jina la `target/release/libmy_rust_tools.dylib` liwe `my_rust_tools.so`

Au kwa kutumia maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Hatua ya 4: Unda kifungashio cha Python

Unda `my_rust_tool.py` kwenye mojawapo ya saraka za `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Mpangilio wa utafutaji wa `load_rust_pyd()`:**

1. Hutafuta `<module_name>.pyd` (au `.so`) katika saraka ileile yenye faili ya `.py` ya kifungashio
1. Isipopatikana, hutumia moduli iliyosakinishwa kwa pip

#### Hatua ya 5: Usambazaji

Ni faili hizi 3 pekee zinazohitajika. Watumiaji wa mwisho **hawahitaji** `pip install` yoyote.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Vidokezo

- **Wakati wa kujenga pekee:** zana za Rust na `maturin` zinahitajika
  ```bash
  pip install maturin
  ```
- Jina la crate ya Rust (`[lib] name`, `Cargo.toml`) lazima lilingane na hoja ya kwanza ya `load_rust_pyd()`
- Majina ya kifungashio na faili ya `.pyd` yanaweza kutofautiana, mradi zote ziko katika saraka moja

______________________________________________________________________

## 4. Marejeleo ya TOOL_SPEC

### Muundo wa Msingi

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

### Sifa

| Sehemu | Aina | Maelezo |
|-------|------|-------------|
| `type` | str | Daima `"function"` |
| `x_build` | str | `"rust"` kwa utekelezaji wa Rust (iache kwa Python) |
| `tool_level` | int | 0=imewashwa, 1=kwa masharti (chaguo-msingi), -1=imezimwa |
| `x_parallel_safe` | bool | Iwapo miito isiyotegemeana inaweza kuendeshwa kwa wakati mmoja |
| `function.name` | str | **Inahitajika**. Jina la zana (herufi ndogo + tarakimu + mstari wa chini) |
| `function.description` | str | **Inahitajika**. Maelezo |
| `function.x_search_terms` | list[str] | Maneno muhimu ya utafutaji yanayotumia i18n (yazungushie `_(...)`) |
| `function.x_search_terms_en` | list[str] | Maneno muhimu ya utafutaji yasiyobadilika ya Kiingereza |
| `function.parameters` | dict | Ufafanuzi wa vigezo (muundo wa function calling wa OpenAI) |

______________________________________________________________________

## 5. Utayarishaji wa Lugha Nyingi (i18n)

### Jinsi Tafsiri Inavyofanya Kazi

Kuita `make_tool_translator(__file__)` hupakia tafsiri kutoka kwenye faili ya `.json` yenye jina la msingi lilelile katika saraka ileile.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Kutumia Funguo za Tafsiri

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Muundo wa Faili ya JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON ya zana huhifadhi tafsiri za lugha zisizo za Kiingereza pekee. Thamani za `default=` katika Python ndizo chanzo rasmi cha Kiingereza, na `x_search_terms_en` huhifadhi maneno muhimu ya utafutaji yasiyobadilika ya Kiingereza. Angalia faili za JSON za tafsiri zilizopo ili kuona misimbo ya lugha inayotumika.

______________________________________________________________________

## 6. Majaribio na Utatuzi

### Ukaguzi wa Sintaksia

```bash
python -m py_compile my_tool.py
```

### Kuthibitisha Kuwa Zana Imepakiwa

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Kumbukumbu za Hitilafu

Hitilafu zinazotokea wakati wa kupakia zana huonyeshwa kwenye stderr. Ikiwa zana yako haipakiwi, angalia kumbukumbu za kuanza za uag.

______________________________________________________________________

## 7. Mifano ya Marejeleo

### Mifano ya Zana za Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Ukokotoaji wa tarehe. Nakili kwenye saraka ya nje kisha uibadilishe upendavyo.
- `calculator_tool.py` (`src/uagent/tools/`) — Kikokotoo.

### Mifano ya Zana za Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Kuunda UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Kubadilisha kuwa slug

Nakili faili za `_tool.py` na `.pyd` kwenye mojawapo ya saraka za `UAGENT_EXTERNAL_TOOLS_DIRS` ili kuzitumia kama zana za nje.

### Kuweka Saraka za Zana za Nje

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Saraka nyingi zinaweza kutenganishwa kwa `:` (Linux/macOS) au `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (umoja) pia inatumika kwa ajili ya uoanifu na matoleo ya awali.
