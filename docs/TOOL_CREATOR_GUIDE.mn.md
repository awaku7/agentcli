# Хэрэгсэл үүсгэх гарын авлага

Энэхүү гарын авлагад **uag-ийг өөрийг нь өөрчлөхгүйгээр** өөрийн хэрэгслийг uag-д хэрхэн нэмэхийг тайлбарлана.
Хэрэгслийг uag-ийн эх кодын мод руу шууд нэмэх бол [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md)-г үзнэ үү.

______________________________________________________________________

## Агуулга

0. [Шуурхай эхлэл: эх загвар үүсгэх команд](#0-шуурхай-эхлэл-эх-загвар-үүсгэх-команд)
1. [Хэрэгслийн үндсэн бүтэц](#1-хэрэгслийн-үндсэн-бүтэц)
1. [Python хэрэгсэл үүсгэх](#2-python-хэрэгсэл-үүсгэх)
1. [Rust + Python хэрэгсэл үүсгэх](#3-rust--python-хэрэгсэл-үүсгэх)
1. [TOOL_SPEC лавлагаа](#4-tool_spec-лавлагаа)
1. [Олон улсын хэлэнд нийцүүлэх (i18n)](#5-олон-улсын-хэлэнд-нийцүүлэх-i18n)
1. [Туршилт ба алдаа засвар](#6-туршилт-ба-алдаа-засвар)
1. [Лавлагаа жишээ](#7-лавлагаа-жишээ)

______________________________________________________________________

## 0. Шуурхай эхлэл: эх загвар үүсгэх команд

Шинэ хэрэгсэл үүсгэх хамгийн хялбар арга бол CLI мөрөнд **`:tools create`** командыг ашиглах явдал юм. Энэ команд үндсэн файлуудыг автоматаар үүсгэнэ.

### Хэрэглээ

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Аргумент | Заавал | Тайлбар |
|----------|----------|-------------|
| `<name>` | Тийм | Хэрэгслийн нэр (жишээ нь `my_search`, `file_processor`) |
| `--lang` | Үгүй | `python` (өгөгдмөл) эсвэл `rust` |
| `--description` | Үгүй | Хэрэгслийн товч тайлбар |
| `--output-dir` | Үгүй | Гаралтын хавтас (өгөгдмөл: `UAGENT_EXTERNAL_TOOLS_DIRS` доторх эхний зам эсвэл одоогийн хавтас) |

### Жишээ

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Юу үүсэх вэ

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC` болон `run_tool()` агуулсан хэрэгслийн хэрэгжүүлэлт
- `<name>_tool.json` — i18n орчуулгын загвар

Хоёр файл хоёулаа ашиглахад бэлэн. Тэдгээрийг `UAGENT_EXTERNAL_TOOLS_DIRS`-д заасан хавтаст байрлуулаад агентыг дахин эхлүүлнэ үү (эсвэл `system_reload`-г ажиллуулна уу).

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs` агуулсан Cargo төслийн хавтас
- `<name>_tool.py` — Хөрвүүлсэн `.pyd` файлыг ачаалдаг Python бүрхүүл

Эх загвар үүссэний дараа бүтээж суулгана:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Дараа нь `<name>_tool.py` болон бүтээсэн `.pyd` файлыг `UAGENT_EXTERNAL_TOOLS_DIRS`-д заасан хавтаст байрлуулаад агентыг дахин эхлүүлнэ үү.

______________________________________________________________________

## 1. Хэрэгслийн үндсэн бүтэц

Хэрэгсэл дараах хэсгүүдээс бүрдэнэ:

| Хэсэг | Заавал | Тайлбар |
|---------|----------|-------------|
| `TOOL_SPEC` | Тийм | Хэрэгслийн нэр, тайлбар, параметрүүдийг тодорхойлох толь |
| `run_tool(args)` | Тийм | Хэрэгслийг дуудахад ажиллах функц. `args` нь толь, буцаах утга нь тэмдэгт мөр байна. |
| i18n JSON | Зөвлөмжтэй | Орчуулгын JSON файл (ижил үндсэн нэртэй, `<name>_tool.json`) |

### Хамгийн энгийн Python хэрэгсэл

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

## 2. Python хэрэгсэл үүсгэх

### Алхмууд

1. **`UAGENT_EXTERNAL_TOOLS_DIRS` орчны хувьсагчийг тохируулна** (хэрэв тохируулаагүй бол)

   Жишээ:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Олон хавтсыг `:` (Linux/macOS) эсвэл `;` (Windows) тэмдгээр тусгаарлана. Өмнөх хувилбартай нийцүүлэх үүднээс `UAGENT_EXTERNAL_TOOLS_DIR` (ганц тоо)-г мөн дэмждэг.

1. **Python файл үүсгэнэ**

   Файлын нэрийг чөлөөтэй сонгож болох ч `<name>_tool.py` хэлбэрийг зөвлөж байна (жишээ нь `my_tool.py`).

1. **Шаардлагатай хэсгүүдийг хэрэгжүүлнэ**

   - `TOOL_SPEC` толь
   - `run_tool(args)` функц
   - Шаардлагатай бол i18n JSON файл

1. **Агентыг дахин эхлүүлнэ** (эсвэл `system_reload` хэрэгслийг ажиллуулна)

### Бүрэн загвар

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

i18n-ийн дэлгэрэнгүйг [5-р хэсгээс](#5-олон-улсын-хэлэнд-нийцүүлэх-i18n) үзнэ үү.

______________________________________________________________________

## 3. Rust + Python хэрэгсэл үүсгэх

Rust хэрэгжүүлэлт нь гүйцэтгэл чухал ажлуудад (их хэмжээний өгөгдөл боловсруулах, криптограф, файл боловсруулах гэх мэт) нэн тохиромжтой.
uag урьдчилан бүтээсэн `.pyd` файлыг шууд ачаалж чаддаг тул **эцсийн хэрэглэгчдэд `pip install` шаардлагагүй**.

### Хэрэгслийн бүтэц

Rust хэрэгсэл дараах файлуудаас бүрдэнэ:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Түгээхдээ `_tool.py` + `_tool.json` + `.pyd` файлуудыг `UAGENT_EXTERNAL_TOOLS_DIRS`-д заасан хавтаст байрлуулна.

### Алхмууд

#### Алхам 1: Rust төсөл үүсгэх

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

#### Алхам 2: Rust хэрэгжүүлэлт (src/lib.rs)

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

**Гол зүйлс:**

- Функцийг `#[pyfunction(name = "run_<name>")]` ашиглан нээлттэй болгоно
- Буцаах төрөл нь `PyResult<String>`
- `#[pymodule]` функцийн нэр crate-ийн нэртэй (`my_rust_tools`) таарах ёстой

#### Алхам 3: Бүтээх

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll`-ийн нэрийг `my_rust_tools.pyd` болгож өөрчилнө
Linux: `target/release/libmy_rust_tools.so`-ийн нэрийг `my_rust_tools.so` болгож өөрчилнө
macOS: `target/release/libmy_rust_tools.dylib`-ийн нэрийг `my_rust_tools.so` болгож өөрчилнө

Эсвэл maturin ашиглан:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Алхам 4: Python бүрхүүл үүсгэх

`UAGENT_EXTERNAL_TOOLS_DIRS`-д заасан хавтаст `my_rust_tool.py` файлыг үүсгэнэ:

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

**`load_rust_pyd()`-ийн хайх дараалал:**

1. Бүрхүүлийн `.py` файлтай ижил хавтсаас `<module_name>.pyd` (эсвэл `.so`)-г хайна
1. Олдохгүй бол pip-ээр суулгасан модулийг ашиглана

#### Алхам 5: Түгээлт

Зөвхөн эдгээр 3 файл хэрэгтэй. Эцсийн хэрэглэгчдэд ямар ч `pip install` **шаардлагагүй**.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Тэмдэглэл

- **Зөвхөн бүтээх үед:** Rust-ийн хэрэгслийн багц болон `maturin` шаардлагатай
  ```bash
  pip install maturin
  ```
- Rust crate-ийн нэр (`[lib] name`, `Cargo.toml`) нь `load_rust_pyd()`-ийн эхний аргументтай таарах ёстой
- Нэг хавтаст байгаа л бол бүрхүүл болон `.pyd` файлын нэр өөр байж болно

______________________________________________________________________

## 4. TOOL_SPEC лавлагаа

### Үндсэн бүтэц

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

### Шинж чанарууд

| Талбар | Төрөл | Тайлбар |
|-------|------|-------------|
| `type` | str | Үргэлж `"function"` |
| `x_build` | str | Rust хэрэгжүүлэлтэд `"rust"` (Python-д бичихгүй) |
| `tool_level` | int | 0=идэвхтэй, 1=нөхцөлт (өгөгдмөл), -1=идэвхгүй |
| `x_parallel_safe` | bool | Бие даасан дуудлагууд зэрэг ажиллаж болох эсэх |
| `function.name` | str | **Заавал**. Хэрэгслийн нэр (жижиг үсэг + цифр + доогуур зураас) |
| `function.description` | str | **Заавал**. Тайлбар |
| `function.x_search_terms` | list[str] | i18n дэмждэг хайлтын түлхүүр үгс (`_(...)` дотор бичнэ) |
| `function.x_search_terms_en` | list[str] | Тогтмол англи хайлтын түлхүүр үгс |
| `function.parameters` | dict | Параметрийн тодорхойлолт (OpenAI function calling хэлбэр) |

______________________________________________________________________

## 5. Олон улсын хэлэнд нийцүүлэх (i18n)

### Орчуулгын ажиллагаа

`make_tool_translator(__file__)`-г дуудахад ижил хавтас дахь ижил үндсэн нэртэй `.json` файлаас орчуулгуудыг ачаална.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Орчуулгын түлхүүр ашиглах

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON файлын хэлбэр

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Хэрэгслийн JSON файлд зөвхөн англиас бусад хэлний орчуулгыг хадгална. Python дахь `default=` утгууд нь англи хэлний албан ёсны эх сурвалж бөгөөд `x_search_terms_en` нь тогтмол англи хайлтын түлхүүр үгсийг хадгална. Дэмжигдсэн хэлний кодыг одоо байгаа орчуулгын JSON файлуудаас үзнэ үү.

______________________________________________________________________

## 6. Туршилт ба алдаа засвар

### Синтакс шалгах

```bash
python -m py_compile my_tool.py
```

### Хэрэгсэл ачаалагдсаныг шалгах

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Алдааны бүртгэл

Хэрэгсэл ачаалах үеийн алдаанууд stderr-т хэвлэгдэнэ. Хэрэв таны хэрэгсэл ачаалагдахгүй бол uag-ийн эхлэх үеийн бүртгэлийг шалгана уу.

______________________________________________________________________

## 7. Лавлагаа жишээ

### Python хэрэгслийн жишээ

- `date_calc_tool.py` (`src/uagent/tools/`) — Огноо тооцоолох. Гадаад хавтас руу хуулж, өөрийнхөөрөө өөрчилнө үү.
- `calculator_tool.py` (`src/uagent/tools/`) — Тооны машин.

### Rust хэрэгслийн жишээ

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID үүсгэх
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — slug болгон хөрвүүлэх

`_tool.py` болон `.pyd` файлуудыг гадаад хэрэгсэл болгон ашиглахын тулд `UAGENT_EXTERNAL_TOOLS_DIRS`-д заасан хавтас руу хуулна уу.

### Гадаад хэрэгслийн хавтсуудыг тохируулах

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Олон хавтсыг `:` (Linux/macOS) эсвэл `;` (Windows) тэмдгээр тусгаарлана. Өмнөх хувилбартай нийцүүлэх үүднээс `UAGENT_EXTERNAL_TOOLS_DIR` (ганц тоо)-г мөн дэмждэг.
