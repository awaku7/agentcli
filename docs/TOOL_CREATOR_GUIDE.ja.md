# ツール作成ガイド

このガイドでは、**uag本体を変更せずに**、自作のツールをuagに追加する方法を説明します。
uagのソースツリーに直接ツールを追加する場合は、[DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md)を参照してください。

______________________________________________________________________

## 目次

0. [クイックスタート：ひな形の作成コマンド](#0-クイックスタートひな形の作成コマンド)
1. [ツールの基本構造](#1-ツールの基本構造)
1. [Pythonツールの作成](#2-pythonツールの作成)
1. [Rust + Pythonツールの作成](#3-rust--pythonツールの作成)
1. [TOOL_SPECリファレンス](#4-tool_specリファレンス)
1. [国際化 (i18n)](#5-国際化-i18n)
1. [テストとデバッグ](#6-テストとデバッグ)
1. [参考例](#7-参考例)

______________________________________________________________________

## 0. クイックスタート：ひな形の作成コマンド

新しいツールを作る一番簡単な方法は、CLIのプロンプトで **`:tools create`** コマンドを使うことです。必要なファイルのひな形が自動で作られます。

### 使い方

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| 引数 | 必須 | 説明 |
|----------|----------|-------------|
| `<name>` | はい | ツール名（例：`my_search`, `file_processor`） |
| `--lang` | いいえ | `python`（既定）または`rust` |
| `--description` | いいえ | ツールの短い説明 |
| `--output-dir` | いいえ | 出力先のディレクトリ（既定：`UAGENT_EXTERNAL_TOOLS_DIRS`の最初のパス。未設定ならカレントディレクトリ） |

### 例

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### 作られるファイル

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC`と`run_tool()`を含むツールの実装
- `<name>_tool.json` — i18n翻訳のひな形

どちらのファイルも、そのまま使えます。`UAGENT_EXTERNAL_TOOLS_DIRS`に設定したディレクトリに置き、エージェントを再起動してください（または`system_reload`を実行してください）。

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs`を含むCargoプロジェクトのディレクトリ
- `<name>_tool.py` — コンパイル済みの`.pyd`を読み込むPythonラッパー

ひな形ができたら、ビルドしてインストールします。

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

続いて、`<name>_tool.py`とビルドした`.pyd`を`UAGENT_EXTERNAL_TOOLS_DIRS`に設定したディレクトリに置き、エージェントを再起動します。

______________________________________________________________________

## 1. ツールの基本構造

ツールは次の要素で構成されます。

| 要素 | 必須 | 説明 |
|---------|----------|-------------|
| `TOOL_SPEC` | はい | ツールの名前、説明、パラメーターを定義する辞書 |
| `run_tool(args)` | はい | ツールが呼び出されたときに実行される関数。`args`は辞書で、戻り値は文字列です。 |
| i18n JSON | 推奨 | 翻訳用のJSONファイル（ベース名は同じ。`<name>_tool.json`） |

### 最小のPythonツール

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

## 2. Pythonツールの作成

### 手順

1. **環境変数`UAGENT_EXTERNAL_TOOLS_DIRS`を設定する** （未設定の場合）

   例：

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   複数のディレクトリは、`:`（Linux/macOS）または`;`（Windows）で区切ります。後方互換のため、単数形の`UAGENT_EXTERNAL_TOOLS_DIR`も使えます。

1. **Pythonファイルを作成する**

   ファイル名は自由ですが、`<name>_tool.py`という形式を推奨します（例：`my_tool.py`）。

1. **必要な要素を実装する**

   - `TOOL_SPEC`辞書
   - `run_tool(args)`関数
   - 必要に応じて、i18n用のJSONファイル

1. **エージェントを再起動する** （または`system_reload`ツールを実行する）

### 完全なテンプレート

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

i18nの詳細は[セクション5](#5-国際化-i18n)を参照してください。

______________________________________________________________________

## 3. Rust + Pythonツールの作成

Rustでの実装は、性能が重要な処理（大量データの処理、暗号処理、ファイル処理など）に向いています。
uagはビルド済みの`.pyd`ファイルを直接読み込めるので、**利用者側で`pip install`を実行する必要はありません**。

### ツールの構成

Rustツールは次のファイルで構成されます。

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

配布するときは、`_tool.py` + `_tool.json` + `.pyd`の各ファイルを`UAGENT_EXTERNAL_TOOLS_DIRS`に設定したディレクトリに置きます。

### 手順

#### 手順1: Rustプロジェクトを作成する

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

#### 手順2: Rustでの実装 (src/lib.rs)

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

**ポイント：**

- `#[pyfunction(name = "run_<name>")]`で関数を公開します
- 戻り値の型は`PyResult<String>`です
- `#[pymodule]`関数の名前は、クレート名（`my_rust_tools`）と一致させます

#### 手順3: ビルドする

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll`の名前を`my_rust_tools.pyd`に変更します
Linux: `target/release/libmy_rust_tools.so`の名前を`my_rust_tools.so`に変更します
macOS: `target/release/libmy_rust_tools.dylib`の名前を`my_rust_tools.so`に変更します

maturinを使う場合：

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### 手順4: Pythonラッパーを作成する

`UAGENT_EXTERNAL_TOOLS_DIRS`に設定したディレクトリに`my_rust_tool.py`を作成します。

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

**`load_rust_pyd()`が探す順序：**

1. ラッパーの`.py`と同じディレクトリにある`<module_name>.pyd`（または`.so`）を探します
1. 見つからなければ、pipでインストールされたモジュールを使います

#### 手順5: 配布

必要なのは次の3ファイルだけです。利用者側で`pip install`を実行する必要は**ありません**。

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### 注意事項

- **ビルド時のみ：** Rustのツールチェーンと`maturin`が必要です
  ```bash
  pip install maturin
  ```
- Rustのクレート名（`[lib] name`, `Cargo.toml`）は、`load_rust_pyd()`の最初の引数と一致させる必要があります
- ラッパーと`.pyd`は、同じディレクトリにあれば、ファイル名がそろっていなくてもかまいません

______________________________________________________________________

## 4. TOOL_SPECリファレンス

### 基本構造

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

### プロパティ

| フィールド | 型 | 説明 |
|-------|------|-------------|
| `type` | str | 常に`"function"` |
| `x_build` | str | Rustで実装した場合は`"rust"`（Pythonでは省略） |
| `tool_level` | int | 0=有効、1=条件付き（既定）、-1=無効 |
| `x_parallel_safe` | bool | 互いに独立した呼び出しを並行して実行してよいか |
| `function.name` | str | **必須**. ツール名（小文字、数字、アンダースコア） |
| `function.description` | str | **必須**. 説明 |
| `function.x_search_terms` | list[str] | i18nに対応した検索キーワード（`_(...)`で囲む） |
| `function.x_search_terms_en` | list[str] | 英語の固定検索キーワード |
| `function.parameters` | dict | パラメーターの定義（OpenAIのfunction calling形式） |

______________________________________________________________________

## 5. 国際化 (i18n)

### 翻訳の仕組み

`make_tool_translator(__file__)`を呼び出すと、同じディレクトリにある同じベース名の`.json`ファイルから翻訳が読み込まれます。

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### 翻訳キーの使い方

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSONファイルの形式

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

ツールのJSONには、英語以外の翻訳だけを保存します。英語の正本はPython側の`default=`の値で、`x_search_terms_en`には英語の固定検索キーワードを保存します。対応している言語コードは、既存の翻訳JSONファイルを参照してください。

______________________________________________________________________

## 6. テストとデバッグ

### 構文チェック

```bash
python -m py_compile my_tool.py
```

### ツールの読み込みを確認する

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### エラーログ

ツールの読み込み中に起きたエラーは、標準エラー出力（stderr）に表示されます。ツールが読み込まれない場合は、uagの起動ログを確認してください。

______________________________________________________________________

## 7. 参考例

### Pythonツールの例

- `date_calc_tool.py` (`src/uagent/tools/`) — 日付の計算。外部のディレクトリにコピーして、自由に変更できます。
- `calculator_tool.py` (`src/uagent/tools/`) — 電卓。

### Rustツールの例

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUIDの生成
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — スラッグへの変換

`_tool.py`ファイルと`.pyd`ファイルを`UAGENT_EXTERNAL_TOOLS_DIRS`に設定したディレクトリにコピーすると、外部ツールとして使えます。

### 外部ツール用ディレクトリの設定

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

複数のディレクトリは、`:`（Linux/macOS）または`;`（Windows）で区切ります。後方互換のため、単数形の`UAGENT_EXTERNAL_TOOLS_DIR`も使えます。
