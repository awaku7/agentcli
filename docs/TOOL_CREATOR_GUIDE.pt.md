# Guia de criação de ferramentas

Este guia explica como adicionar as suas próprias ferramentas ao uag **sem modificar o próprio uag**.
Se quiser adicionar uma ferramenta diretamente à árvore de código-fonte do uag, consulte [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Índice

0. [Início rápido: comando de geração](#0-início-rápido-comando-de-geração)
1. [Estrutura básica de uma ferramenta](#1-estrutura-básica-de-uma-ferramenta)
1. [Criar uma ferramenta Python](#2-criar-uma-ferramenta-python)
1. [Criar uma ferramenta Rust + Python](#3-criar-uma-ferramenta-rust--python)
1. [Referência de TOOL_SPEC](#4-referência-de-tool_spec)
1. [Internacionalização (i18n)](#5-internacionalização-i18n)
1. [Testes e depuração](#6-testes-e-depuração)
1. [Exemplos de referência](#7-exemplos-de-referência)

______________________________________________________________________

## 0. Início rápido: comando de geração

A forma mais simples de criar uma nova ferramenta é utilizar o comando **`:tools create`** na linha de comandos da CLI. O comando gera automaticamente os ficheiros de base.

### Utilização

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argumento | Obrigatório | Descrição |
|----------|----------|-------------|
| `<name>` | Sim | Nome da ferramenta (p. ex., `my_search`, `file_processor`) |
| `--lang` | Não | `python` (predefinição) ou `rust` |
| `--description` | Não | Breve descrição da ferramenta |
| `--output-dir` | Não | Diretório de saída (predefinição: o primeiro caminho em `UAGENT_EXTERNAL_TOOLS_DIRS` ou o diretório atual) |

### Exemplos

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### O que é gerado

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementação da ferramenta com `TOOL_SPEC` e `run_tool()`
- `<name>_tool.json` — Modelo de tradução i18n

Ambos os ficheiros estão prontos a utilizar. Coloque-os num diretório de `UAGENT_EXTERNAL_TOOLS_DIRS` e reinicie o agente (ou execute `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Diretório do projeto Cargo com `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Wrapper Python que carrega o `.pyd` compilado

Depois de gerar a estrutura, compile e instale:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Em seguida, coloque `<name>_tool.py` e o `.pyd` compilado num diretório de `UAGENT_EXTERNAL_TOOLS_DIRS` e reinicie o agente.

______________________________________________________________________

## 1. Estrutura básica de uma ferramenta

Uma ferramenta é composta pelos seguintes elementos:

| Elemento | Obrigatório | Descrição |
|---------|----------|-------------|
| `TOOL_SPEC` | Sim | Dicionário que define o nome, a descrição e os parâmetros da ferramenta |
| `run_tool(args)` | Sim | Função executada quando a ferramenta é chamada. `args` é um dicionário e o valor devolvido é uma cadeia de caracteres. |
| i18n JSON | Recomendado | Ficheiro JSON de tradução (mesmo nome de base, `<name>_tool.json`) |

### Ferramenta Python mínima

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

## 2. Criar uma ferramenta Python

### Passos

1. **Defina a variável de ambiente `UAGENT_EXTERNAL_TOOLS_DIRS`** (se ainda não estiver definida)

   Exemplo:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   É possível separar vários diretórios com `:` (Linux/macOS) ou `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (no singular) também é suportada, por retrocompatibilidade.

1. **Crie um ficheiro Python**

   O nome do ficheiro é livre, mas recomenda-se a forma `<name>_tool.py` (p. ex., `my_tool.py`).

1. **Implemente os elementos obrigatórios**

   - O dicionário `TOOL_SPEC`
   - A função `run_tool(args)`
   - Opcionalmente, um ficheiro JSON de i18n

1. **Reinicie o agente** (ou execute a ferramenta `system_reload`)

### Modelo completo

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

Consulte a [secção 5](#5-internacionalização-i18n) para mais detalhes sobre i18n.

______________________________________________________________________

## 3. Criar uma ferramenta Rust + Python

Uma implementação em Rust é ideal para tarefas em que o desempenho é crítico (processamento intensivo de dados, criptografia, processamento de ficheiros, etc.).
O uag consegue carregar diretamente ficheiros `.pyd` pré-compilados, pelo que **os utilizadores finais não precisam de `pip install`**.

### Estrutura da ferramenta

Uma ferramenta Rust é composta pelos seguintes ficheiros:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Para distribuição, coloque os ficheiros `_tool.py` + `_tool.json` + `.pyd` num diretório de `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Passos

#### Passo 1: Criar o projeto Rust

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

#### Passo 2: Implementação em Rust (src/lib.rs)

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

**Pontos principais:**

- Exponha as funções com `#[pyfunction(name = "run_<name>")]`
- O tipo de retorno é `PyResult<String>`
- O nome da função `#[pymodule]` tem de corresponder ao nome do crate (`my_rust_tools`)

#### Passo 3: Compilar

```bash
cd my_rust_tool
cargo build --release
```

Windows: mude o nome de `target/release/my_rust_tools.dll` para `my_rust_tools.pyd`
Linux: mude o nome de `target/release/libmy_rust_tools.so` para `my_rust_tools.so`
macOS: mude o nome de `target/release/libmy_rust_tools.dylib` para `my_rust_tools.so`

Ou com o maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Passo 4: Criar o wrapper Python

Crie `my_rust_tool.py` num diretório de `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Ordem de procura de `load_rust_pyd()`:**

1. Procura `<module_name>.pyd` (ou `.so`) no mesmo diretório do `.py` do wrapper
1. Se não encontrar, utiliza um módulo instalado com o pip

#### Passo 5: Distribuição

Só são necessários estes 3 ficheiros. Os utilizadores finais **não** precisam de qualquer `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Notas

- **Apenas na compilação:** são necessários o conjunto de ferramentas Rust e o `maturin`
  ```bash
  pip install maturin
  ```
- O nome do crate Rust (`[lib] name`, `Cargo.toml`) tem de corresponder ao primeiro argumento de `load_rust_pyd()`
- Os nomes do wrapper e do ficheiro `.pyd` podem ser diferentes, desde que ambos estejam no mesmo diretório

______________________________________________________________________

## 4. Referência de TOOL_SPEC

### Estrutura básica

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

### Propriedades

| Campo | Tipo | Descrição |
|-------|------|-------------|
| `type` | str | Sempre `"function"` |
| `x_build` | str | `"rust"` para uma implementação em Rust (omitir em Python) |
| `tool_level` | int | 0=ativada, 1=condicional (predefinição), -1=desativada |
| `x_parallel_safe` | bool | Se as chamadas independentes podem ser executadas em simultâneo |
| `function.name` | str | **Obrigatório**. Nome da ferramenta (minúsculas + algarismos + sublinhado) |
| `function.description` | str | **Obrigatório**. Descrição |
| `function.x_search_terms` | list[str] | Palavras-chave de pesquisa com suporte de i18n (envolver com `_(...)`) |
| `function.x_search_terms_en` | list[str] | Palavras-chave de pesquisa fixas em inglês |
| `function.parameters` | dict | Definição dos parâmetros (formato function calling da OpenAI) |

______________________________________________________________________

## 5. Internacionalização (i18n)

### Mecanismo de tradução

A chamada a `make_tool_translator(__file__)` carrega as traduções de um ficheiro `.json` com o mesmo nome de base no mesmo diretório.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Utilizar chaves de tradução

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formato do ficheiro JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

O JSON da ferramenta guarda apenas traduções para línguas que não o inglês. Os valores de `default=` em Python são a fonte oficial em inglês, e `x_search_terms_en` guarda palavras-chave de pesquisa fixas em inglês. Consulte os ficheiros JSON de tradução existentes para ver os códigos de língua suportados.

______________________________________________________________________

## 6. Testes e depuração

### Verificação da sintaxe

```bash
python -m py_compile my_tool.py
```

### Confirmar que a ferramenta é carregada

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Registos de erros

Os erros ocorridos ao carregar ferramentas são apresentados em stderr. Se a sua ferramenta não for carregada, consulte os registos de arranque do uag.

______________________________________________________________________

## 7. Exemplos de referência

### Exemplos de ferramentas Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Cálculo de datas. Copie para um diretório externo e personalize.
- `calculator_tool.py` (`src/uagent/tools/`) — Calculadora.

### Exemplos de ferramentas Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Geração de UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Conversão para slug

Copie os ficheiros `_tool.py` e `.pyd` para um diretório de `UAGENT_EXTERNAL_TOOLS_DIRS` para os utilizar como ferramentas externas.

### Configurar diretórios de ferramentas externas

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

É possível separar vários diretórios com `:` (Linux/macOS) ou `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (no singular) também é suportada, por retrocompatibilidade.
