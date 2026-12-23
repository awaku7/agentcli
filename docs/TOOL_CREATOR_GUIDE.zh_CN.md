# 工具创建指南

本指南介绍如何**在不修改 uag 本身的情况下**向 uag 添加您自己的工具。
如果要直接在 uag 源代码树中添加工具，请参阅 [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md)。

______________________________________________________________________

## 目录

0. [快速入门：脚手架命令](#0-快速入门脚手架命令)
1. [工具的基本结构](#1-工具的基本结构)
1. [创建 Python 工具](#2-创建-python-工具)
1. [创建 Rust + Python 工具](#3-创建-rust--python-工具)
1. [TOOL_SPEC 参考](#4-tool_spec-参考)
1. [国际化 (i18n)](#5-国际化-i18n)
1. [测试与调试](#6-测试与调试)
1. [参考示例](#7-参考示例)

______________________________________________________________________

## 0. 快速入门：脚手架命令

创建新工具最简单的方法是在 CLI 提示符下使用 **`:tools create`** 命令。它会自动生成基础文件。

### 用法

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| 参数 | 必需 | 说明 |
|----------|----------|-------------|
| `<name>` | 是 | 工具名称（例如 `my_search`, `file_processor`） |
| `--lang` | 否 | `python`（默认）或 `rust` |
| `--description` | 否 | 工具的简短说明 |
| `--output-dir` | 否 | 输出目录（默认：`UAGENT_EXTERNAL_TOOLS_DIRS` 中的第一个路径，或当前目录） |

### 示例

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### 生成的内容

**Python (`--lang python`)**:

- `<name>_tool.py` — 包含 `TOOL_SPEC` 和 `run_tool()` 的工具实现
- `<name>_tool.json` — i18n 翻译模板

两个文件都可以直接使用。将它们放入 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目录，然后重启代理（或运行 `system_reload`）。

**Rust (`--lang rust`)**:

- `<name>/` — 包含 `Cargo.toml`, `pyproject.toml`, `src/lib.rs` 的 Cargo 项目目录
- `<name>_tool.py` — 加载已编译 `.pyd` 的 Python 包装器

生成脚手架后，进行构建和安装：

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

然后将 `<name>_tool.py` 和构建好的 `.pyd` 放入 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目录，并重启代理。

______________________________________________________________________

## 1. 工具的基本结构

工具由以下元素组成：

| 元素 | 必需 | 说明 |
|---------|----------|-------------|
| `TOOL_SPEC` | 是 | 定义工具名称、说明和参数的字典 |
| `run_tool(args)` | 是 | 调用工具时执行的函数。`args` 是字典，返回值是字符串。 |
| i18n JSON | 推荐 | 翻译 JSON 文件（基本名称相同，`<name>_tool.json`） |

### 最小的 Python 工具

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

## 2. 创建 Python 工具

### 步骤

1. **设置环境变量 `UAGENT_EXTERNAL_TOOLS_DIRS`** （如果尚未设置）

   示例：

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   多个目录可以用 `:`（Linux/macOS）或 `;`（Windows）分隔。为了向后兼容，也支持 `UAGENT_EXTERNAL_TOOLS_DIR`（单数形式）。

1. **创建 Python 文件**

   文件名可以自由选择，但建议采用 `<name>_tool.py` 的命名方式（例如 `my_tool.py`）。

1. **实现必需的元素**

   - `TOOL_SPEC` 字典
   - `run_tool(args)` 函数
   - 可选：i18n JSON 文件

1. **重启代理** （或运行 `system_reload` 工具）

### 完整模板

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

有关 i18n 的详细信息，请参阅[第 5 节](#5-国际化-i18n)。

______________________________________________________________________

## 3. 创建 Rust + Python 工具

Rust 实现非常适合对性能要求高的任务（大量数据处理、加密、文件处理等）。
uag 可以直接加载预先构建的 `.pyd` 文件，因此**最终用户无需运行 `pip install`**。

### 工具结构

Rust 工具由以下文件组成：

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

分发时，请将 `_tool.py` + `_tool.json` + `.pyd` 文件放入 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目录。

### 步骤

#### 步骤 1: 创建 Rust 项目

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

#### 步骤 2: Rust 实现 (src/lib.rs)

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

**要点：**

- 使用 `#[pyfunction(name = "run_<name>")]` 公开函数
- 返回类型为 `PyResult<String>`
- `#[pymodule]` 函数的名称必须与 crate 名称（`my_rust_tools`）一致

#### 步骤 3: 构建

```bash
cd my_rust_tool
cargo build --release
```

Windows: 将 `target/release/my_rust_tools.dll` 重命名为 `my_rust_tools.pyd`
Linux: 将 `target/release/libmy_rust_tools.so` 重命名为 `my_rust_tools.so`
macOS: 将 `target/release/libmy_rust_tools.dylib` 重命名为 `my_rust_tools.so`

或使用 maturin：

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### 步骤 4: 创建 Python 包装器

在 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目录中创建 `my_rust_tool.py`：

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

**`load_rust_pyd()` 的查找顺序：**

1. 在包装器 `.py` 所在的目录中查找 `<module_name>.pyd`（或 `.so`）
1. 如果找不到，则使用通过 pip 安装的模块

#### 步骤 5: 分发

只需要以下 3 个文件。最终用户**无需**运行任何 `pip install`。

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### 注意事项

- **仅构建时：** 需要 Rust 工具链和 `maturin`
  ```bash
  pip install maturin
  ```
- Rust crate 名称（`[lib] name`, `Cargo.toml`）必须与 `load_rust_pyd()` 的第一个参数一致
- 只要包装器和 `.pyd` 文件位于同一目录，两者的文件名就可以不同

______________________________________________________________________

## 4. TOOL_SPEC 参考

### 基本结构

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

### 属性

| 字段 | 类型 | 说明 |
|-------|------|-------------|
| `type` | str | 始终为 `"function"` |
| `x_build` | str | Rust 实现时为 `"rust"`（Python 则省略） |
| `tool_level` | int | 0=启用，1=有条件启用（默认），-1=禁用 |
| `x_parallel_safe` | bool | 相互独立的调用是否可以并发运行 |
| `function.name` | str | **必需**. 工具名称（小写字母 + 数字 + 下划线） |
| `function.description` | str | **必需**. 说明 |
| `function.x_search_terms` | list[str] | 支持 i18n 的搜索关键词（用 `_(...)` 包裹） |
| `function.x_search_terms_en` | list[str] | 固定的英文搜索关键词 |
| `function.parameters` | dict | 参数定义（OpenAI function calling 格式） |

______________________________________________________________________

## 5. 国际化 (i18n)

### 翻译机制

调用 `make_tool_translator(__file__)` 会从同一目录中基本名称相同的 `.json` 文件加载翻译。

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### 使用翻译键

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON 文件格式

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

工具 JSON 仅存储非英语翻译。Python 中的 `default=` 值是英文的权威来源，`x_search_terms_en` 则存储固定的英文搜索关键词。有关支持的语言代码，请参阅现有的翻译 JSON 文件。

______________________________________________________________________

## 6. 测试与调试

### 语法检查

```bash
python -m py_compile my_tool.py
```

### 确认工具已加载

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### 错误日志

加载工具时发生的错误会输出到 stderr。如果您的工具未被加载，请查看 uag 的启动日志。

______________________________________________________________________

## 7. 参考示例

### Python 工具示例

- `date_calc_tool.py` (`src/uagent/tools/`) — 日期计算。可复制到外部目录并自行修改。
- `calculator_tool.py` (`src/uagent/tools/`) — 计算器。

### Rust 工具示例

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — 生成 UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — 转换为 slug

将 `_tool.py` 和 `.pyd` 文件复制到 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目录，即可将它们用作外部工具。

### 设置外部工具目录

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

多个目录可以用 `:`（Linux/macOS）或 `;`（Windows）分隔。为了向后兼容，也支持 `UAGENT_EXTERNAL_TOOLS_DIR`（单数形式）。
