# Руководство по созданию инструментов

В этом руководстве объясняется, как добавить собственные инструменты в uag, **не изменяя сам uag**.
Если вы хотите добавить инструмент непосредственно в дерево исходного кода uag, смотрите [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Содержание

0. [Быстрый старт: команда создания каркаса](#0-быстрый-старт-команда-создания-каркаса)
1. [Базовая структура инструмента](#1-базовая-структура-инструмента)
1. [Создание инструмента на Python](#2-создание-инструмента-на-python)
1. [Создание инструмента на Rust + Python](#3-создание-инструмента-на-rust--python)
1. [Справочник TOOL_SPEC](#4-справочник-tool_spec)
1. [Интернационализация (i18n)](#5-интернационализация-i18n)
1. [Тестирование и отладка](#6-тестирование-и-отладка)
1. [Справочные примеры](#7-справочные-примеры)

______________________________________________________________________

## 0. Быстрый старт: команда создания каркаса

Самый простой способ создать новый инструмент — использовать команду **`:tools create`** в командной строке CLI. Она автоматически создаёт базовые файлы.

### Использование

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Аргумент | Обязательно | Описание |
|----------|----------|-------------|
| `<name>` | Да | Имя инструмента (например, `my_search`, `file_processor`) |
| `--lang` | Нет | `python` (по умолчанию) или `rust` |
| `--description` | Нет | Краткое описание инструмента |
| `--output-dir` | Нет | Выходной каталог (по умолчанию: первый путь в `UAGENT_EXTERNAL_TOOLS_DIRS` или текущий каталог) |

### Примеры

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Что создаётся

**Python (`--lang python`)**:

- `<name>_tool.py` — Реализация инструмента с `TOOL_SPEC` и `run_tool()`
- `<name>_tool.json` — Шаблон переводов i18n

Оба файла готовы к использованию. Поместите их в каталог из `UAGENT_EXTERNAL_TOOLS_DIRS` и перезапустите агента (или выполните `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Каталог проекта Cargo, содержащий `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Обёртка Python, загружающая скомпилированный `.pyd`

После создания каркаса выполните сборку и установку:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Затем поместите `<name>_tool.py` и собранный `.pyd` в каталог из `UAGENT_EXTERNAL_TOOLS_DIRS` и перезапустите агента.

______________________________________________________________________

## 1. Базовая структура инструмента

Инструмент состоит из следующих элементов:

| Элемент | Обязательно | Описание |
|---------|----------|-------------|
| `TOOL_SPEC` | Да | Словарь, определяющий имя, описание и параметры инструмента |
| `run_tool(args)` | Да | Функция, выполняемая при вызове инструмента. `args` — это словарь, а возвращается строка. |
| i18n JSON | Рекомендуется | Файл JSON с переводами (то же базовое имя, `<name>_tool.json`) |

### Минимальный инструмент на Python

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

## 2. Создание инструмента на Python

### Шаги

1. **Задайте переменную окружения `UAGENT_EXTERNAL_TOOLS_DIRS`** (если она ещё не задана)

   Пример:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Несколько каталогов можно разделять символом `:` (Linux/macOS) или `;` (Windows). Для обратной совместимости также поддерживается `UAGENT_EXTERNAL_TOOLS_DIR` (в единственном числе).

1. **Создайте файл Python**

   Имя файла может быть любым, но рекомендуется формат `<name>_tool.py` (например, `my_tool.py`).

1. **Реализуйте обязательные элементы**

   - Словарь `TOOL_SPEC`
   - Функция `run_tool(args)`
   - При необходимости — файл JSON для i18n

1. **Перезапустите агента** (или запустите инструмент `system_reload`)

### Полный шаблон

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

Подробнее об i18n смотрите в [разделе 5](#5-интернационализация-i18n).

______________________________________________________________________

## 3. Создание инструмента на Rust + Python

Реализация на Rust идеально подходит для задач, где важна производительность (обработка больших объёмов данных, криптография, обработка файлов и т. д.).
uag может напрямую загружать заранее собранные файлы `.pyd`, поэтому **конечным пользователям не нужен `pip install`**.

### Структура инструмента

Инструмент на Rust состоит из следующих файлов:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Для распространения поместите файлы `_tool.py` + `_tool.json` + `.pyd` в каталог из `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Шаги

#### Шаг 1: Создайте проект Rust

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

#### Шаг 2: Реализация на Rust (src/lib.rs)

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

**Важно:**

- Открывайте функции с помощью `#[pyfunction(name = "run_<name>")]`
- Тип возвращаемого значения — `PyResult<String>`
- Имя функции `#[pymodule]` должно совпадать с именем крейта (`my_rust_tools`)

#### Шаг 3: Соберите

```bash
cd my_rust_tool
cargo build --release
```

Windows: переименуйте `target/release/my_rust_tools.dll` в `my_rust_tools.pyd`
Linux: переименуйте `target/release/libmy_rust_tools.so` в `my_rust_tools.so`
macOS: переименуйте `target/release/libmy_rust_tools.dylib` в `my_rust_tools.so`

Или с помощью maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Шаг 4: Создайте обёртку Python

Создайте `my_rust_tool.py` в каталоге из `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Порядок поиска `load_rust_pyd()`:**

1. Ищет `<module_name>.pyd` (или `.so`) в том же каталоге, что и файл `.py` обёртки
1. Иначе использует модуль, установленный через pip

#### Шаг 5: Распространение

Нужны только эти 3 файла. Конечным пользователям **не** нужен `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Примечания

- **Только при сборке:** требуются инструментарий Rust и `maturin`
  ```bash
  pip install maturin
  ```
- Имя крейта Rust (`[lib] name`, `Cargo.toml`) должно совпадать с первым аргументом `load_rust_pyd()`
- Имена обёртки и файла `.pyd` могут различаться, если оба файла находятся в одном каталоге

______________________________________________________________________

## 4. Справочник TOOL_SPEC

### Базовая структура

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

### Свойства

| Поле | Тип | Описание |
|-------|------|-------------|
| `type` | str | Всегда `"function"` |
| `x_build` | str | `"rust"` для реализации на Rust (для Python не указывается) |
| `tool_level` | int | 0=включён, 1=по условию (по умолчанию), -1=отключён |
| `x_parallel_safe` | bool | Можно ли выполнять независимые вызовы одновременно |
| `function.name` | str | **Обязательно**. Имя инструмента (строчные буквы + цифры + подчёркивание) |
| `function.description` | str | **Обязательно**. Описание |
| `function.x_search_terms` | list[str] | Ключевые слова поиска с поддержкой i18n (оберните в `_(...)`) |
| `function.x_search_terms_en` | list[str] | Фиксированные английские ключевые слова поиска |
| `function.parameters` | dict | Определение параметров (формат function calling от OpenAI) |

______________________________________________________________________

## 5. Интернационализация (i18n)

### Механизм перевода

Вызов `make_tool_translator(__file__)` загружает переводы из файла `.json` с тем же базовым именем в том же каталоге.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Использование ключей перевода

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Формат файла JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON инструмента содержит только переводы на языки, отличные от английского. Значения `default=` в Python являются основным английским источником, а `x_search_terms_en` содержит фиксированные английские ключевые слова поиска. Поддерживаемые коды языков смотрите в существующих файлах JSON с переводами.

______________________________________________________________________

## 6. Тестирование и отладка

### Проверка синтаксиса

```bash
python -m py_compile my_tool.py
```

### Проверка загрузки инструмента

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Журналы ошибок

Ошибки при загрузке инструментов выводятся в stderr. Если ваш инструмент не загружается, проверьте журналы запуска uag.

______________________________________________________________________

## 7. Справочные примеры

### Примеры инструментов на Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Вычисление дат. Скопируйте во внешний каталог и настройте.
- `calculator_tool.py` (`src/uagent/tools/`) — Калькулятор.

### Примеры инструментов на Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Генерация UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Преобразование в slug

Скопируйте файлы `_tool.py` и `.pyd` в каталог из `UAGENT_EXTERNAL_TOOLS_DIRS`, чтобы использовать их как внешние инструменты.

### Настройка каталогов внешних инструментов

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Несколько каталогов можно разделять символом `:` (Linux/macOS) или `;` (Windows). Для обратной совместимости также поддерживается `UAGENT_EXTERNAL_TOOLS_DIR` (в единственном числе).
