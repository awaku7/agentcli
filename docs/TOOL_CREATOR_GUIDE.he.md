# מדריך ליצירת כלים

מדריך זה מסביר כיצד להוסיף כלים משלכם ל-uag **בלי לשנות את uag עצמו**.
אם ברצונכם להוסיף כלי ישירות לעץ המקור של uag, ראו [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## תוכן העניינים

0. [התחלה מהירה: פקודת יצירת השלד](#0-התחלה-מהירה-פקודת-יצירת-השלד)
1. [המבנה הבסיסי של כלי](#1-המבנה-הבסיסי-של-כלי)
1. [יצירת כלי Python](#2-יצירת-כלי-python)
1. [יצירת כלי Rust + Python](#3-יצירת-כלי-rust--python)
1. [מדריך עזר ל-TOOL_SPEC](#4-מדריך-עזר-ל-tool_spec)
1. [בינאום (i18n)](#5-בינאום-i18n)
1. [בדיקות וניפוי שגיאות](#6-בדיקות-וניפוי-שגיאות)
1. [דוגמאות לעיון](#7-דוגמאות-לעיון)

______________________________________________________________________

## 0. התחלה מהירה: פקודת יצירת השלד

הדרך הקלה ביותר ליצור כלי חדש היא להשתמש בפקודה **`:tools create`** בשורת הפקודה של ה-CLI. היא יוצרת את קובצי הבסיס באופן אוטומטי.

### שימוש

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| ארגומנט | חובה | תיאור |
|----------|----------|-------------|
| `<name>` | כן | שם הכלי (לדוגמה, `my_search`, `file_processor`) |
| `--lang` | לא | `python` (ברירת המחדל) או `rust` |
| `--description` | לא | תיאור קצר של הכלי |
| `--output-dir` | לא | תיקיית הפלט (ברירת המחדל: הנתיב הראשון ב-`UAGENT_EXTERNAL_TOOLS_DIRS`, או התיקייה הנוכחית) |

### דוגמאות

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### מה נוצר

**Python (`--lang python`)**:

- `<name>_tool.py` — מימוש הכלי עם `TOOL_SPEC` ו-`run_tool()`
- `<name>_tool.json` — תבנית תרגום i18n

שני הקבצים מוכנים לשימוש. מקמו אותם באחת התיקיות שב-`UAGENT_EXTERNAL_TOOLS_DIRS` והפעילו מחדש את הסוכן (או הריצו את `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — תיקיית פרויקט Cargo עם `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — מעטפת Python שטוענת את קובץ ה-`.pyd` המהודר

לאחר יצירת השלד, בנו והתקינו:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

לאחר מכן מקמו את `<name>_tool.py` ואת קובץ ה-`.pyd` שנבנה באחת התיקיות שב-`UAGENT_EXTERNAL_TOOLS_DIRS` והפעילו מחדש את הסוכן.

______________________________________________________________________

## 1. המבנה הבסיסי של כלי

כלי מורכב מהרכיבים הבאים:

| רכיב | חובה | תיאור |
|---------|----------|-------------|
| `TOOL_SPEC` | כן | מילון שמגדיר את השם, התיאור והפרמטרים של הכלי |
| `run_tool(args)` | כן | פונקציה שמופעלת כשקוראים לכלי. `args` הוא מילון, והערך המוחזר הוא מחרוזת. |
| i18n JSON | מומלץ | קובץ JSON של תרגומים (אותו שם בסיס, `<name>_tool.json`) |

### כלי Python מינימלי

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

## 2. יצירת כלי Python

### שלבים

1. **הגדירו את משתנה הסביבה `UAGENT_EXTERNAL_TOOLS_DIRS`** (אם עדיין אינו מוגדר)

   דוגמה:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   אפשר להפריד בין כמה תיקיות באמצעות `:` (Linux/macOS) או `;` (Windows). לשמירה על תאימות לאחור נתמך גם `UAGENT_EXTERNAL_TOOLS_DIR` (בלשון יחיד).

1. **צרו קובץ Python**

   אפשר לבחור כל שם קובץ, אך מומלץ להשתמש בתבנית `<name>_tool.py` (לדוגמה, `my_tool.py`).

1. **ממשו את רכיבי החובה**

   - המילון `TOOL_SPEC`
   - הפונקציה `run_tool(args)`
   - לבחירתכם, קובץ JSON עבור i18n

1. **הפעילו מחדש את הסוכן** (או הריצו את הכלי `system_reload`)

### תבנית מלאה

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

לפרטים על i18n ראו [סעיף 5](#5-בינאום-i18n).

______________________________________________________________________

## 3. יצירת כלי Rust + Python

מימוש ב-Rust אידיאלי למשימות שבהן הביצועים קריטיים (עיבוד נתונים כבד, קריפטוגרפיה, עיבוד קבצים וכדומה).
uag יכול לטעון ישירות קובצי `.pyd` בנויים מראש, ולכן **משתמשי הקצה אינם זקוקים ל-`pip install`**.

### מבנה הכלי

כלי Rust מורכב מהקבצים הבאים:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

להפצה, מקמו את הקבצים `_tool.py` + `_tool.json` + `.pyd` באחת התיקיות שב-`UAGENT_EXTERNAL_TOOLS_DIRS`.

### שלבים

#### שלב 1: יצירת פרויקט Rust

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

#### שלב 2: מימוש ב-Rust (src/lib.rs)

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

**נקודות חשובות:**

- חשפו פונקציות באמצעות `#[pyfunction(name = "run_<name>")]`
- סוג הערך המוחזר הוא `PyResult<String>`
- שם הפונקציה של `#[pymodule]` חייב להיות זהה לשם ה-crate (`my_rust_tools`)

#### שלב 3: בנייה

```bash
cd my_rust_tool
cargo build --release
```

Windows: שנו את השם של `target/release/my_rust_tools.dll` ל-`my_rust_tools.pyd`
Linux: שנו את השם של `target/release/libmy_rust_tools.so` ל-`my_rust_tools.so`
macOS: שנו את השם של `target/release/libmy_rust_tools.dylib` ל-`my_rust_tools.so`

או באמצעות maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### שלב 4: יצירת מעטפת Python

צרו את `my_rust_tool.py` באחת התיקיות שב-`UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**סדר החיפוש של `load_rust_pyd()`:**

1. מחפשת את `<module_name>.pyd` (או `.so`) באותה תיקייה שבה נמצא קובץ ה-`.py` של המעטפת
1. אם לא נמצא, משתמשת במודול שהותקן באמצעות pip

#### שלב 5: הפצה

נדרשים רק 3 הקבצים האלה. משתמשי הקצה **אינם** זקוקים ל-`pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### הערות

- **בזמן הבנייה בלבד:** נדרשים כלי הפיתוח של Rust ו-`maturin`
  ```bash
  pip install maturin
  ```
- שם ה-crate של Rust (`[lib] name`, `Cargo.toml`) חייב להיות זהה לארגומנט הראשון של `load_rust_pyd()`
- שמות המעטפת וקובץ ה-`.pyd` יכולים להיות שונים, כל עוד שניהם נמצאים באותה תיקייה

______________________________________________________________________

## 4. מדריך עזר ל-TOOL_SPEC

### מבנה בסיסי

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

### מאפיינים

| שדה | סוג | תיאור |
|-------|------|-------------|
| `type` | str | תמיד `"function"` |
| `x_build` | str | `"rust"` עבור מימוש ב-Rust (יש להשמיט עבור Python) |
| `tool_level` | int | 0=מופעל, 1=מותנה (ברירת המחדל), -1=מושבת |
| `x_parallel_safe` | bool | האם קריאות בלתי תלויות יכולות לרוץ בו-זמנית |
| `function.name` | str | **חובה**. שם הכלי (אותיות קטנות + ספרות + קו תחתון) |
| `function.description` | str | **חובה**. תיאור |
| `function.x_search_terms` | list[str] | מילות חיפוש עם תמיכה ב-i18n (יש לעטוף ב-`_(...)`) |
| `function.x_search_terms_en` | list[str] | מילות חיפוש קבועות באנגלית |
| `function.parameters` | dict | הגדרת הפרמטרים (תבנית function calling של OpenAI) |

______________________________________________________________________

## 5. בינאום (i18n)

### מנגנון התרגום

קריאה ל-`make_tool_translator(__file__)` טוענת תרגומים מקובץ `.json` בעל אותו שם בסיס באותה תיקייה.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### שימוש במפתחות תרגום

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### מבנה קובץ ה-JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

קובץ ה-JSON של הכלי מכיל רק תרגומים לשפות שאינן אנגלית. ערכי `default=` ב-Python הם מקור האנגלית הקובע, ו-`x_search_terms_en` מכיל מילות חיפוש קבועות באנגלית. לקודי השפה הנתמכים, ראו את קובצי ה-JSON הקיימים של התרגומים.

______________________________________________________________________

## 6. בדיקות וניפוי שגיאות

### בדיקת תחביר

```bash
python -m py_compile my_tool.py
```

### אימות טעינת הכלי

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### יומני שגיאות

שגיאות בזמן טעינת כלים מודפסות ל-stderr. אם הכלי שלכם אינו נטען, בדקו את יומני ההפעלה של uag.

______________________________________________________________________

## 7. דוגמאות לעיון

### דוגמאות לכלי Python

- `date_calc_tool.py` (`src/uagent/tools/`) — חישוב תאריכים. העתיקו לתיקייה חיצונית והתאימו לצרכים שלכם.
- `calculator_tool.py` (`src/uagent/tools/`) — מחשבון.

### דוגמאות לכלי Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — יצירת UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — המרה ל-slug

העתיקו את קובצי `_tool.py` ו-`.pyd` לאחת התיקיות שב-`UAGENT_EXTERNAL_TOOLS_DIRS` כדי להשתמש בהם ככלים חיצוניים.

### הגדרת תיקיות לכלים חיצוניים

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

אפשר להפריד בין כמה תיקיות באמצעות `:` (Linux/macOS) או `;` (Windows). לשמירה על תאימות לאחור נתמך גם `UAGENT_EXTERNAL_TOOLS_DIR` (בלשון יחיד).
