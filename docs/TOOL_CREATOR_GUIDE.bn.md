# টুল তৈরির নির্দেশিকা

এই নির্দেশিকায় ব্যাখ্যা করা হয়েছে কীভাবে **uag-এ কোনো পরিবর্তন না করে** এতে নিজের টুল যোগ করবেন।
সরাসরি uag-এর সোর্স ট্রিতে টুল যোগ করতে চাইলে [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md) দেখুন।

______________________________________________________________________

## সূচিপত্র

0. [দ্রুত শুরু: স্ক্যাফোল্ড কমান্ড](#0-দ্রুত-শুরু-স্ক্যাফোল্ড-কমান্ড)
1. [টুলের মূল কাঠামো](#1-টুলের-মূল-কাঠামো)
1. [Python টুল তৈরি](#2-python-টুল-তৈরি)
1. [Rust + Python টুল তৈরি](#3-rust--python-টুল-তৈরি)
1. [TOOL_SPEC রেফারেন্স](#4-tool_spec-রেফারেন্স)
1. [আন্তর্জাতিকীকরণ (i18n)](#5-আন্তর্জাতিকীকরণ-i18n)
1. [টেস্টিং ও ডিবাগিং](#6-টেস্টিং-ও-ডিবাগিং)
1. [রেফারেন্স উদাহরণ](#7-রেফারেন্স-উদাহরণ)

______________________________________________________________________

## 0. দ্রুত শুরু: স্ক্যাফোল্ড কমান্ড

নতুন টুল তৈরির সবচেয়ে সহজ উপায় হলো CLI প্রম্পটে **`:tools create`** কমান্ড ব্যবহার করা। এটি প্রাথমিক ফাইলগুলো স্বয়ংক্রিয়ভাবে তৈরি করে।

### ব্যবহার

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| আর্গুমেন্ট | আবশ্যক | বিবরণ |
|----------|----------|-------------|
| `<name>` | হ্যাঁ | টুলের নাম (যেমন `my_search`, `file_processor`) |
| `--lang` | না | `python` (ডিফল্ট) অথবা `rust` |
| `--description` | না | টুলের সংক্ষিপ্ত বিবরণ |
| `--output-dir` | না | আউটপুট ডিরেক্টরি (ডিফল্ট: `UAGENT_EXTERNAL_TOOLS_DIRS`-এর প্রথম পাথ, অথবা বর্তমান ডিরেক্টরি) |

### উদাহরণ

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### যা যা তৈরি হয়

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC` ও `run_tool()` সহ টুলের ইমপ্লিমেন্টেশন
- `<name>_tool.json` — i18n অনুবাদের টেমপ্লেট

দুটি ফাইলই ব্যবহারের জন্য প্রস্তুত। এগুলো `UAGENT_EXTERNAL_TOOLS_DIRS`-এর কোনো ডিরেক্টরিতে রেখে এজেন্ট পুনরায় চালু করুন (অথবা `system_reload` চালান)।

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs` সহ Cargo প্রজেক্ট ডিরেক্টরি
- `<name>_tool.py` — কম্পাইল করা `.pyd` লোড করার Python র‍্যাপার

স্ক্যাফোল্ড তৈরির পর বিল্ড ও ইনস্টল করুন:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

এরপর `<name>_tool.py` এবং বিল্ড করা `.pyd` ফাইল `UAGENT_EXTERNAL_TOOLS_DIRS`-এর কোনো ডিরেক্টরিতে রেখে এজেন্ট পুনরায় চালু করুন।

______________________________________________________________________

## 1. টুলের মূল কাঠামো

একটি টুল নিচের উপাদানগুলো নিয়ে গঠিত:

| উপাদান | আবশ্যক | বিবরণ |
|---------|----------|-------------|
| `TOOL_SPEC` | হ্যাঁ | টুলের নাম, বিবরণ ও প্যারামিটার নির্ধারণকারী ডিকশনারি |
| `run_tool(args)` | হ্যাঁ | টুল কল করা হলে যে ফাংশন চলে। `args` একটি ডিকশনারি, আর ফেরত মান একটি স্ট্রিং। |
| i18n JSON | প্রস্তাবিত | অনুবাদের JSON ফাইল (একই মূল নাম, `<name>_tool.json`) |

### সবচেয়ে ছোট Python টুল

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

## 2. Python টুল তৈরি

### ধাপসমূহ

1. **`UAGENT_EXTERNAL_TOOLS_DIRS` এনভায়রনমেন্ট ভেরিয়েবল সেট করুন** (আগে থেকে সেট করা না থাকলে)

   উদাহরণ:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   একাধিক ডিরেক্টরি `:` (Linux/macOS) বা `;` (Windows) দিয়ে আলাদা করা যায়। আগের সংস্করণের সঙ্গে সামঞ্জস্যের জন্য `UAGENT_EXTERNAL_TOOLS_DIR` (একবচন)-ও সমর্থিত।

1. **একটি Python ফাইল তৈরি করুন**

   ফাইলের নাম ইচ্ছেমতো দেওয়া যায়, তবে `<name>_tool.py` ধরনের নাম প্রস্তাবিত (যেমন `my_tool.py`)।

1. **আবশ্যক উপাদানগুলো লিখুন**

   - `TOOL_SPEC` ডিকশনারি
   - `run_tool(args)` ফাংশন
   - প্রয়োজনে একটি i18n JSON ফাইল

1. **এজেন্ট পুনরায় চালু করুন** (অথবা `system_reload` টুল চালান)

### সম্পূর্ণ টেমপ্লেট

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

i18n সম্পর্কে বিস্তারিত জানতে [বিভাগ ৫](#5-আন্তর্জাতিকীকরণ-i18n) দেখুন।

______________________________________________________________________

## 3. Rust + Python টুল তৈরি

যেসব কাজে পারফরম্যান্স গুরুত্বপূর্ণ (ভারী ডেটা প্রসেসিং, ক্রিপ্টোগ্রাফি, ফাইল প্রসেসিং ইত্যাদি), সেগুলোর জন্য Rust ইমপ্লিমেন্টেশন আদর্শ।
uag আগে থেকে বিল্ড করা `.pyd` ফাইল সরাসরি লোড করতে পারে, তাই **শেষ ব্যবহারকারীদের `pip install` প্রয়োজন হয় না**।

### টুলের গঠন

একটি Rust টুল নিচের ফাইলগুলো নিয়ে গঠিত:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

বিতরণের জন্য `_tool.py` + `_tool.json` + `.pyd` ফাইলগুলো `UAGENT_EXTERNAL_TOOLS_DIRS`-এর কোনো ডিরেক্টরিতে রাখুন।

### ধাপসমূহ

#### ধাপ 1: Rust প্রজেক্ট তৈরি করুন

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

#### ধাপ 2: Rust ইমপ্লিমেন্টেশন (src/lib.rs)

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

**মূল বিষয়:**

- `#[pyfunction(name = "run_<name>")]` দিয়ে ফাংশন উন্মুক্ত করুন
- রিটার্ন টাইপ হলো `PyResult<String>`
- `#[pymodule]` ফাংশনের নাম crate-এর নামের (`my_rust_tools`) সঙ্গে মিলতে হবে

#### ধাপ 3: বিল্ড করুন

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll`-এর নাম বদলে `my_rust_tools.pyd` করুন
Linux: `target/release/libmy_rust_tools.so`-এর নাম বদলে `my_rust_tools.so` করুন
macOS: `target/release/libmy_rust_tools.dylib`-এর নাম বদলে `my_rust_tools.so` করুন

অথবা maturin ব্যবহার করে:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### ধাপ 4: Python র‍্যাপার তৈরি করুন

`UAGENT_EXTERNAL_TOOLS_DIRS`-এর কোনো ডিরেক্টরিতে `my_rust_tool.py` তৈরি করুন:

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

**`load_rust_pyd()`-এর খোঁজার ক্রম:**

1. র‍্যাপারের `.py` ফাইল যে ডিরেক্টরিতে আছে, সেখানেই `<module_name>.pyd` (বা `.so`) খোঁজে
1. না পেলে pip দিয়ে ইনস্টল করা মডিউল ব্যবহার করে

#### ধাপ 5: বিতরণ

কেবল এই ৩টি ফাইল প্রয়োজন। শেষ ব্যবহারকারীদের কোনো `pip install` প্রয়োজন **হয় না**।

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### মন্তব্য

- **শুধু বিল্ডের সময়:** Rust টুলচেইন ও `maturin` প্রয়োজন
  ```bash
  pip install maturin
  ```
- Rust crate-এর নাম (`[lib] name`, `Cargo.toml`) `load_rust_pyd()`-এর প্রথম আর্গুমেন্টের সঙ্গে মিলতে হবে
- একই ডিরেক্টরিতে থাকলে র‍্যাপার ও `.pyd` ফাইলের নাম আলাদা হতে পারে

______________________________________________________________________

## 4. TOOL_SPEC রেফারেন্স

### মূল কাঠামো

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

### প্রপার্টি

| ফিল্ড | টাইপ | বিবরণ |
|-------|------|-------------|
| `type` | str | সবসময় `"function"` |
| `x_build` | str | Rust ইমপ্লিমেন্টেশনের জন্য `"rust"` (Python-এর ক্ষেত্রে বাদ দিন) |
| `tool_level` | int | 0=সক্রিয়, 1=শর্তসাপেক্ষ (ডিফল্ট), -1=নিষ্ক্রিয় |
| `x_parallel_safe` | bool | পরস্পর স্বাধীন কল একসঙ্গে চলতে পারবে কি না |
| `function.name` | str | **আবশ্যক**. টুলের নাম (ছোট হাতের অক্ষর + অঙ্ক + আন্ডারস্কোর) |
| `function.description` | str | **আবশ্যক**. বিবরণ |
| `function.x_search_terms` | list[str] | i18n সমর্থিত সার্চ কীওয়ার্ড (`_(...)` দিয়ে মুড়ে দিন) |
| `function.x_search_terms_en` | list[str] | নির্দিষ্ট ইংরেজি সার্চ কীওয়ার্ড |
| `function.parameters` | dict | প্যারামিটারের সংজ্ঞা (OpenAI function calling ফরম্যাট) |

______________________________________________________________________

## 5. আন্তর্জাতিকীকরণ (i18n)

### অনুবাদ যেভাবে কাজ করে

`make_tool_translator(__file__)` কল করলে একই ডিরেক্টরিতে থাকা একই মূল নামের `.json` ফাইল থেকে অনুবাদ লোড হয়।

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### অনুবাদ কী ব্যবহার

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON ফাইলের ফরম্যাট

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

টুলের JSON ফাইলে কেবল ইংরেজি ছাড়া অন্য ভাষার অনুবাদ থাকে। Python-এর `default=` মানগুলোই ইংরেজির মূল উৎস, আর `x_search_terms_en`-এ নির্দিষ্ট ইংরেজি সার্চ কীওয়ার্ড থাকে। সমর্থিত ভাষা কোডের জন্য বিদ্যমান অনুবাদ JSON ফাইলগুলো দেখুন।

______________________________________________________________________

## 6. টেস্টিং ও ডিবাগিং

### সিনট্যাক্স পরীক্ষা

```bash
python -m py_compile my_tool.py
```

### টুল লোড হয়েছে কি না যাচাই

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### ত্রুটির লগ

টুল লোড করার সময়কার ত্রুটি stderr-এ দেখানো হয়। আপনার টুল লোড না হলে uag-এর স্টার্টআপ লগ দেখুন।

______________________________________________________________________

## 7. রেফারেন্স উদাহরণ

### Python টুলের উদাহরণ

- `date_calc_tool.py` (`src/uagent/tools/`) — তারিখ গণনা। বাইরের কোনো ডিরেক্টরিতে কপি করে নিজের মতো বদলে নিন।
- `calculator_tool.py` (`src/uagent/tools/`) — ক্যালকুলেটর।

### Rust টুলের উদাহরণ

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID তৈরি
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — slug-এ রূপান্তর

`_tool.py` ও `.pyd` ফাইল বাহ্যিক টুল হিসেবে ব্যবহার করতে `UAGENT_EXTERNAL_TOOLS_DIRS`-এর কোনো ডিরেক্টরিতে কপি করুন।

### বাহ্যিক টুলের ডিরেক্টরি সেট করা

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

একাধিক ডিরেক্টরি `:` (Linux/macOS) বা `;` (Windows) দিয়ে আলাদা করা যায়। আগের সংস্করণের সঙ্গে সামঞ্জস্যের জন্য `UAGENT_EXTERNAL_TOOLS_DIR` (একবচন)-ও সমর্থিত।
