# टूल तयार करण्याचे मार्गदर्शक

**uag मध्ये कोणताही बदल न करता** त्यात तुमची स्वतःची टूल कशी जोडायची, हे या मार्गदर्शकात सांगितले आहे.
टूल थेट uag च्या सोर्स ट्रीमध्ये जोडायचे असल्यास [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md) पाहा.

______________________________________________________________________

## अनुक्रमणिका

0. [झटपट सुरुवात: स्कॅफोल्ड कमांड](#0-झटपट-सुरुवात-स्कॅफोल्ड-कमांड)
1. [टूलची मूलभूत रचना](#1-टूलची-मूलभूत-रचना)
1. [Python टूल तयार करणे](#2-python-टूल-तयार-करणे)
1. [Rust + Python टूल तयार करणे](#3-rust--python-टूल-तयार-करणे)
1. [TOOL_SPEC संदर्भ](#4-tool_spec-संदर्भ)
1. [आंतरराष्ट्रीयीकरण (i18n)](#5-आंतरराष्ट्रीयीकरण-i18n)
1. [टेस्टिंग आणि डीबगिंग](#6-टेस्टिंग-आणि-डीबगिंग)
1. [संदर्भ उदाहरणे](#7-संदर्भ-उदाहरणे)

______________________________________________________________________

## 0. झटपट सुरुवात: स्कॅफोल्ड कमांड

नवीन टूल तयार करण्याचा सर्वांत सोपा मार्ग म्हणजे CLI प्रॉम्प्टवर **`:tools create`** ही कमांड वापरणे. ती सुरुवातीच्या फाइल्स आपोआप तयार करते.

### वापर

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| आर्ग्युमेंट | आवश्यक | वर्णन |
|----------|----------|-------------|
| `<name>` | होय | टूलचे नाव (उदा. `my_search`, `file_processor`) |
| `--lang` | नाही | `python` (डीफॉल्ट) किंवा `rust` |
| `--description` | नाही | टूलचे थोडक्यात वर्णन |
| `--output-dir` | नाही | आउटपुट डिरेक्टरी (डीफॉल्ट: `UAGENT_EXTERNAL_TOOLS_DIRS` मधील पहिला पाथ, किंवा सध्याची डिरेक्टरी) |

### उदाहरणे

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### काय तयार होते

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC` आणि `run_tool()` असलेले टूलचे इम्प्लिमेंटेशन
- `<name>_tool.json` — i18n भाषांतराचे टेम्पलेट

दोन्ही फाइल्स वापरण्यासाठी तयार आहेत. त्या `UAGENT_EXTERNAL_TOOLS_DIRS` मधील एखाद्या डिरेक्टरीत ठेवा आणि एजंट पुन्हा सुरू करा (किंवा `system_reload` चालवा).

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs` असलेली Cargo प्रोजेक्ट डिरेक्टरी
- `<name>_tool.py` — कंपाइल केलेली `.pyd` लोड करणारा Python रॅपर

स्कॅफोल्ड तयार झाल्यावर बिल्ड आणि इन्स्टॉल करा:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

त्यानंतर `<name>_tool.py` आणि बिल्ड केलेली `.pyd` या फाइल्स `UAGENT_EXTERNAL_TOOLS_DIRS` मधील एखाद्या डिरेक्टरीत ठेवा आणि एजंट पुन्हा सुरू करा.

______________________________________________________________________

## 1. टूलची मूलभूत रचना

टूल पुढील घटकांनी बनलेले असते:

| घटक | आवश्यक | वर्णन |
|---------|----------|-------------|
| `TOOL_SPEC` | होय | टूलचे नाव, वर्णन आणि पॅरामीटर ठरवणारी डिक्शनरी |
| `run_tool(args)` | होय | टूल कॉल केल्यावर चालणारे फंक्शन. `args` ही डिक्शनरी असते आणि परत मिळणारे मूल्य स्ट्रिंग असते. |
| i18n JSON | शिफारस केलेले | भाषांतराची JSON फाइल (तेच मूळ नाव, `<name>_tool.json`) |

### सर्वांत लहान Python टूल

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

## 2. Python टूल तयार करणे

### पायऱ्या

1. **`UAGENT_EXTERNAL_TOOLS_DIRS` हे एन्व्हायर्नमेंट व्हेरिएबल सेट करा** (आधीच सेट केलेले नसल्यास)

   उदाहरण:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   अनेक डिरेक्टरी `:` (Linux/macOS) किंवा `;` (Windows) ने वेगळ्या करता येतात. जुन्या आवृत्त्यांशी सुसंगततेसाठी `UAGENT_EXTERNAL_TOOLS_DIR` (एकवचनी) हेही चालते.

1. **Python फाइल तयार करा**

   फाइलचे नाव काहीही ठेवता येते, पण `<name>_tool.py` या स्वरूपाची शिफारस केली जाते (उदा. `my_tool.py`).

1. **आवश्यक घटक लिहा**

   - `TOOL_SPEC` डिक्शनरी
   - `run_tool(args)` फंक्शन
   - हवी असल्यास, i18n JSON फाइल

1. **एजंट पुन्हा सुरू करा** (किंवा `system_reload` हे टूल चालवा)

### संपूर्ण टेम्पलेट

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

i18n च्या तपशिलासाठी [विभाग 5](#5-आंतरराष्ट्रीयीकरण-i18n) पाहा.

______________________________________________________________________

## 3. Rust + Python टूल तयार करणे

कार्यक्षमता महत्त्वाची असलेल्या कामांसाठी (मोठ्या प्रमाणावरील डेटा प्रोसेसिंग, क्रिप्टोग्राफी, फाइल प्रोसेसिंग इ.) Rust इम्प्लिमेंटेशन उत्तम आहे.
uag आधीच बिल्ड केलेल्या `.pyd` फाइल्स थेट लोड करू शकते, त्यामुळे **अंतिम वापरकर्त्यांना `pip install` ची गरज नसते**.

### टूलची रचना

Rust टूल पुढील फाइल्सनी बनलेले असते:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

वितरणासाठी `_tool.py` + `_tool.json` + `.pyd` या फाइल्स `UAGENT_EXTERNAL_TOOLS_DIRS` मधील एखाद्या डिरेक्टरीत ठेवा.

### पायऱ्या

#### पायरी 1: Rust प्रोजेक्ट तयार करा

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

#### पायरी 2: Rust इम्प्लिमेंटेशन (src/lib.rs)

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

**महत्त्वाचे मुद्दे:**

- `#[pyfunction(name = "run_<name>")]` वापरून फंक्शन उपलब्ध करा
- रिटर्न टाइप `PyResult<String>` आहे
- `#[pymodule]` फंक्शनचे नाव crate च्या नावाशी (`my_rust_tools`) जुळले पाहिजे

#### पायरी 3: बिल्ड करा

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll` चे नाव बदलून `my_rust_tools.pyd` करा
Linux: `target/release/libmy_rust_tools.so` चे नाव बदलून `my_rust_tools.so` करा
macOS: `target/release/libmy_rust_tools.dylib` चे नाव बदलून `my_rust_tools.so` करा

किंवा maturin वापरून:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### पायरी 4: Python रॅपर तयार करा

`UAGENT_EXTERNAL_TOOLS_DIRS` मधील एखाद्या डिरेक्टरीत `my_rust_tool.py` तयार करा:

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

**`load_rust_pyd()` चा शोधण्याचा क्रम:**

1. रॅपरची `.py` फाइल असलेल्या डिरेक्टरीतच `<module_name>.pyd` (किंवा `.so`) शोधते
1. न सापडल्यास pip ने इन्स्टॉल केलेले मॉड्यूल वापरते

#### पायरी 5: वितरण

फक्त या 3 फाइल्स लागतात. अंतिम वापरकर्त्यांना कोणत्याही `pip install` ची गरज **नसते**.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### टिपा

- **फक्त बिल्ड करताना:** Rust टूलचेन आणि `maturin` आवश्यक आहेत
  ```bash
  pip install maturin
  ```
- Rust crate चे नाव (`[lib] name`, `Cargo.toml`) `load_rust_pyd()` च्या पहिल्या आर्ग्युमेंटशी जुळले पाहिजे
- दोन्ही फाइल्स एकाच डिरेक्टरीत असतील, तर रॅपर आणि `.pyd` यांची नावे वेगळी असली तरी चालतात

______________________________________________________________________

## 4. TOOL_SPEC संदर्भ

### मूलभूत रचना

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

### गुणधर्म

| फील्ड | टाइप | वर्णन |
|-------|------|-------------|
| `type` | str | नेहमी `"function"` |
| `x_build` | str | Rust इम्प्लिमेंटेशनसाठी `"rust"` (Python साठी वगळा) |
| `tool_level` | int | 0=सुरू, 1=सशर्त (डीफॉल्ट), -1=बंद |
| `x_parallel_safe` | bool | एकमेकांवर अवलंबून नसलेले कॉल एकाच वेळी चालू शकतात का |
| `function.name` | str | **आवश्यक**. टूलचे नाव (लहान अक्षरे + अंक + अंडरस्कोर) |
| `function.description` | str | **आवश्यक**. वर्णन |
| `function.x_search_terms` | list[str] | i18n ला सपोर्ट करणारे शोध कीवर्ड (`_(...)` मध्ये गुंडाळा) |
| `function.x_search_terms_en` | list[str] | ठरावीक इंग्रजी शोध कीवर्ड |
| `function.parameters` | dict | पॅरामीटरची व्याख्या (OpenAI function calling स्वरूप) |

______________________________________________________________________

## 5. आंतरराष्ट्रीयीकरण (i18n)

### भाषांतर कसे चालते

`make_tool_translator(__file__)` कॉल केल्यावर त्याच डिरेक्टरीतील त्याच मूळ नावाच्या `.json` फाइलमधून भाषांतरे लोड होतात.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### भाषांतर की वापरणे

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON फाइलचे स्वरूप

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

टूलच्या JSON फाइलमध्ये फक्त इंग्रजीव्यतिरिक्त इतर भाषांतील भाषांतरे असतात. Python मधील `default=` मूल्ये हा इंग्रजीचा अधिकृत स्रोत आहे, आणि `x_search_terms_en` मध्ये ठरावीक इंग्रजी शोध कीवर्ड असतात. सपोर्ट असलेल्या भाषा कोडसाठी भाषांतराच्या सध्याच्या JSON फाइल्स पाहा.

______________________________________________________________________

## 6. टेस्टिंग आणि डीबगिंग

### सिंटॅक्स तपासणी

```bash
python -m py_compile my_tool.py
```

### टूल लोड झाल्याची खात्री करणे

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### त्रुटी लॉग

टूल लोड होताना आलेल्या त्रुटी stderr वर दाखवल्या जातात. तुमचे टूल लोड होत नसल्यास uag चे स्टार्टअप लॉग तपासा.

______________________________________________________________________

## 7. संदर्भ उदाहरणे

### Python टूलची उदाहरणे

- `date_calc_tool.py` (`src/uagent/tools/`) — तारखांची गणना. बाहेरील डिरेक्टरीत कॉपी करा आणि हवे तसे बदला.
- `calculator_tool.py` (`src/uagent/tools/`) — कॅल्क्युलेटर.

### Rust टूलची उदाहरणे

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID तयार करणे
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — slug मध्ये रूपांतर

`_tool.py` आणि `.pyd` फाइल्स बाह्य टूल म्हणून वापरण्यासाठी `UAGENT_EXTERNAL_TOOLS_DIRS` मधील एखाद्या डिरेक्टरीत कॉपी करा.

### बाह्य टूलच्या डिरेक्टरी सेट करणे

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

अनेक डिरेक्टरी `:` (Linux/macOS) किंवा `;` (Windows) ने वेगळ्या करता येतात. जुन्या आवृत्त्यांशी सुसंगततेसाठी `UAGENT_EXTERNAL_TOOLS_DIR` (एकवचनी) हेही चालते.
