# راهنمای ساخت ابزار

این راهنما توضیح می‌دهد که چگونه ابزارهای خود را **بدون تغییر دادن خود uag** به uag اضافه کنید.
اگر می‌خواهید ابزاری را مستقیماً به درخت کد منبع uag اضافه کنید، [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md) را ببینید.

______________________________________________________________________

## فهرست مطالب

0. [شروع سریع: دستور ساخت اسکلت](#0-شروع-سریع-دستور-ساخت-اسکلت)
1. [ساختار پایه ابزار](#1-ساختار-پایه-ابزار)
1. [ساخت ابزار Python](#2-ساخت-ابزار-python)
1. [ساخت ابزار Rust + Python](#3-ساخت-ابزار-rust--python)
1. [مرجع TOOL_SPEC](#4-مرجع-tool_spec)
1. [بین‌المللی‌سازی (i18n)](#5-بینالمللیسازی-i18n)
1. [آزمایش و اشکال‌زدایی](#6-آزمایش-و-اشکالزدایی)
1. [نمونه‌های مرجع](#7-نمونههای-مرجع)

______________________________________________________________________

## 0. شروع سریع: دستور ساخت اسکلت

ساده‌ترین راه برای ساخت ابزار جدید، استفاده از دستور **`:tools create`** در اعلان CLI است. این دستور فایل‌های پایه را به‌طور خودکار ایجاد می‌کند.

### نحوه استفاده

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| آرگومان | الزامی | توضیح |
|----------|----------|-------------|
| `<name>` | بله | نام ابزار (مثلاً `my_search`, `file_processor`) |
| `--lang` | خیر | `python` (پیش‌فرض) یا `rust` |
| `--description` | خیر | توضیح کوتاه ابزار |
| `--output-dir` | خیر | پوشه خروجی (پیش‌فرض: نخستین مسیر در `UAGENT_EXTERNAL_TOOLS_DIRS` یا پوشه جاری) |

### مثال‌ها

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### چه چیزهایی ایجاد می‌شود

**Python (`--lang python`)**:

- `<name>_tool.py` — پیاده‌سازی ابزار با `TOOL_SPEC` و `run_tool()`
- `<name>_tool.json` — الگوی ترجمه i18n

هر دو فایل آماده استفاده‌اند. آن‌ها را در یکی از پوشه‌های `UAGENT_EXTERNAL_TOOLS_DIRS` قرار دهید و عامل را دوباره راه‌اندازی کنید (یا `system_reload` را اجرا کنید).

**Rust (`--lang rust`)**:

- `<name>/` — پوشه پروژه Cargo شامل `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — پوشش Python که فایل `.pyd` کامپایل‌شده را بارگذاری می‌کند

پس از ساخت اسکلت، بسازید و نصب کنید:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

سپس `<name>_tool.py` و فایل `.pyd` ساخته‌شده را در یکی از پوشه‌های `UAGENT_EXTERNAL_TOOLS_DIRS` قرار دهید و عامل را دوباره راه‌اندازی کنید.

______________________________________________________________________

## 1. ساختار پایه ابزار

هر ابزار از اجزای زیر تشکیل می‌شود:

| جزء | الزامی | توضیح |
|---------|----------|-------------|
| `TOOL_SPEC` | بله | دیکشنری تعریف‌کننده نام، توضیح و پارامترهای ابزار |
| `run_tool(args)` | بله | تابعی که هنگام فراخوانی ابزار اجرا می‌شود. `args` یک دیکشنری است و مقدار بازگشتی یک رشته است. |
| i18n JSON | توصیه‌شده | فایل JSON ترجمه (با همان نام پایه، `<name>_tool.json`) |

### کوچک‌ترین ابزار Python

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

## 2. ساخت ابزار Python

### مراحل

1. **متغیر محیطی `UAGENT_EXTERNAL_TOOLS_DIRS` را تنظیم کنید** (اگر هنوز تنظیم نشده است)

   مثال:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   چند پوشه را می‌توان با `:` (Linux/macOS) یا `;` (Windows) از هم جدا کرد. برای سازگاری با نسخه‌های قبلی، `UAGENT_EXTERNAL_TOOLS_DIR` (مفرد) نیز پشتیبانی می‌شود.

1. **یک فایل Python بسازید**

   نام فایل دلخواه است، اما قالب `<name>_tool.py` توصیه می‌شود (مثلاً `my_tool.py`).

1. **اجزای الزامی را پیاده‌سازی کنید**

   - دیکشنری `TOOL_SPEC`
   - تابع `run_tool(args)`
   - در صورت نیاز، یک فایل JSON برای i18n

1. **عامل را دوباره راه‌اندازی کنید** (یا ابزار `system_reload` را اجرا کنید)

### الگوی کامل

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

برای جزئیات i18n به [بخش ۵](#5-بینالمللیسازی-i18n) مراجعه کنید.

______________________________________________________________________

## 3. ساخت ابزار Rust + Python

پیاده‌سازی با Rust برای کارهایی که کارایی در آن‌ها حیاتی است (پردازش سنگین داده، رمزنگاری، پردازش فایل و غیره) ایده‌آل است.
uag می‌تواند فایل‌های `.pyd` از پیش ساخته‌شده را مستقیماً بارگذاری کند، بنابراین **کاربران نهایی به `pip install` نیاز ندارند**.

### ساختار ابزار

یک ابزار Rust از فایل‌های زیر تشکیل می‌شود:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

برای توزیع، فایل‌های `_tool.py` + `_tool.json` + `.pyd` را در یکی از پوشه‌های `UAGENT_EXTERNAL_TOOLS_DIRS` قرار دهید.

### مراحل

#### مرحله 1: پروژه Rust را بسازید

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

#### مرحله 2: پیاده‌سازی Rust (src/lib.rs)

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

**نکات مهم:**

- توابع را با `#[pyfunction(name = "run_<name>")]` در دسترس قرار دهید
- نوع بازگشتی `PyResult<String>` است
- نام تابع `#[pymodule]` باید با نام crate (`my_rust_tools`) یکسان باشد

#### مرحله 3: ساخت

```bash
cd my_rust_tool
cargo build --release
```

Windows: نام `target/release/my_rust_tools.dll` را به `my_rust_tools.pyd` تغییر دهید
Linux: نام `target/release/libmy_rust_tools.so` را به `my_rust_tools.so` تغییر دهید
macOS: نام `target/release/libmy_rust_tools.dylib` را به `my_rust_tools.so` تغییر دهید

یا با استفاده از maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### مرحله 4: پوشش Python را بسازید

فایل `my_rust_tool.py` را در یکی از پوشه‌های `UAGENT_EXTERNAL_TOOLS_DIRS` بسازید:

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

**ترتیب جست‌وجوی `load_rust_pyd()`:**

1. در همان پوشه‌ای که فایل `.py` پوشش قرار دارد به دنبال `<module_name>.pyd` (یا `.so`) می‌گردد
1. اگر پیدا نشود، از ماژول نصب‌شده با pip استفاده می‌کند

#### مرحله 5: توزیع

فقط همین ۳ فایل لازم است. کاربران نهایی به هیچ `pip install` نیاز **ندارند**.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### نکته‌ها

- **فقط هنگام ساخت:** زنجیره‌ابزار Rust و `maturin` لازم است
  ```bash
  pip install maturin
  ```
- نام crate در Rust (`[lib] name`, `Cargo.toml`) باید با نخستین آرگومان `load_rust_pyd()` یکسان باشد
- نام فایل پوشش و نام فایل `.pyd` می‌توانند متفاوت باشند، به شرط آنکه هر دو در یک پوشه باشند

______________________________________________________________________

## 4. مرجع TOOL_SPEC

### ساختار پایه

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

### ویژگی‌ها

| فیلد | نوع | توضیح |
|-------|------|-------------|
| `type` | str | همیشه `"function"` |
| `x_build` | str | `"rust"` برای پیاده‌سازی Rust (برای Python حذف می‌شود) |
| `tool_level` | int | 0=فعال، 1=مشروط (پیش‌فرض)، -1=غیرفعال |
| `x_parallel_safe` | bool | آیا فراخوانی‌های مستقل می‌توانند هم‌زمان اجرا شوند |
| `function.name` | str | **الزامی**. نام ابزار (حروف کوچک + رقم + زیرخط) |
| `function.description` | str | **الزامی**. توضیح |
| `function.x_search_terms` | list[str] | کلیدواژه‌های جست‌وجو با پشتیبانی i18n (درون `_(...)` قرار دهید) |
| `function.x_search_terms_en` | list[str] | کلیدواژه‌های ثابت جست‌وجو به انگلیسی |
| `function.parameters` | dict | تعریف پارامترها (قالب function calling در OpenAI) |

______________________________________________________________________

## 5. بین‌المللی‌سازی (i18n)

### سازوکار ترجمه

فراخوانی `make_tool_translator(__file__)` ترجمه‌ها را از فایل `.json` با همان نام پایه در همان پوشه بارگذاری می‌کند.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### استفاده از کلیدهای ترجمه

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### قالب فایل JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

فایل JSON ابزار فقط ترجمه‌های غیرانگلیسی را نگه می‌دارد. مقدارهای `default=` در Python منبع رسمی متن انگلیسی هستند و `x_search_terms_en` کلیدواژه‌های ثابت انگلیسی را نگه می‌دارد. برای کدهای زبان پشتیبانی‌شده، فایل‌های JSON ترجمه موجود را ببینید.

______________________________________________________________________

## 6. آزمایش و اشکال‌زدایی

### بررسی نحو

```bash
python -m py_compile my_tool.py
```

### اطمینان از بارگذاری ابزار

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### گزارش‌های خطا

خطاهای هنگام بارگذاری ابزارها در stderr چاپ می‌شوند. اگر ابزار شما بارگذاری نشد، گزارش‌های راه‌اندازی uag را بررسی کنید.

______________________________________________________________________

## 7. نمونه‌های مرجع

### نمونه‌های ابزار Python

- `date_calc_tool.py` (`src/uagent/tools/`) — محاسبه تاریخ. آن را در پوشه‌ای بیرونی کپی و سفارشی کنید.
- `calculator_tool.py` (`src/uagent/tools/`) — ماشین‌حساب.

### نمونه‌های ابزار Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — تولید UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — تبدیل به slug

فایل‌های `_tool.py` و `.pyd` را در یکی از پوشه‌های `UAGENT_EXTERNAL_TOOLS_DIRS` کپی کنید تا به‌عنوان ابزار خارجی استفاده شوند.

### تنظیم پوشه‌های ابزارهای خارجی

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

چند پوشه را می‌توان با `:` (Linux/macOS) یا `;` (Windows) از هم جدا کرد. برای سازگاری با نسخه‌های قبلی، `UAGENT_EXTERNAL_TOOLS_DIR` (مفرد) نیز پشتیبانی می‌شود.
