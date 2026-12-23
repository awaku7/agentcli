# Посібник зі створення інструментів

У цьому посібнику пояснено, як додати власні інструменти до uag, **не змінюючи сам uag**.
Якщо ви хочете додати інструмент безпосередньо до дерева вихідного коду uag, дивіться [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Зміст

0. [Швидкий старт: команда створення каркаса](#0-швидкий-старт-команда-створення-каркаса)
1. [Базова структура інструмента](#1-базова-структура-інструмента)
1. [Створення інструмента на Python](#2-створення-інструмента-на-python)
1. [Створення інструмента на Rust + Python](#3-створення-інструмента-на-rust--python)
1. [Довідник TOOL_SPEC](#4-довідник-tool_spec)
1. [Інтернаціоналізація (i18n)](#5-інтернаціоналізація-i18n)
1. [Тестування та налагодження](#6-тестування-та-налагодження)
1. [Довідкові приклади](#7-довідкові-приклади)

______________________________________________________________________

## 0. Швидкий старт: команда створення каркаса

Найпростіший спосіб створити новий інструмент — скористатися командою **`:tools create`** у командному рядку CLI. Вона автоматично створює базові файли.

### Використання

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Аргумент | Обов'язково | Опис |
|----------|----------|-------------|
| `<name>` | Так | Назва інструмента (наприклад, `my_search`, `file_processor`) |
| `--lang` | Ні | `python` (за замовчуванням) або `rust` |
| `--description` | Ні | Короткий опис інструмента |
| `--output-dir` | Ні | Вихідний каталог (за замовчуванням: перший шлях у `UAGENT_EXTERNAL_TOOLS_DIRS` або поточний каталог) |

### Приклади

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Що створюється

**Python (`--lang python`)**:

- `<name>_tool.py` — Реалізація інструмента з `TOOL_SPEC` і `run_tool()`
- `<name>_tool.json` — Шаблон перекладів i18n

Обидва файли готові до використання. Помістіть їх у каталог із `UAGENT_EXTERNAL_TOOLS_DIRS` і перезапустіть агента (або виконайте `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Каталог проєкту Cargo, що містить `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Обгортка Python, яка завантажує скомпільований `.pyd`

Після створення каркаса виконайте збирання та встановлення:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Потім помістіть `<name>_tool.py` і зібраний `.pyd` у каталог із `UAGENT_EXTERNAL_TOOLS_DIRS` та перезапустіть агента.

______________________________________________________________________

## 1. Базова структура інструмента

Інструмент складається з таких елементів:

| Елемент | Обов'язково | Опис |
|---------|----------|-------------|
| `TOOL_SPEC` | Так | Словник, що визначає назву, опис і параметри інструмента |
| `run_tool(args)` | Так | Функція, яка виконується під час виклику інструмента. `args` — це словник, а повертається рядок. |
| i18n JSON | Рекомендовано | Файл JSON із перекладами (та сама базова назва, `<name>_tool.json`) |

### Мінімальний інструмент на Python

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

## 2. Створення інструмента на Python

### Кроки

1. **Задайте змінну середовища `UAGENT_EXTERNAL_TOOLS_DIRS`** (якщо її ще не задано)

   Приклад:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Кілька каталогів можна розділяти символом `:` (Linux/macOS) або `;` (Windows). Для зворотної сумісності також підтримується `UAGENT_EXTERNAL_TOOLS_DIR` (в однині).

1. **Створіть файл Python**

   Назва файлу довільна, але рекомендовано формат `<name>_tool.py` (наприклад, `my_tool.py`).

1. **Реалізуйте обов'язкові елементи**

   - Словник `TOOL_SPEC`
   - Функція `run_tool(args)`
   - За бажанням — файл JSON для i18n

1. **Перезапустіть агента** (або запустіть інструмент `system_reload`)

### Повний шаблон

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

Докладніше про i18n дивіться в [розділі 5](#5-інтернаціоналізація-i18n).

______________________________________________________________________

## 3. Створення інструмента на Rust + Python

Реалізація на Rust ідеально підходить для завдань, де важлива продуктивність (обробка великих обсягів даних, криптографія, обробка файлів тощо).
uag може безпосередньо завантажувати заздалегідь зібрані файли `.pyd`, тому **кінцевим користувачам не потрібен `pip install`**.

### Структура інструмента

Інструмент на Rust складається з таких файлів:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Для розповсюдження помістіть файли `_tool.py` + `_tool.json` + `.pyd` у каталог із `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Кроки

#### Крок 1: Створіть проєкт Rust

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

#### Крок 2: Реалізація на Rust (src/lib.rs)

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

**Важливо:**

- Відкривайте функції за допомогою `#[pyfunction(name = "run_<name>")]`
- Тип значення, що повертається, — `PyResult<String>`
- Назва функції `#[pymodule]` має збігатися з назвою крейта (`my_rust_tools`)

#### Крок 3: Зберіть

```bash
cd my_rust_tool
cargo build --release
```

Windows: перейменуйте `target/release/my_rust_tools.dll` на `my_rust_tools.pyd`
Linux: перейменуйте `target/release/libmy_rust_tools.so` на `my_rust_tools.so`
macOS: перейменуйте `target/release/libmy_rust_tools.dylib` на `my_rust_tools.so`

Або за допомогою maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Крок 4: Створіть обгортку Python

Створіть `my_rust_tool.py` у каталозі з `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Порядок пошуку `load_rust_pyd()`:**

1. Шукає `<module_name>.pyd` (або `.so`) у тому самому каталозі, що й файл `.py` обгортки
1. Інакше використовує модуль, установлений через pip

#### Крок 5: Розповсюдження

Потрібні лише ці 3 файли. Кінцевим користувачам **не** потрібен `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Примітки

- **Лише під час збирання:** потрібні інструментарій Rust і `maturin`
  ```bash
  pip install maturin
  ```
- Назва крейта Rust (`[lib] name`, `Cargo.toml`) має збігатися з першим аргументом `load_rust_pyd()`
- Назви обгортки та файлу `.pyd` можуть відрізнятися, якщо обидва файли розташовані в одному каталозі

______________________________________________________________________

## 4. Довідник TOOL_SPEC

### Базова структура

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

### Властивості

| Поле | Тип | Опис |
|-------|------|-------------|
| `type` | str | Завжди `"function"` |
| `x_build` | str | `"rust"` для реалізації на Rust (для Python не вказується) |
| `tool_level` | int | 0=увімкнено, 1=за умовою (за замовчуванням), -1=вимкнено |
| `x_parallel_safe` | bool | Чи можна виконувати незалежні виклики одночасно |
| `function.name` | str | **Обов'язково**. Назва інструмента (малі літери + цифри + підкреслення) |
| `function.description` | str | **Обов'язково**. Опис |
| `function.x_search_terms` | list[str] | Ключові слова пошуку з підтримкою i18n (огорніть у `_(...)`) |
| `function.x_search_terms_en` | list[str] | Фіксовані англійські ключові слова пошуку |
| `function.parameters` | dict | Визначення параметрів (формат function calling від OpenAI) |

______________________________________________________________________

## 5. Інтернаціоналізація (i18n)

### Механізм перекладу

Виклик `make_tool_translator(__file__)` завантажує переклади з файлу `.json` з такою самою базовою назвою в тому самому каталозі.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Використання ключів перекладу

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Формат файлу JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON інструмента містить лише переклади іншими мовами, крім англійської. Значення `default=` у Python є основним англійським джерелом, а `x_search_terms_en` містить фіксовані англійські ключові слова пошуку. Підтримувані коди мов дивіться в наявних файлах JSON із перекладами.

______________________________________________________________________

## 6. Тестування та налагодження

### Перевірка синтаксису

```bash
python -m py_compile my_tool.py
```

### Перевірка завантаження інструмента

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Журнали помилок

Помилки під час завантаження інструментів виводяться в stderr. Якщо ваш інструмент не завантажується, перевірте журнали запуску uag.

______________________________________________________________________

## 7. Довідкові приклади

### Приклади інструментів на Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Обчислення дат. Скопіюйте в зовнішній каталог і налаштуйте.
- `calculator_tool.py` (`src/uagent/tools/`) — Калькулятор.

### Приклади інструментів на Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Генерація UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Перетворення на slug

Скопіюйте файли `_tool.py` і `.pyd` у каталог із `UAGENT_EXTERNAL_TOOLS_DIRS`, щоб використовувати їх як зовнішні інструменти.

### Налаштування каталогів зовнішніх інструментів

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Кілька каталогів можна розділяти символом `:` (Linux/macOS) або `;` (Windows). Для зворотної сумісності також підтримується `UAGENT_EXTERNAL_TOOLS_DIR` (в однині).
