# टूल बनाने की मार्गदर्शिका

यह मार्गदर्शिका बताती है कि **uag में कोई बदलाव किए बिना** उसमें अपने टूल कैसे जोड़ें।
अगर आप टूल को सीधे uag के सोर्स ट्री में जोड़ना चाहते हैं, तो [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md) देखें।

______________________________________________________________________

## विषय-सूची

0. [त्वरित शुरुआत: स्कैफ़ोल्ड कमांड](#0-त्वरित-शुरुआत-स्कैफ़ोल्ड-कमांड)
1. [टूल की मूल संरचना](#1-टूल-की-मूल-संरचना)
1. [Python टूल बनाना](#2-python-टूल-बनाना)
1. [Rust + Python टूल बनाना](#3-rust--python-टूल-बनाना)
1. [TOOL_SPEC संदर्भ](#4-tool_spec-संदर्भ)
1. [अंतरराष्ट्रीयकरण (i18n)](#5-अंतरराष्ट्रीयकरण-i18n)
1. [टेस्टिंग और डिबगिंग](#6-टेस्टिंग-और-डिबगिंग)
1. [संदर्भ उदाहरण](#7-संदर्भ-उदाहरण)

______________________________________________________________________

## 0. त्वरित शुरुआत: स्कैफ़ोल्ड कमांड

नया टूल बनाने का सबसे आसान तरीका CLI प्रॉम्प्ट पर **`:tools create`** कमांड का उपयोग करना है। यह शुरुआती फ़ाइलें अपने आप बना देता है।

### उपयोग

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| आर्ग्युमेंट | आवश्यक | विवरण |
|----------|----------|-------------|
| `<name>` | हाँ | टूल का नाम (जैसे `my_search`, `file_processor`) |
| `--lang` | नहीं | `python` (डिफ़ॉल्ट) या `rust` |
| `--description` | नहीं | टूल का संक्षिप्त विवरण |
| `--output-dir` | नहीं | आउटपुट डायरेक्टरी (डिफ़ॉल्ट: `UAGENT_EXTERNAL_TOOLS_DIRS` का पहला पाथ, या मौजूदा डायरेक्टरी) |

### उदाहरण

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### क्या-क्या बनता है

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC` और `run_tool()` वाला टूल इम्प्लीमेंटेशन
- `<name>_tool.json` — i18n अनुवाद का टेम्पलेट

दोनों फ़ाइलें उपयोग के लिए तैयार हैं। उन्हें `UAGENT_EXTERNAL_TOOLS_DIRS` की किसी डायरेक्टरी में रखें और एजेंट को फिर से शुरू करें (या `system_reload` चलाएँ)।

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs` वाली Cargo प्रोजेक्ट डायरेक्टरी
- `<name>_tool.py` — कंपाइल की गई `.pyd` को लोड करने वाला Python रैपर

स्कैफ़ोल्ड बनने के बाद बिल्ड और इंस्टॉल करें:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

इसके बाद `<name>_tool.py` और बिल्ड की गई `.pyd` को `UAGENT_EXTERNAL_TOOLS_DIRS` की किसी डायरेक्टरी में रखें और एजेंट को फिर से शुरू करें।

______________________________________________________________________

## 1. टूल की मूल संरचना

टूल इन हिस्सों से बनता है:

| हिस्सा | आवश्यक | विवरण |
|---------|----------|-------------|
| `TOOL_SPEC` | हाँ | टूल का नाम, विवरण और पैरामीटर तय करने वाली डिक्शनरी |
| `run_tool(args)` | हाँ | टूल को कॉल करने पर चलने वाला फ़ंक्शन। `args` एक डिक्शनरी है और लौटाया गया मान स्ट्रिंग होता है। |
| i18n JSON | अनुशंसित | अनुवाद की JSON फ़ाइल (वही मूल नाम, `<name>_tool.json`) |

### सबसे छोटा Python टूल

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

## 2. Python टूल बनाना

### चरण

1. **एनवायरनमेंट वेरिएबल `UAGENT_EXTERNAL_TOOLS_DIRS` सेट करें** (अगर पहले से सेट नहीं है)

   उदाहरण:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   कई डायरेक्टरियों को `:` (Linux/macOS) या `;` (Windows) से अलग किया जा सकता है। पुराने संस्करणों से संगतता के लिए `UAGENT_EXTERNAL_TOOLS_DIR` (एकवचन) भी समर्थित है।

1. **एक Python फ़ाइल बनाएँ**

   फ़ाइल का नाम कुछ भी हो सकता है, लेकिन `<name>_tool.py` जैसा नाम रखने की सलाह दी जाती है (जैसे `my_tool.py`)।

1. **आवश्यक हिस्से लिखें**

   - `TOOL_SPEC` डिक्शनरी
   - `run_tool(args)` फ़ंक्शन
   - वैकल्पिक रूप से, i18n की JSON फ़ाइल

1. **एजेंट को फिर से शुरू करें** (या `system_reload` टूल चलाएँ)

### पूरा टेम्पलेट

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

i18n की जानकारी के लिए [अनुभाग 5](#5-अंतरराष्ट्रीयकरण-i18n) देखें।

______________________________________________________________________

## 3. Rust + Python टूल बनाना

Rust इम्प्लीमेंटेशन उन कामों के लिए बढ़िया है जिनमें परफ़ॉर्मेंस अहम हो (भारी डेटा प्रोसेसिंग, क्रिप्टोग्राफ़ी, फ़ाइल प्रोसेसिंग आदि)।
uag पहले से बिल्ड की गई `.pyd` फ़ाइलें सीधे लोड कर सकता है, इसलिए **अंतिम उपयोगकर्ताओं को `pip install` की ज़रूरत नहीं होती**।

### टूल की संरचना

Rust टूल इन फ़ाइलों से बनता है:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

वितरण के लिए `_tool.py` + `_tool.json` + `.pyd` फ़ाइलों को `UAGENT_EXTERNAL_TOOLS_DIRS` की किसी डायरेक्टरी में रखें।

### चरण

#### चरण 1: Rust प्रोजेक्ट बनाएँ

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

#### चरण 2: Rust इम्प्लीमेंटेशन (src/lib.rs)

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

**मुख्य बातें:**

- फ़ंक्शन को `#[pyfunction(name = "run_<name>")]` से उपलब्ध कराएँ
- रिटर्न टाइप `PyResult<String>` है
- `#[pymodule]` फ़ंक्शन का नाम crate के नाम (`my_rust_tools`) से मेल खाना चाहिए

#### चरण 3: बिल्ड करें

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll` का नाम बदलकर `my_rust_tools.pyd` करें
Linux: `target/release/libmy_rust_tools.so` का नाम बदलकर `my_rust_tools.so` करें
macOS: `target/release/libmy_rust_tools.dylib` का नाम बदलकर `my_rust_tools.so` करें

या maturin का उपयोग करके:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### चरण 4: Python रैपर बनाएँ

`UAGENT_EXTERNAL_TOOLS_DIRS` की किसी डायरेक्टरी में `my_rust_tool.py` बनाएँ:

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

**`load_rust_pyd()` के खोजने का क्रम:**

1. रैपर की `.py` फ़ाइल वाली डायरेक्टरी में ही `<module_name>.pyd` (या `.so`) खोजता है
1. न मिलने पर pip से इंस्टॉल किए गए मॉड्यूल का उपयोग करता है

#### चरण 5: वितरण

केवल ये 3 फ़ाइलें चाहिए। अंतिम उपयोगकर्ताओं को किसी `pip install` की ज़रूरत **नहीं** होती।

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### ध्यान दें

- **केवल बिल्ड के समय:** Rust टूलचेन और `maturin` ज़रूरी हैं
  ```bash
  pip install maturin
  ```
- Rust crate का नाम (`[lib] name`, `Cargo.toml`) `load_rust_pyd()` के पहले आर्ग्युमेंट से मेल खाना चाहिए
- रैपर और `.pyd` फ़ाइल के नाम अलग हो सकते हैं, बशर्ते दोनों एक ही डायरेक्टरी में हों

______________________________________________________________________

## 4. TOOL_SPEC संदर्भ

### मूल संरचना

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

### प्रॉपर्टी

| फ़ील्ड | टाइप | विवरण |
|-------|------|-------------|
| `type` | str | हमेशा `"function"` |
| `x_build` | str | Rust इम्प्लीमेंटेशन के लिए `"rust"` (Python के लिए न लिखें) |
| `tool_level` | int | 0=चालू, 1=सशर्त (डिफ़ॉल्ट), -1=बंद |
| `x_parallel_safe` | bool | क्या स्वतंत्र कॉल एक साथ चल सकते हैं |
| `function.name` | str | **आवश्यक**. टूल का नाम (छोटे अक्षर + अंक + अंडरस्कोर) |
| `function.description` | str | **आवश्यक**. विवरण |
| `function.x_search_terms` | list[str] | i18n समर्थित खोज कीवर्ड (`_(...)` में लपेटें) |
| `function.x_search_terms_en` | list[str] | तय अंग्रेज़ी खोज कीवर्ड |
| `function.parameters` | dict | पैरामीटर की परिभाषा (OpenAI function calling फ़ॉर्मैट) |

______________________________________________________________________

## 5. अंतरराष्ट्रीयकरण (i18n)

### अनुवाद कैसे काम करता है

`make_tool_translator(__file__)` को कॉल करने पर उसी डायरेक्टरी में मौजूद, समान मूल नाम वाली `.json` फ़ाइल से अनुवाद लोड होते हैं।

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### अनुवाद कुंजियों का उपयोग

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON फ़ाइल का फ़ॉर्मैट

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

टूल की JSON फ़ाइल में केवल अंग्रेज़ी के अलावा दूसरी भाषाओं के अनुवाद रखे जाते हैं। Python के `default=` मान अंग्रेज़ी का मूल स्रोत हैं, और `x_search_terms_en` में तय अंग्रेज़ी खोज कीवर्ड रखे जाते हैं। समर्थित भाषा कोड के लिए अनुवाद की मौजूदा JSON फ़ाइलें देखें।

______________________________________________________________________

## 6. टेस्टिंग और डिबगिंग

### सिंटैक्स की जाँच

```bash
python -m py_compile my_tool.py
```

### टूल लोड होने की पुष्टि

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### त्रुटि लॉग

टूल लोड होते समय आई त्रुटियाँ stderr पर दिखाई जाती हैं। अगर आपका टूल लोड नहीं होता, तो uag के स्टार्टअप लॉग देखें।

______________________________________________________________________

## 7. संदर्भ उदाहरण

### Python टूल के उदाहरण

- `date_calc_tool.py` (`src/uagent/tools/`) — तारीख की गणना। किसी बाहरी डायरेक्टरी में कॉपी करके अपने हिसाब से बदलें।
- `calculator_tool.py` (`src/uagent/tools/`) — कैलकुलेटर।

### Rust टूल के उदाहरण

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID बनाना
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — slug में बदलना

`_tool.py` और `.pyd` फ़ाइलों को बाहरी टूल की तरह इस्तेमाल करने के लिए `UAGENT_EXTERNAL_TOOLS_DIRS` की किसी डायरेक्टरी में कॉपी करें।

### बाहरी टूल की डायरेक्टरियाँ सेट करना

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

कई डायरेक्टरियों को `:` (Linux/macOS) या `;` (Windows) से अलग किया जा सकता है। पुराने संस्करणों से संगतता के लिए `UAGENT_EXTERNAL_TOOLS_DIR` (एकवचन) भी समर्थित है।
