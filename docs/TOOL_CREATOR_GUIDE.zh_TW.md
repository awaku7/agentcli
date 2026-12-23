# 工具建立指南

本指南說明如何**在不修改 uag 本身的情況下**，將您自己的工具加入 uag。
如果要直接在 uag 原始碼樹中加入工具，請參閱 [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md)。

______________________________________________________________________

## 目錄

0. [快速入門：鷹架指令](#0-快速入門鷹架指令)
1. [工具的基本結構](#1-工具的基本結構)
1. [建立 Python 工具](#2-建立-python-工具)
1. [建立 Rust + Python 工具](#3-建立-rust--python-工具)
1. [TOOL_SPEC 參考](#4-tool_spec-參考)
1. [國際化 (i18n)](#5-國際化-i18n)
1. [測試與除錯](#6-測試與除錯)
1. [參考範例](#7-參考範例)

______________________________________________________________________

## 0. 快速入門：鷹架指令

建立新工具最簡單的方式，是在 CLI 提示字元下使用 **`:tools create`** 指令。它會自動產生基礎檔案。

### 用法

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| 引數 | 必要 | 說明 |
|----------|----------|-------------|
| `<name>` | 是 | 工具名稱（例如 `my_search`, `file_processor`） |
| `--lang` | 否 | `python`（預設）或 `rust` |
| `--description` | 否 | 工具的簡短說明 |
| `--output-dir` | 否 | 輸出目錄（預設：`UAGENT_EXTERNAL_TOOLS_DIRS` 中的第一個路徑，或目前的目錄） |

### 範例

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### 產生的內容

**Python (`--lang python`)**:

- `<name>_tool.py` — 包含 `TOOL_SPEC` 和 `run_tool()` 的工具實作
- `<name>_tool.json` — i18n 翻譯範本

這兩個檔案都可以直接使用。請將它們放入 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目錄，然後重新啟動代理程式（或執行 `system_reload`）。

**Rust (`--lang rust`)**:

- `<name>/` — 包含 `Cargo.toml`, `pyproject.toml`, `src/lib.rs` 的 Cargo 專案目錄
- `<name>_tool.py` — 載入已編譯 `.pyd` 的 Python 包裝程式

產生鷹架後，進行建置與安裝：

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

接著將 `<name>_tool.py` 和建置好的 `.pyd` 放入 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目錄，並重新啟動代理程式。

______________________________________________________________________

## 1. 工具的基本結構

工具由下列元素組成：

| 元素 | 必要 | 說明 |
|---------|----------|-------------|
| `TOOL_SPEC` | 是 | 定義工具名稱、說明和參數的字典 |
| `run_tool(args)` | 是 | 呼叫工具時執行的函式。`args` 是字典，回傳值是字串。 |
| i18n JSON | 建議 | 翻譯 JSON 檔案（主檔名相同，`<name>_tool.json`） |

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

## 2. 建立 Python 工具

### 步驟

1. **設定環境變數 `UAGENT_EXTERNAL_TOOLS_DIRS`** （如果尚未設定）

   範例：

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   多個目錄可以用 `:`（Linux/macOS）或 `;`（Windows）分隔。為了向下相容，也支援 `UAGENT_EXTERNAL_TOOLS_DIR`（單數形式）。

1. **建立 Python 檔案**

   檔名可以自由選擇，但建議採用 `<name>_tool.py` 的命名方式（例如 `my_tool.py`）。

1. **實作必要的元素**

   - `TOOL_SPEC` 字典
   - `run_tool(args)` 函式
   - 選用：i18n JSON 檔案

1. **重新啟動代理程式** （或執行 `system_reload` 工具）

### 完整範本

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

i18n 的詳細資訊請參閱[第 5 節](#5-國際化-i18n)。

______________________________________________________________________

## 3. 建立 Rust + Python 工具

Rust 實作非常適合講求效能的工作（大量資料處理、加密、檔案處理等）。
uag 可以直接載入預先建置的 `.pyd` 檔案，因此**終端使用者不需要執行 `pip install`**。

### 工具結構

Rust 工具由下列檔案組成：

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

散布時，請將 `_tool.py` + `_tool.json` + `.pyd` 檔案放入 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目錄。

### 步驟

#### 步驟 1: 建立 Rust 專案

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

#### 步驟 2: Rust 實作 (src/lib.rs)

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

**重點：**

- 使用 `#[pyfunction(name = "run_<name>")]` 公開函式
- 回傳型別為 `PyResult<String>`
- `#[pymodule]` 函式的名稱必須與 crate 名稱（`my_rust_tools`）一致

#### 步驟 3: 建置

```bash
cd my_rust_tool
cargo build --release
```

Windows: 將 `target/release/my_rust_tools.dll` 重新命名為 `my_rust_tools.pyd`
Linux: 將 `target/release/libmy_rust_tools.so` 重新命名為 `my_rust_tools.so`
macOS: 將 `target/release/libmy_rust_tools.dylib` 重新命名為 `my_rust_tools.so`

或使用 maturin：

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### 步驟 4: 建立 Python 包裝程式

在 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目錄中建立 `my_rust_tool.py`：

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

**`load_rust_pyd()` 的搜尋順序：**

1. 在包裝程式 `.py` 所在的目錄中尋找 `<module_name>.pyd`（或 `.so`）
1. 如果找不到，則使用透過 pip 安裝的模組

#### 步驟 5: 散布

只需要以下 3 個檔案。終端使用者**不需要**執行任何 `pip install`。

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### 注意事項

- **僅建置時：** 需要 Rust 工具鏈和 `maturin`
  ```bash
  pip install maturin
  ```
- Rust crate 名稱（`[lib] name`, `Cargo.toml`）必須與 `load_rust_pyd()` 的第一個引數一致
- 只要包裝程式和 `.pyd` 檔案位於同一個目錄，兩者的檔名就可以不同

______________________________________________________________________

## 4. TOOL_SPEC 參考

### 基本結構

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

### 屬性

| 欄位 | 型別 | 說明 |
|-------|------|-------------|
| `type` | str | 一律為 `"function"` |
| `x_build` | str | Rust 實作時為 `"rust"`（Python 則省略） |
| `tool_level` | int | 0=啟用，1=有條件啟用（預設），-1=停用 |
| `x_parallel_safe` | bool | 彼此獨立的呼叫是否可以同時執行 |
| `function.name` | str | **必要**. 工具名稱（小寫字母 + 數字 + 底線） |
| `function.description` | str | **必要**. 說明 |
| `function.x_search_terms` | list[str] | 支援 i18n 的搜尋關鍵字（以 `_(...)` 包覆） |
| `function.x_search_terms_en` | list[str] | 固定的英文搜尋關鍵字 |
| `function.parameters` | dict | 參數定義（OpenAI function calling 格式） |

______________________________________________________________________

## 5. 國際化 (i18n)

### 翻譯機制

呼叫 `make_tool_translator(__file__)` 會從同一個目錄中主檔名相同的 `.json` 檔案載入翻譯。

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### 使用翻譯鍵

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON 檔案格式

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

工具 JSON 只儲存英文以外的翻譯。Python 中的 `default=` 值是英文的正式來源，`x_search_terms_en` 則儲存固定的英文搜尋關鍵字。支援的語言代碼請參閱現有的翻譯 JSON 檔案。

______________________________________________________________________

## 6. 測試與除錯

### 語法檢查

```bash
python -m py_compile my_tool.py
```

### 確認工具已載入

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### 錯誤記錄

載入工具時發生的錯誤會輸出到 stderr。如果您的工具沒有載入，請查看 uag 的啟動記錄。

______________________________________________________________________

## 7. 參考範例

### Python 工具範例

- `date_calc_tool.py` (`src/uagent/tools/`) — 日期計算。可複製到外部目錄並自行修改。
- `calculator_tool.py` (`src/uagent/tools/`) — 計算機。

### Rust 工具範例

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — 產生 UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — 轉換為 slug

將 `_tool.py` 和 `.pyd` 檔案複製到 `UAGENT_EXTERNAL_TOOLS_DIRS` 指定的目錄，即可將它們當作外部工具使用。

### 設定外部工具目錄

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

多個目錄可以用 `:`（Linux/macOS）或 `;`（Windows）分隔。為了向下相容，也支援 `UAGENT_EXTERNAL_TOOLS_DIR`（單數形式）。
