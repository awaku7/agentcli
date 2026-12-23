# Guía para crear herramientas

Esta guía explica cómo añadir tus propias herramientas a uag **sin modificar el propio uag**.
Si quieres añadir una herramienta directamente al árbol de código fuente de uag, consulta [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Índice

0. [Inicio rápido: comando de generación](#0-inicio-rápido-comando-de-generación)
1. [Estructura básica de una herramienta](#1-estructura-básica-de-una-herramienta)
1. [Crear una herramienta en Python](#2-crear-una-herramienta-en-python)
1. [Crear una herramienta en Rust + Python](#3-crear-una-herramienta-en-rust--python)
1. [Referencia de TOOL_SPEC](#4-referencia-de-tool_spec)
1. [Internacionalización (i18n)](#5-internacionalización-i18n)
1. [Pruebas y depuración](#6-pruebas-y-depuración)
1. [Ejemplos de referencia](#7-ejemplos-de-referencia)

______________________________________________________________________

## 0. Inicio rápido: comando de generación

La forma más sencilla de crear una herramienta nueva es usar el comando **`:tools create`** en la línea de la CLI. Genera automáticamente los archivos base.

### Uso

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argumento | Obligatorio | Descripción |
|----------|----------|-------------|
| `<name>` | Sí | Nombre de la herramienta (p. ej., `my_search`, `file_processor`) |
| `--lang` | No | `python` (predeterminado) o `rust` |
| `--description` | No | Descripción breve de la herramienta |
| `--output-dir` | No | Directorio de salida (predeterminado: la primera ruta de `UAGENT_EXTERNAL_TOOLS_DIRS` o el directorio actual) |

### Ejemplos

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Qué se genera

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementación de la herramienta con `TOOL_SPEC` y `run_tool()`
- `<name>_tool.json` — Plantilla de traducción i18n

Ambos archivos están listos para usarse. Colócalos en un directorio de `UAGENT_EXTERNAL_TOOLS_DIRS` y reinicia el agente (o ejecuta `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Directorio del proyecto Cargo con `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Envoltorio de Python que carga el `.pyd` compilado

Después de generar la estructura, compila e instala:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

A continuación, coloca `<name>_tool.py` y el `.pyd` compilado en un directorio de `UAGENT_EXTERNAL_TOOLS_DIRS` y reinicia el agente.

______________________________________________________________________

## 1. Estructura básica de una herramienta

Una herramienta consta de los siguientes elementos:

| Elemento | Obligatorio | Descripción |
|---------|----------|-------------|
| `TOOL_SPEC` | Sí | Diccionario que define el nombre, la descripción y los parámetros de la herramienta |
| `run_tool(args)` | Sí | Función que se ejecuta cuando se llama a la herramienta. `args` es un diccionario y el valor devuelto es una cadena. |
| i18n JSON | Recomendado | Archivo JSON de traducción (mismo nombre base, `<name>_tool.json`) |

### Herramienta mínima en Python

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

## 2. Crear una herramienta en Python

### Pasos

1. **Define la variable de entorno `UAGENT_EXTERNAL_TOOLS_DIRS`** (si aún no está definida)

   Ejemplo:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Se pueden separar varios directorios con `:` (Linux/macOS) o `;` (Windows). También se admite `UAGENT_EXTERNAL_TOOLS_DIR` (en singular) por compatibilidad con versiones anteriores.

1. **Crea un archivo de Python**

   El nombre del archivo es libre, pero se recomienda la forma `<name>_tool.py` (p. ej., `my_tool.py`).

1. **Implementa los elementos obligatorios**

   - El diccionario `TOOL_SPEC`
   - La función `run_tool(args)`
   - Opcionalmente, un archivo JSON de i18n

1. **Reinicia el agente** (o ejecuta la herramienta `system_reload`)

### Plantilla completa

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

Consulta la [sección 5](#5-internacionalización-i18n) para más detalles sobre i18n.

______________________________________________________________________

## 3. Crear una herramienta en Rust + Python

Una implementación en Rust es ideal para tareas en las que el rendimiento es crítico (procesamiento intensivo de datos, criptografía, procesamiento de archivos, etc.).
uag puede cargar directamente archivos `.pyd` precompilados, por lo que **los usuarios finales no necesitan `pip install`**.

### Estructura de la herramienta

Una herramienta en Rust consta de los siguientes archivos:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Para distribuirla, coloca los archivos `_tool.py` + `_tool.json` + `.pyd` en un directorio de `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Pasos

#### Paso 1: Crear el proyecto de Rust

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

#### Paso 2: Implementación en Rust (src/lib.rs)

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

**Puntos clave:**

- Expón las funciones con `#[pyfunction(name = "run_<name>")]`
- El tipo de retorno es `PyResult<String>`
- El nombre de la función `#[pymodule]` debe coincidir con el nombre del crate (`my_rust_tools`)

#### Paso 3: Compilar

```bash
cd my_rust_tool
cargo build --release
```

Windows: cambia el nombre de `target/release/my_rust_tools.dll` a `my_rust_tools.pyd`
Linux: cambia el nombre de `target/release/libmy_rust_tools.so` a `my_rust_tools.so`
macOS: cambia el nombre de `target/release/libmy_rust_tools.dylib` a `my_rust_tools.so`

O con maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Paso 4: Crear el envoltorio de Python

Crea `my_rust_tool.py` en un directorio de `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Orden de búsqueda de `load_rust_pyd()`:**

1. Busca `<module_name>.pyd` (o `.so`) en el mismo directorio que el `.py` del envoltorio
1. Si no lo encuentra, usa un módulo instalado con pip

#### Paso 5: Distribución

Solo se necesitan estos 3 archivos. Los usuarios finales **no** necesitan ningún `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Notas

- **Solo al compilar:** se necesitan las herramientas de Rust y `maturin`
  ```bash
  pip install maturin
  ```
- El nombre del crate de Rust (`[lib] name`, `Cargo.toml`) debe coincidir con el primer argumento de `load_rust_pyd()`
- Los nombres del envoltorio y del archivo `.pyd` pueden ser distintos, siempre que ambos estén en el mismo directorio

______________________________________________________________________

## 4. Referencia de TOOL_SPEC

### Estructura básica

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

### Propiedades

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `type` | str | Siempre `"function"` |
| `x_build` | str | `"rust"` para una implementación en Rust (se omite en Python) |
| `tool_level` | int | 0=activada, 1=condicional (predeterminado), -1=desactivada |
| `x_parallel_safe` | bool | Si las llamadas independientes pueden ejecutarse a la vez |
| `function.name` | str | **Obligatorio**. Nombre de la herramienta (minúsculas + dígitos + guion bajo) |
| `function.description` | str | **Obligatorio**. Descripción |
| `function.x_search_terms` | list[str] | Palabras clave de búsqueda compatibles con i18n (rodéalas con `_(...)`) |
| `function.x_search_terms_en` | list[str] | Palabras clave de búsqueda fijas en inglés |
| `function.parameters` | dict | Definición de los parámetros (formato function calling de OpenAI) |

______________________________________________________________________

## 5. Internacionalización (i18n)

### Cómo funciona la traducción

Al llamar a `make_tool_translator(__file__)` se cargan las traducciones de un archivo `.json` con el mismo nombre base en el mismo directorio.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Usar claves de traducción

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Formato del archivo JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

El JSON de la herramienta solo guarda traducciones a idiomas distintos del inglés. Los valores `default=` de Python son la fuente oficial en inglés, y `x_search_terms_en` guarda palabras clave de búsqueda fijas en inglés. Consulta los archivos JSON de traducción existentes para ver los códigos de idioma admitidos.

______________________________________________________________________

## 6. Pruebas y depuración

### Comprobación de la sintaxis

```bash
python -m py_compile my_tool.py
```

### Comprobar que la herramienta se carga

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Registros de errores

Los errores que se producen al cargar herramientas se muestran en stderr. Si tu herramienta no se carga, revisa los registros de inicio de uag.

______________________________________________________________________

## 7. Ejemplos de referencia

### Ejemplos de herramientas en Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Cálculo de fechas. Cópiala en un directorio externo y personalízala.
- `calculator_tool.py` (`src/uagent/tools/`) — Calculadora.

### Ejemplos de herramientas en Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Generación de UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Conversión a slug

Copia los archivos `_tool.py` y `.pyd` en un directorio de `UAGENT_EXTERNAL_TOOLS_DIRS` para usarlos como herramientas externas.

### Configurar los directorios de herramientas externas

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Se pueden separar varios directorios con `:` (Linux/macOS) o `;` (Windows). También se admite `UAGENT_EXTERNAL_TOOLS_DIR` (en singular) por compatibilidad con versiones anteriores.
