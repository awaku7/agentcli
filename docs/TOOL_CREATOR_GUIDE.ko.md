# 도구 제작 가이드

이 가이드는 **uag 자체를 수정하지 않고** 직접 만든 도구를 uag에 추가하는 방법을 설명합니다.
uag 소스 트리에 도구를 직접 추가하려면 [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md)를 참고하세요.

______________________________________________________________________

## 목차

0. [빠른 시작: 스캐폴드 명령](#0-빠른-시작-스캐폴드-명령)
1. [도구의 기본 구조](#1-도구의-기본-구조)
1. [Python 도구 만들기](#2-python-도구-만들기)
1. [Rust + Python 도구 만들기](#3-rust--python-도구-만들기)
1. [TOOL_SPEC 레퍼런스](#4-tool_spec-레퍼런스)
1. [국제화 (i18n)](#5-국제화-i18n)
1. [테스트와 디버깅](#6-테스트와-디버깅)
1. [참고 예제](#7-참고-예제)

______________________________________________________________________

## 0. 빠른 시작: 스캐폴드 명령

새 도구를 만드는 가장 쉬운 방법은 CLI 프롬프트에서 **`:tools create`** 명령을 사용하는 것입니다. 기본 파일이 자동으로 생성됩니다.

### 사용법

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| 인수 | 필수 | 설명 |
|----------|----------|-------------|
| `<name>` | 예 | 도구 이름(예: `my_search`, `file_processor`) |
| `--lang` | 아니요 | `python`(기본값) 또는 `rust` |
| `--description` | 아니요 | 도구에 대한 짧은 설명 |
| `--output-dir` | 아니요 | 출력 디렉터리(기본값: `UAGENT_EXTERNAL_TOOLS_DIRS`의 첫 번째 경로 또는 현재 디렉터리) |

### 예시

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### 생성되는 파일

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC`와 `run_tool()`를 포함한 도구 구현
- `<name>_tool.json` — i18n 번역 템플릿

두 파일 모두 바로 사용할 수 있습니다. `UAGENT_EXTERNAL_TOOLS_DIRS`에 지정한 디렉터리에 넣고 에이전트를 다시 시작하세요(또는 `system_reload`를 실행하세요).

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs`가 들어 있는 Cargo 프로젝트 디렉터리
- `<name>_tool.py` — 컴파일된 `.pyd`를 불러오는 Python 래퍼

스캐폴드를 생성한 뒤 빌드하고 설치합니다.

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

그런 다음 `<name>_tool.py`와 빌드된 `.pyd`를 `UAGENT_EXTERNAL_TOOLS_DIRS`에 지정한 디렉터리에 넣고 에이전트를 다시 시작하세요.

______________________________________________________________________

## 1. 도구의 기본 구조

도구는 다음 요소로 구성됩니다.

| 요소 | 필수 | 설명 |
|---------|----------|-------------|
| `TOOL_SPEC` | 예 | 도구의 이름, 설명, 매개변수를 정의하는 딕셔너리 |
| `run_tool(args)` | 예 | 도구가 호출될 때 실행되는 함수. `args`는 딕셔너리이고 반환값은 문자열입니다. |
| i18n JSON | 권장 | 번역 JSON 파일(기본 이름은 같음, `<name>_tool.json`) |

### 최소한의 Python 도구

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

## 2. Python 도구 만들기

### 단계

1. **환경 변수 `UAGENT_EXTERNAL_TOOLS_DIRS` 설정** (아직 설정하지 않은 경우)

   예:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   여러 디렉터리는 `:`(Linux/macOS) 또는 `;`(Windows)로 구분합니다. 이전 버전과의 호환을 위해 단수형인 `UAGENT_EXTERNAL_TOOLS_DIR`도 지원합니다.

1. **Python 파일 만들기**

   파일 이름은 자유롭게 정할 수 있지만 `<name>_tool.py` 형식을 권장합니다(예: `my_tool.py`).

1. **필수 요소 구현**

   - `TOOL_SPEC` 딕셔너리
   - `run_tool(args)` 함수
   - 필요하면 i18n JSON 파일

1. **에이전트 다시 시작** (또는 `system_reload` 도구 실행)

### 전체 템플릿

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

i18n에 대한 자세한 내용은 [5절](#5-국제화-i18n)을 참고하세요.

______________________________________________________________________

## 3. Rust + Python 도구 만들기

Rust 구현은 성능이 중요한 작업(대용량 데이터 처리, 암호화, 파일 처리 등)에 적합합니다.
uag는 미리 빌드된 `.pyd` 파일을 직접 불러올 수 있으므로 **최종 사용자는 `pip install`을 실행할 필요가 없습니다**.

### 도구 구성

Rust 도구는 다음 파일로 구성됩니다.

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

배포할 때는 `_tool.py` + `_tool.json` + `.pyd` 파일을 `UAGENT_EXTERNAL_TOOLS_DIRS`에 지정한 디렉터리에 넣습니다.

### 단계

#### 1단계: Rust 프로젝트 만들기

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

#### 2단계: Rust 구현 (src/lib.rs)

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

**핵심 사항:**

- `#[pyfunction(name = "run_<name>")]`로 함수를 공개합니다
- 반환 타입은 `PyResult<String>`입니다
- `#[pymodule]` 함수 이름은 크레이트 이름(`my_rust_tools`)과 같아야 합니다

#### 3단계: 빌드

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll`의 이름을 `my_rust_tools.pyd`로 바꿉니다
Linux: `target/release/libmy_rust_tools.so`의 이름을 `my_rust_tools.so`로 바꿉니다
macOS: `target/release/libmy_rust_tools.dylib`의 이름을 `my_rust_tools.so`로 바꿉니다

또는 maturin 사용:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### 4단계: Python 래퍼 만들기

`UAGENT_EXTERNAL_TOOLS_DIRS`에 지정한 디렉터리에 `my_rust_tool.py`를 만듭니다.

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

**`load_rust_pyd()`의 탐색 순서:**

1. 래퍼 `.py`와 같은 디렉터리에서 `<module_name>.pyd`(또는 `.so`)를 찾습니다
1. 없으면 pip로 설치된 모듈을 사용합니다

#### 5단계: 배포

다음 3개 파일만 있으면 됩니다. 최종 사용자는 `pip install`을 실행할 필요가 **없습니다**.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### 참고 사항

- **빌드할 때만:** Rust 툴체인과 `maturin`이 필요합니다
  ```bash
  pip install maturin
  ```
- Rust 크레이트 이름(`[lib] name`, `Cargo.toml`)은 `load_rust_pyd()`의 첫 번째 인수와 같아야 합니다
- 래퍼와 `.pyd` 파일은 같은 디렉터리에 있기만 하면 이름이 서로 달라도 됩니다

______________________________________________________________________

## 4. TOOL_SPEC 레퍼런스

### 기본 구조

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

### 속성

| 필드 | 타입 | 설명 |
|-------|------|-------------|
| `type` | str | 항상 `"function"` |
| `x_build` | str | Rust 구현이면 `"rust"`(Python이면 생략) |
| `tool_level` | int | 0=활성화, 1=조건부(기본값), -1=비활성화 |
| `x_parallel_safe` | bool | 서로 독립적인 호출을 동시에 실행해도 되는지 여부 |
| `function.name` | str | **필수**. 도구 이름(소문자 + 숫자 + 밑줄) |
| `function.description` | str | **필수**. 설명 |
| `function.x_search_terms` | list[str] | i18n을 지원하는 검색 키워드(`_(...)`로 감싸기) |
| `function.x_search_terms_en` | list[str] | 고정된 영어 검색 키워드 |
| `function.parameters` | dict | 매개변수 정의(OpenAI function calling 형식) |

______________________________________________________________________

## 5. 국제화 (i18n)

### 번역 방식

`make_tool_translator(__file__)`를 호출하면 같은 디렉터리에 있는 같은 기본 이름의 `.json` 파일에서 번역을 불러옵니다.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### 번역 키 사용하기

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON 파일 형식

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

도구 JSON에는 영어가 아닌 번역만 저장합니다. 영어 원문의 기준은 Python의 `default=` 값이며, `x_search_terms_en`에는 고정된 영어 검색 키워드를 저장합니다. 지원되는 언어 코드는 기존 번역 JSON 파일을 참고하세요.

______________________________________________________________________

## 6. 테스트와 디버깅

### 구문 검사

```bash
python -m py_compile my_tool.py
```

### 도구 로드 확인

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### 오류 로그

도구를 불러오는 중 발생한 오류는 stderr에 출력됩니다. 도구가 로드되지 않으면 uag 시작 로그를 확인하세요.

______________________________________________________________________

## 7. 참고 예제

### Python 도구 예제

- `date_calc_tool.py` (`src/uagent/tools/`) — 날짜 계산. 외부 디렉터리에 복사해 원하는 대로 수정하세요.
- `calculator_tool.py` (`src/uagent/tools/`) — 계산기.

### Rust 도구 예제

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID 생성
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — 슬러그 변환

`_tool.py` 파일과 `.pyd` 파일을 `UAGENT_EXTERNAL_TOOLS_DIRS`에 지정한 디렉터리에 복사하면 외부 도구로 사용할 수 있습니다.

### 외부 도구 디렉터리 설정

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

여러 디렉터리는 `:`(Linux/macOS) 또는 `;`(Windows)로 구분합니다. 이전 버전과의 호환을 위해 단수형인 `UAGENT_EXTERNAL_TOOLS_DIR`도 지원합니다.
