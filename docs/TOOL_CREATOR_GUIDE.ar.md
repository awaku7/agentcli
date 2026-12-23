# دليل إنشاء الأدوات

يشرح هذا الدليل كيفية إضافة أدواتك الخاصة إلى uag **دون تعديل uag نفسه**.
إذا أردت إضافة أداة مباشرة إلى شجرة الشيفرة المصدرية لـ uag، فراجع [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## جدول المحتويات

0. [البدء السريع: أمر إنشاء الهيكل](#0-البدء-السريع-أمر-إنشاء-الهيكل)
1. [البنية الأساسية للأداة](#1-البنية-الأساسية-للأداة)
1. [إنشاء أداة Python](#2-إنشاء-أداة-python)
1. [إنشاء أداة Rust + Python](#3-إنشاء-أداة-rust--python)
1. [مرجع TOOL_SPEC](#4-مرجع-tool_spec)
1. [التدويل (i18n)](#5-التدويل-i18n)
1. [الاختبار وتصحيح الأخطاء](#6-الاختبار-وتصحيح-الأخطاء)
1. [أمثلة مرجعية](#7-أمثلة-مرجعية)

______________________________________________________________________

## 0. البدء السريع: أمر إنشاء الهيكل

أسهل طريقة لإنشاء أداة جديدة هي استخدام الأمر **`:tools create`** في موجّه CLI. يُنشئ هذا الأمر الملفات الأساسية تلقائيًا.

### الاستخدام

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| الوسيط | مطلوب | الوصف |
|----------|----------|-------------|
| `<name>` | نعم | اسم الأداة (مثل `my_search`, `file_processor`) |
| `--lang` | لا | `python` (الافتراضي) أو `rust` |
| `--description` | لا | وصف قصير للأداة |
| `--output-dir` | لا | مجلد الإخراج (الافتراضي: أول مسار في `UAGENT_EXTERNAL_TOOLS_DIRS` أو المجلد الحالي) |

### أمثلة

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### ما الذي يتم إنشاؤه

**Python (`--lang python`)**:

- `<name>_tool.py` — تنفيذ الأداة مع `TOOL_SPEC` و `run_tool()`
- `<name>_tool.json` — قالب ترجمة i18n

كلا الملفين جاهز للاستخدام. ضعهما في أحد مجلدات `UAGENT_EXTERNAL_TOOLS_DIRS` ثم أعد تشغيل الوكيل (أو شغّل `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — مجلد مشروع Cargo يحتوي على `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — مغلّف Python يحمّل ملف `.pyd` المُصرَّف

بعد إنشاء الهيكل، نفّذ البناء والتثبيت:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

ثم ضع `<name>_tool.py` وملف `.pyd` الناتج عن البناء في أحد مجلدات `UAGENT_EXTERNAL_TOOLS_DIRS` وأعد تشغيل الوكيل.

______________________________________________________________________

## 1. البنية الأساسية للأداة

تتكوّن الأداة من العناصر التالية:

| العنصر | مطلوب | الوصف |
|---------|----------|-------------|
| `TOOL_SPEC` | نعم | قاموس يحدد اسم الأداة ووصفها ومعاملاتها |
| `run_tool(args)` | نعم | الدالة التي تُنفَّذ عند استدعاء الأداة. `args` قاموس، والقيمة المُعادة سلسلة نصية. |
| i18n JSON | مستحسن | ملف JSON للترجمة (الاسم الأساسي نفسه، `<name>_tool.json`) |

### أصغر أداة Python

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

## 2. إنشاء أداة Python

### الخطوات

1. **عيّن متغير البيئة `UAGENT_EXTERNAL_TOOLS_DIRS`** (إذا لم يكن معيّنًا من قبل)

   مثال:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   يمكن الفصل بين عدة مجلدات باستخدام `:` (Linux/macOS) أو `;` (Windows). كما أن `UAGENT_EXTERNAL_TOOLS_DIR` (بصيغة المفرد) مدعوم للتوافق مع الإصدارات السابقة.

1. **أنشئ ملف Python**

   يمكنك اختيار اسم الملف بحرية، لكن يُستحسن استخدام الصيغة `<name>_tool.py` (مثل `my_tool.py`).

1. **نفّذ العناصر المطلوبة**

   - القاموس `TOOL_SPEC`
   - الدالة `run_tool(args)`
   - اختياريًا، ملف JSON لـ i18n

1. **أعد تشغيل الوكيل** (أو شغّل الأداة `system_reload`)

### القالب الكامل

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

راجع [القسم 5](#5-التدويل-i18n) لمزيد من التفاصيل حول i18n.

______________________________________________________________________

## 3. إنشاء أداة Rust + Python

التنفيذ بلغة Rust مثالي للمهام التي يكون فيها الأداء حاسمًا (معالجة البيانات الكثيفة، والتشفير، ومعالجة الملفات، وما إلى ذلك).
يستطيع uag تحميل ملفات `.pyd` المبنية مسبقًا مباشرة، لذلك **لا يحتاج المستخدمون النهائيون إلى `pip install`**.

### بنية الأداة

تتكوّن أداة Rust من الملفات التالية:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

للتوزيع، ضع ملفات `_tool.py` + `_tool.json` + `.pyd` في أحد مجلدات `UAGENT_EXTERNAL_TOOLS_DIRS`.

### الخطوات

#### الخطوة 1: أنشئ مشروع Rust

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

#### الخطوة 2: التنفيذ بلغة Rust (src/lib.rs)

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

**نقاط مهمة:**

- أتِح الدوال باستخدام `#[pyfunction(name = "run_<name>")]`
- نوع القيمة المُعادة هو `PyResult<String>`
- يجب أن يطابق اسم دالة `#[pymodule]` اسم الـ crate (`my_rust_tools`)

#### الخطوة 3: البناء

```bash
cd my_rust_tool
cargo build --release
```

Windows: أعد تسمية `target/release/my_rust_tools.dll` إلى `my_rust_tools.pyd`
Linux: أعد تسمية `target/release/libmy_rust_tools.so` إلى `my_rust_tools.so`
macOS: أعد تسمية `target/release/libmy_rust_tools.dylib` إلى `my_rust_tools.so`

أو باستخدام maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### الخطوة 4: أنشئ مغلّف Python

أنشئ `my_rust_tool.py` في أحد مجلدات `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**ترتيب البحث في `load_rust_pyd()`:**

1. يبحث عن `<module_name>.pyd` (أو `.so`) في المجلد نفسه الذي يوجد فيه ملف `.py` الخاص بالمغلّف
1. وإن لم يجده، يستخدم وحدة مثبّتة عبر pip

#### الخطوة 5: التوزيع

لا يلزم سوى هذه الملفات الثلاثة. **لا** يحتاج المستخدمون النهائيون إلى أي `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### ملاحظات

- **عند البناء فقط:** يلزم وجود أدوات Rust و `maturin`
  ```bash
  pip install maturin
  ```
- يجب أن يطابق اسم crate الخاص بـ Rust (`[lib] name`, `Cargo.toml`) الوسيط الأول للدالة `load_rust_pyd()`
- يمكن أن يختلف اسم المغلّف عن اسم ملف `.pyd` ما دام كلاهما في المجلد نفسه

______________________________________________________________________

## 4. مرجع TOOL_SPEC

### البنية الأساسية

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

### الخصائص

| الحقل | النوع | الوصف |
|-------|------|-------------|
| `type` | str | دائمًا `"function"` |
| `x_build` | str | `"rust"` للتنفيذ بلغة Rust (يُحذف مع Python) |
| `tool_level` | int | 0=مفعّلة، 1=مشروطة (الافتراضي)، -1=معطّلة |
| `x_parallel_safe` | bool | هل يمكن تشغيل الاستدعاءات المستقلة في الوقت نفسه |
| `function.name` | str | **مطلوب**. اسم الأداة (أحرف صغيرة + أرقام + شرطة سفلية) |
| `function.description` | str | **مطلوب**. الوصف |
| `function.x_search_terms` | list[str] | كلمات بحث تدعم i18n (ضعها داخل `_(...)`) |
| `function.x_search_terms_en` | list[str] | كلمات بحث إنجليزية ثابتة |
| `function.parameters` | dict | تعريف المعاملات (بصيغة function calling من OpenAI) |

______________________________________________________________________

## 5. التدويل (i18n)

### آلية الترجمة

يؤدي استدعاء `make_tool_translator(__file__)` إلى تحميل الترجمات من ملف `.json` له الاسم الأساسي نفسه في المجلد نفسه.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### استخدام مفاتيح الترجمة

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### صيغة ملف JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

لا يخزّن ملف JSON الخاص بالأداة سوى الترجمات إلى اللغات غير الإنجليزية. قيم `default=` في Python هي المصدر الإنجليزي المعتمد، ويخزّن `x_search_terms_en` كلمات بحث إنجليزية ثابتة. راجع ملفات JSON الموجودة للترجمات لمعرفة رموز اللغات المدعومة.

______________________________________________________________________

## 6. الاختبار وتصحيح الأخطاء

### فحص الصياغة

```bash
python -m py_compile my_tool.py
```

### التحقق من تحميل الأداة

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### سجلات الأخطاء

تُطبع الأخطاء التي تحدث أثناء تحميل الأدوات في stderr. إذا لم تُحمَّل أداتك، فراجع سجلات بدء تشغيل uag.

______________________________________________________________________

## 7. أمثلة مرجعية

### أمثلة على أدوات Python

- `date_calc_tool.py` (`src/uagent/tools/`) — حساب التواريخ. انسخه إلى مجلد خارجي وخصّصه.
- `calculator_tool.py` (`src/uagent/tools/`) — آلة حاسبة.

### أمثلة على أدوات Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — إنشاء UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — التحويل إلى slug

انسخ ملفات `_tool.py` و `.pyd` إلى أحد مجلدات `UAGENT_EXTERNAL_TOOLS_DIRS` لاستخدامها كأدوات خارجية.

### إعداد مجلدات الأدوات الخارجية

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

يمكن الفصل بين عدة مجلدات باستخدام `:` (Linux/macOS) أو `;` (Windows). كما أن `UAGENT_EXTERNAL_TOOLS_DIR` (بصيغة المفرد) مدعوم للتوافق مع الإصدارات السابقة.
