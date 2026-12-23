# คู่มือการสร้างเครื่องมือ

คู่มือนี้อธิบายวิธีเพิ่มเครื่องมือของคุณเองลงใน uag **โดยไม่ต้องแก้ไขตัว uag**
หากต้องการเพิ่มเครื่องมือลงในซอร์สโค้ดของ uag โดยตรง โปรดดู [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md)

______________________________________________________________________

## สารบัญ

0. [เริ่มต้นอย่างรวดเร็ว: คำสั่งสร้างโครงร่าง](#0-เริ่มต้นอย่างรวดเร็ว-คำสั่งสร้างโครงร่าง)
1. [โครงสร้างพื้นฐานของเครื่องมือ](#1-โครงสร้างพื้นฐานของเครื่องมือ)
1. [การสร้างเครื่องมือ Python](#2-การสร้างเครื่องมือ-python)
1. [การสร้างเครื่องมือ Rust + Python](#3-การสร้างเครื่องมือ-rust--python)
1. [ข้อมูลอ้างอิง TOOL_SPEC](#4-ข้อมูลอ้างอิง-tool_spec)
1. [การรองรับหลายภาษา (i18n)](#5-การรองรับหลายภาษา-i18n)
1. [การทดสอบและการดีบัก](#6-การทดสอบและการดีบัก)
1. [ตัวอย่างอ้างอิง](#7-ตัวอย่างอ้างอิง)

______________________________________________________________________

## 0. เริ่มต้นอย่างรวดเร็ว: คำสั่งสร้างโครงร่าง

วิธีที่ง่ายที่สุดในการสร้างเครื่องมือใหม่คือใช้คำสั่ง **`:tools create`** ที่พรอมต์ของ CLI คำสั่งนี้จะสร้างไฟล์พื้นฐานให้โดยอัตโนมัติ

### วิธีใช้

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| อาร์กิวเมนต์ | จำเป็น | คำอธิบาย |
|----------|----------|-------------|
| `<name>` | ใช่ | ชื่อเครื่องมือ (เช่น `my_search`, `file_processor`) |
| `--lang` | ไม่ | `python` (ค่าเริ่มต้น) หรือ `rust` |
| `--description` | ไม่ | คำอธิบายสั้น ๆ ของเครื่องมือ |
| `--output-dir` | ไม่ | ไดเรกทอรีปลายทาง (ค่าเริ่มต้น: พาธแรกใน `UAGENT_EXTERNAL_TOOLS_DIRS` หรือไดเรกทอรีปัจจุบัน) |

### ตัวอย่าง

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### สิ่งที่ถูกสร้างขึ้น

**Python (`--lang python`)**:

- `<name>_tool.py` — ส่วนการทำงานของเครื่องมือที่มี `TOOL_SPEC` และ `run_tool()`
- `<name>_tool.json` — เทมเพลตคำแปล i18n

ทั้งสองไฟล์พร้อมใช้งานทันที วางไว้ในไดเรกทอรีที่ระบุใน `UAGENT_EXTERNAL_TOOLS_DIRS` แล้วรีสตาร์ตเอเจนต์ (หรือรัน `system_reload`)

**Rust (`--lang rust`)**:

- `<name>/` — ไดเรกทอรีโปรเจกต์ Cargo ที่มี `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — ตัวครอบ Python ที่โหลดไฟล์ `.pyd` ที่คอมไพล์แล้ว

หลังจากสร้างโครงร่างแล้ว ให้บิลด์และติดตั้ง:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

จากนั้นวาง `<name>_tool.py` และไฟล์ `.pyd` ที่บิลด์แล้วในไดเรกทอรีที่ระบุใน `UAGENT_EXTERNAL_TOOLS_DIRS` แล้วรีสตาร์ตเอเจนต์

______________________________________________________________________

## 1. โครงสร้างพื้นฐานของเครื่องมือ

เครื่องมือประกอบด้วยองค์ประกอบต่อไปนี้:

| องค์ประกอบ | จำเป็น | คำอธิบาย |
|---------|----------|-------------|
| `TOOL_SPEC` | ใช่ | ดิกชันนารีที่กำหนดชื่อ คำอธิบาย และพารามิเตอร์ของเครื่องมือ |
| `run_tool(args)` | ใช่ | ฟังก์ชันที่ทำงานเมื่อเครื่องมือถูกเรียก `args` เป็นดิกชันนารี และค่าที่ส่งกลับเป็นสตริง |
| i18n JSON | แนะนำ | ไฟล์ JSON คำแปล (ชื่อฐานเดียวกัน `<name>_tool.json`) |

### เครื่องมือ Python แบบเล็กที่สุด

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

## 2. การสร้างเครื่องมือ Python

### ขั้นตอน

1. **ตั้งค่าตัวแปรสภาพแวดล้อม `UAGENT_EXTERNAL_TOOLS_DIRS`** (หากยังไม่ได้ตั้งค่า)

   ตัวอย่าง:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   คั่นหลายไดเรกทอรีได้ด้วย `:` (Linux/macOS) หรือ `;` (Windows) และยังรองรับ `UAGENT_EXTERNAL_TOOLS_DIR` (รูปเอกพจน์) เพื่อให้เข้ากันได้กับเวอร์ชันก่อนหน้า

1. **สร้างไฟล์ Python**

   ตั้งชื่อไฟล์ได้อย่างอิสระ แต่แนะนำให้ใช้รูปแบบ `<name>_tool.py` (เช่น `my_tool.py`)

1. **เขียนองค์ประกอบที่จำเป็น**

   - ดิกชันนารี `TOOL_SPEC`
   - ฟังก์ชัน `run_tool(args)`
   - ไฟล์ JSON สำหรับ i18n (ไม่บังคับ)

1. **รีสตาร์ตเอเจนต์** (หรือรันเครื่องมือ `system_reload`)

### เทมเพลตฉบับเต็ม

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

ดูรายละเอียดของ i18n ได้ใน[ส่วนที่ 5](#5-การรองรับหลายภาษา-i18n)

______________________________________________________________________

## 3. การสร้างเครื่องมือ Rust + Python

การเขียนด้วย Rust เหมาะสำหรับงานที่ต้องการประสิทธิภาพสูง (การประมวลผลข้อมูลจำนวนมาก การเข้ารหัส การประมวลผลไฟล์ ฯลฯ)
uag โหลดไฟล์ `.pyd` ที่บิลด์ไว้ล่วงหน้าได้โดยตรง ดังนั้น**ผู้ใช้ปลายทางไม่จำเป็นต้องใช้ `pip install`**

### โครงสร้างของเครื่องมือ

เครื่องมือ Rust ประกอบด้วยไฟล์ต่อไปนี้:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

สำหรับการแจกจ่าย ให้วางไฟล์ `_tool.py` + `_tool.json` + `.pyd` ในไดเรกทอรีที่ระบุใน `UAGENT_EXTERNAL_TOOLS_DIRS`

### ขั้นตอน

#### ขั้นตอนที่ 1: สร้างโปรเจกต์ Rust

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

#### ขั้นตอนที่ 2: การเขียนด้วย Rust (src/lib.rs)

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

**ประเด็นสำคัญ:**

- เปิดให้เรียกใช้ฟังก์ชันด้วย `#[pyfunction(name = "run_<name>")]`
- ชนิดของค่าที่ส่งกลับคือ `PyResult<String>`
- ชื่อฟังก์ชัน `#[pymodule]` ต้องตรงกับชื่อ crate (`my_rust_tools`)

#### ขั้นตอนที่ 3: บิลด์

```bash
cd my_rust_tool
cargo build --release
```

Windows: เปลี่ยนชื่อ `target/release/my_rust_tools.dll` เป็น `my_rust_tools.pyd`
Linux: เปลี่ยนชื่อ `target/release/libmy_rust_tools.so` เป็น `my_rust_tools.so`
macOS: เปลี่ยนชื่อ `target/release/libmy_rust_tools.dylib` เป็น `my_rust_tools.so`

หรือใช้ maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### ขั้นตอนที่ 4: สร้างตัวครอบ Python

สร้าง `my_rust_tool.py` ในไดเรกทอรีที่ระบุใน `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**ลำดับการค้นหาของ `load_rust_pyd()`:**

1. ค้นหา `<module_name>.pyd` (หรือ `.so`) ในไดเรกทอรีเดียวกับไฟล์ `.py` ของตัวครอบ
1. หากไม่พบ จะใช้โมดูลที่ติดตั้งด้วย pip

#### ขั้นตอนที่ 5: การแจกจ่าย

ใช้เพียง 3 ไฟล์นี้เท่านั้น ผู้ใช้ปลายทาง**ไม่**ต้องใช้ `pip install` ใด ๆ

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### หมายเหตุ

- **เฉพาะตอนบิลด์:** ต้องมีชุดเครื่องมือ Rust และ `maturin`
  ```bash
  pip install maturin
  ```
- ชื่อ crate ของ Rust (`[lib] name`, `Cargo.toml`) ต้องตรงกับอาร์กิวเมนต์แรกของ `load_rust_pyd()`
- ชื่อไฟล์ของตัวครอบกับไฟล์ `.pyd` ไม่จำเป็นต้องเหมือนกัน ตราบใดที่อยู่ในไดเรกทอรีเดียวกัน

______________________________________________________________________

## 4. ข้อมูลอ้างอิง TOOL_SPEC

### โครงสร้างพื้นฐาน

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

### คุณสมบัติ

| ฟิลด์ | ชนิด | คำอธิบาย |
|-------|------|-------------|
| `type` | str | เป็น `"function"` เสมอ |
| `x_build` | str | `"rust"` เมื่อเขียนด้วย Rust (ไม่ต้องใส่สำหรับ Python) |
| `tool_level` | int | 0=เปิดใช้งาน, 1=มีเงื่อนไข (ค่าเริ่มต้น), -1=ปิดใช้งาน |
| `x_parallel_safe` | bool | การเรียกที่ไม่ขึ้นต่อกันทำงานพร้อมกันได้หรือไม่ |
| `function.name` | str | **จำเป็น**. ชื่อเครื่องมือ (ตัวพิมพ์เล็ก + ตัวเลข + ขีดล่าง) |
| `function.description` | str | **จำเป็น**. คำอธิบาย |
| `function.x_search_terms` | list[str] | คำค้นหาที่รองรับ i18n (ครอบด้วย `_(...)`) |
| `function.x_search_terms_en` | list[str] | คำค้นหาภาษาอังกฤษแบบคงที่ |
| `function.parameters` | dict | คำจำกัดความของพารามิเตอร์ (รูปแบบ function calling ของ OpenAI) |

______________________________________________________________________

## 5. การรองรับหลายภาษา (i18n)

### กลไกการแปล

การเรียก `make_tool_translator(__file__)` จะโหลดคำแปลจากไฟล์ `.json` ที่มีชื่อฐานเดียวกันในไดเรกทอรีเดียวกัน

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### การใช้คีย์คำแปล

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### รูปแบบไฟล์ JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

ไฟล์ JSON ของเครื่องมือเก็บเฉพาะคำแปลที่ไม่ใช่ภาษาอังกฤษ ค่า `default=` ใน Python คือต้นฉบับภาษาอังกฤษที่ใช้อ้างอิง ส่วน `x_search_terms_en` เก็บคำค้นหาภาษาอังกฤษแบบคงที่ ดูรหัสภาษาที่รองรับได้จากไฟล์ JSON คำแปลที่มีอยู่

______________________________________________________________________

## 6. การทดสอบและการดีบัก

### ตรวจสอบไวยากรณ์

```bash
python -m py_compile my_tool.py
```

### ตรวจสอบว่าโหลดเครื่องมือแล้ว

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### บันทึกข้อผิดพลาด

ข้อผิดพลาดระหว่างการโหลดเครื่องมือจะแสดงทาง stderr หากเครื่องมือของคุณไม่ถูกโหลด ให้ตรวจสอบบันทึกการเริ่มทำงานของ uag

______________________________________________________________________

## 7. ตัวอย่างอ้างอิง

### ตัวอย่างเครื่องมือ Python

- `date_calc_tool.py` (`src/uagent/tools/`) — การคำนวณวันที่ คัดลอกไปยังไดเรกทอรีภายนอกแล้วปรับแต่งได้
- `calculator_tool.py` (`src/uagent/tools/`) — เครื่องคิดเลข

### ตัวอย่างเครื่องมือ Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — การสร้าง UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — การแปลงเป็น slug

คัดลอกไฟล์ `_tool.py` และ `.pyd` ไปยังไดเรกทอรีที่ระบุใน `UAGENT_EXTERNAL_TOOLS_DIRS` เพื่อใช้เป็นเครื่องมือภายนอก

### การตั้งค่าไดเรกทอรีเครื่องมือภายนอก

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

คั่นหลายไดเรกทอรีได้ด้วย `:` (Linux/macOS) หรือ `;` (Windows) และยังรองรับ `UAGENT_EXTERNAL_TOOLS_DIR` (รูปเอกพจน์) เพื่อให้เข้ากันได้กับเวอร์ชันก่อนหน้า
