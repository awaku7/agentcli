# Hướng dẫn tạo công cụ

Hướng dẫn này giải thích cách thêm công cụ của riêng bạn vào uag **mà không cần sửa đổi chính uag**.
Nếu bạn muốn thêm công cụ trực tiếp vào cây mã nguồn của uag, hãy xem [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Mục lục

0. [Bắt đầu nhanh: Lệnh tạo khung](#0-bắt-đầu-nhanh-lệnh-tạo-khung)
1. [Cấu trúc cơ bản của công cụ](#1-cấu-trúc-cơ-bản-của-công-cụ)
1. [Tạo công cụ Python](#2-tạo-công-cụ-python)
1. [Tạo công cụ Rust + Python](#3-tạo-công-cụ-rust--python)
1. [Tham chiếu TOOL_SPEC](#4-tham-chiếu-tool_spec)
1. [Quốc tế hóa (i18n)](#5-quốc-tế-hóa-i18n)
1. [Kiểm thử và gỡ lỗi](#6-kiểm-thử-và-gỡ-lỗi)
1. [Ví dụ tham khảo](#7-ví-dụ-tham-khảo)

______________________________________________________________________

## 0. Bắt đầu nhanh: Lệnh tạo khung

Cách dễ nhất để tạo công cụ mới là dùng lệnh **`:tools create`** tại dấu nhắc CLI. Lệnh này tự động tạo các tệp khung.

### Cách dùng

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Đối số | Bắt buộc | Mô tả |
|----------|----------|-------------|
| `<name>` | Có | Tên công cụ (ví dụ: `my_search`, `file_processor`) |
| `--lang` | Không | `python` (mặc định) hoặc `rust` |
| `--description` | Không | Mô tả ngắn về công cụ |
| `--output-dir` | Không | Thư mục đầu ra (mặc định: đường dẫn đầu tiên trong `UAGENT_EXTERNAL_TOOLS_DIRS`, hoặc thư mục hiện tại) |

### Ví dụ

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Những gì được tạo ra

**Python (`--lang python`)**:

- `<name>_tool.py` — Phần triển khai công cụ với `TOOL_SPEC` và `run_tool()`
- `<name>_tool.json` — Mẫu bản dịch i18n

Cả hai tệp đều sẵn sàng để sử dụng. Đặt chúng vào thư mục `UAGENT_EXTERNAL_TOOLS_DIRS` của bạn rồi khởi động lại tác nhân (hoặc chạy `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Thư mục dự án Cargo có `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Trình bao bọc Python để nạp tệp `.pyd` đã biên dịch

Sau khi tạo khung, hãy dựng và cài đặt:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Sau đó đặt `<name>_tool.py` và tệp `.pyd` đã dựng vào thư mục `UAGENT_EXTERNAL_TOOLS_DIRS` của bạn rồi khởi động lại tác nhân.

______________________________________________________________________

## 1. Cấu trúc cơ bản của công cụ

Một công cụ gồm các thành phần sau:

| Thành phần | Bắt buộc | Mô tả |
|---------|----------|-------------|
| `TOOL_SPEC` | Có | Từ điển xác định tên, mô tả và các tham số của công cụ |
| `run_tool(args)` | Có | Hàm được thực thi khi công cụ được gọi. `args` là một dict, giá trị trả về là một chuỗi. |
| i18n JSON | Nên có | Tệp JSON bản dịch (cùng tên cơ sở, `<name>_tool.json`) |

### Công cụ Python tối giản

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

## 2. Tạo công cụ Python

### Các bước

1. **Đặt biến môi trường `UAGENT_EXTERNAL_TOOLS_DIRS`** (nếu chưa đặt)

   Ví dụ:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Có thể phân tách nhiều thư mục bằng `:` (Linux/macOS) hoặc `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (số ít) cũng được hỗ trợ để tương thích ngược.

1. **Tạo tệp Python**

   Bạn có thể đặt tên tệp tùy ý, nhưng nên đặt theo dạng `<name>_tool.py` (ví dụ: `my_tool.py`).

1. **Triển khai các thành phần bắt buộc**

   - Từ điển `TOOL_SPEC`
   - Hàm `run_tool(args)`
   - Tùy chọn: tệp JSON i18n

1. **Khởi động lại tác nhân** (hoặc chạy công cụ `system_reload`)

### Mẫu đầy đủ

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

Xem [Phần 5](#5-quốc-tế-hóa-i18n) để biết chi tiết về i18n.

______________________________________________________________________

## 3. Tạo công cụ Rust + Python

Triển khai bằng Rust rất phù hợp với các tác vụ cần hiệu năng cao (xử lý dữ liệu nặng, mật mã, xử lý tệp, v.v.).
uag có thể nạp trực tiếp các tệp `.pyd` dựng sẵn, nên **người dùng cuối không cần `pip install`**.

### Cấu trúc công cụ

Một công cụ Rust gồm các tệp sau:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Khi phân phối, hãy đặt các tệp `_tool.py` + `_tool.json` + `.pyd` vào `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Các bước

#### Bước 1: Tạo dự án Rust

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

#### Bước 2: Triển khai bằng Rust (src/lib.rs)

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

**Điểm chính:**

- Công khai hàm bằng `#[pyfunction(name = "run_<name>")]`
- Kiểu trả về là `PyResult<String>`
- Tên hàm `#[pymodule]` phải khớp với tên crate (`my_rust_tools`)

#### Bước 3: Dựng

```bash
cd my_rust_tool
cargo build --release
```

Windows: đổi tên `target/release/my_rust_tools.dll` thành `my_rust_tools.pyd`
Linux: đổi tên `target/release/libmy_rust_tools.so` thành `my_rust_tools.so`
macOS: đổi tên `target/release/libmy_rust_tools.dylib` thành `my_rust_tools.so`

Hoặc dùng maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Bước 4: Tạo trình bao bọc Python

Tạo `my_rust_tool.py` trong thư mục `UAGENT_EXTERNAL_TOOLS_DIRS` của bạn:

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

**Thứ tự tìm kiếm của `load_rust_pyd()`:**

1. Tìm `<module_name>.pyd` (hoặc `.so`) trong cùng thư mục với tệp `.py` của trình bao bọc
1. Nếu không có, dùng mô-đun đã cài bằng pip

#### Bước 5: Phân phối

Chỉ cần 3 tệp này. Người dùng cuối **không** cần chạy `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Lưu ý

- **Chỉ khi dựng:** cần có bộ công cụ Rust và `maturin`
  ```bash
  pip install maturin
  ```
- Tên crate Rust (`[lib] name`, `Cargo.toml`) phải khớp với đối số đầu tiên của `load_rust_pyd()`
- Tên tệp của trình bao bọc và tên tệp `.pyd` không cần giống nhau, miễn là chúng nằm trong cùng thư mục

______________________________________________________________________

## 4. Tham chiếu TOOL_SPEC

### Cấu trúc cơ bản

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

### Thuộc tính

| Trường | Kiểu | Mô tả |
|-------|------|-------------|
| `type` | str | Luôn là `"function"` |
| `x_build` | str | `"rust"` khi triển khai bằng Rust (bỏ qua với Python) |
| `tool_level` | int | 0=bật, 1=có điều kiện (mặc định), -1=tắt |
| `x_parallel_safe` | bool | Các lệnh gọi độc lập có được chạy đồng thời hay không |
| `function.name` | str | **Bắt buộc**. Tên công cụ (chữ thường + chữ số + dấu gạch dưới) |
| `function.description` | str | **Bắt buộc**. Mô tả |
| `function.x_search_terms` | list[str] | Từ khóa tìm kiếm có hỗ trợ i18n (bọc bằng `_(...)`) |
| `function.x_search_terms_en` | list[str] | Từ khóa tìm kiếm tiếng Anh cố định |
| `function.parameters` | dict | Định nghĩa tham số (định dạng function calling của OpenAI) |

______________________________________________________________________

## 5. Quốc tế hóa (i18n)

### Cơ chế dịch

Gọi `make_tool_translator(__file__)` sẽ nạp bản dịch từ tệp `.json` có cùng tên cơ sở trong cùng thư mục.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Sử dụng khóa dịch

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Định dạng tệp JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON của công cụ chỉ lưu các bản dịch không phải tiếng Anh. Các giá trị `default=` trong Python là nguồn tiếng Anh chuẩn, còn `x_search_terms_en` lưu các từ khóa tìm kiếm tiếng Anh cố định. Xem các tệp JSON bản dịch hiện có để biết các mã ngôn ngữ được hỗ trợ.

______________________________________________________________________

## 6. Kiểm thử và gỡ lỗi

### Kiểm tra cú pháp

```bash
python -m py_compile my_tool.py
```

### Xác nhận công cụ đã được nạp

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Nhật ký lỗi

Lỗi khi nạp công cụ được in ra stderr. Nếu công cụ của bạn không được nạp, hãy kiểm tra nhật ký khởi động của uag.

______________________________________________________________________

## 7. Ví dụ tham khảo

### Ví dụ về công cụ Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Tính toán ngày tháng. Sao chép ra thư mục bên ngoài rồi tùy chỉnh.
- `calculator_tool.py` (`src/uagent/tools/`) — Máy tính.

### Ví dụ về công cụ Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Tạo UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Chuyển đổi sang slug

Sao chép các tệp `_tool.py` và `.pyd` vào `UAGENT_EXTERNAL_TOOLS_DIRS` để dùng chúng làm công cụ bên ngoài.

### Thiết lập thư mục công cụ bên ngoài

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Có thể phân tách nhiều thư mục bằng `:` (Linux/macOS) hoặc `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (số ít) cũng được hỗ trợ để tương thích ngược.
