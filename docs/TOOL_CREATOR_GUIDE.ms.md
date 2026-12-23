# Panduan Mencipta Alat

Panduan ini menerangkan cara menambah alat anda sendiri pada uag **tanpa mengubah suai uag itu sendiri**.
Jika anda mahu menambah alat terus ke dalam pepohon sumber uag, lihat
[DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Isi Kandungan

0. [Mula Pantas: Perintah Scaffold](#0-mula-pantas-perintah-scaffold)
1. [Struktur Asas Alat](#1-struktur-asas-alat)
1. [Mencipta Alat Python](#2-mencipta-alat-python)
1. [Mencipta Alat Rust + Python](#3-mencipta-alat-rust--python)
1. [Rujukan TOOL_SPEC](#4-rujukan-tool_spec)
1. [Pengantarabangsaan (i18n)](#5-pengantarabangsaan-i18n)
1. [Pengujian dan Penyahpepijatan](#6-pengujian-dan-penyahpepijatan)
1. [Contoh Rujukan](#7-contoh-rujukan)

______________________________________________________________________

## 0. Mula Pantas: Perintah Scaffold

Cara paling mudah untuk mencipta alat baharu ialah menggunakan perintah **`:tools create`**
pada gesaan CLI. Perintah ini menjana fail asas secara automatik.

### Penggunaan

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argumen | Diperlukan | Penerangan |
|----------|----------|-------------|
| `<name>` | Ya | Nama alat (cth., `my_search`, `file_processor`) |
| `--lang` | Tidak | `python` (lalai) atau `rust` |
| `--description` | Tidak | Penerangan ringkas tentang alat |
| `--output-dir` | Tidak | Direktori output (lalai: laluan pertama dalam `UAGENT_EXTERNAL_TOOLS_DIRS`, atau direktori semasa) |

### Contoh

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Fail yang Dijana

**Python (`--lang python`)**:

- `<name>_tool.py` — Pelaksanaan alat dengan `TOOL_SPEC` dan `run_tool()`
- `<name>_tool.json` — Templat terjemahan i18n

Kedua-dua fail sedia untuk digunakan. Letakkannya dalam direktori `UAGENT_EXTERNAL_TOOLS_DIRS` anda
dan mulakan semula ejen (atau jalankan `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Direktori projek Cargo dengan `Cargo.toml`, `pyproject.toml` dan `src/lib.rs`
- `<name>_tool.py` — Pembalut Python yang memuatkan `.pyd` yang telah dikompil

Selepas fail asas dijana, bina dan pasang:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Kemudian letakkan `<name>_tool.py` dan `.pyd` yang telah dibina dalam direktori
`UAGENT_EXTERNAL_TOOLS_DIRS` anda dan mulakan semula ejen.

______________________________________________________________________

## 1. Struktur Asas Alat

Sesebuah alat terdiri daripada elemen berikut:

| Elemen | Diperlukan | Penerangan |
|---------|----------|-------------|
| `TOOL_SPEC` | Ya | Kamus yang mentakrifkan nama, penerangan dan parameter alat |
| `run_tool(args)` | Ya | Fungsi yang dilaksanakan apabila alat dipanggil. `args` ialah dict dan nilai pulangannya ialah rentetan. |
| JSON i18n | Disyorkan | Fail JSON terjemahan (nama asas yang sama, `<name>_tool.json`) |

### Alat Python Minimum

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

## 2. Mencipta Alat Python

### Langkah-langkah

1. **Tetapkan pemboleh ubah persekitaran `UAGENT_EXTERNAL_TOOLS_DIRS`** (jika belum ditetapkan)

   Contoh:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Berbilang direktori boleh dipisahkan dengan `:` (Linux/macOS) atau `;` (Windows).
   `UAGENT_EXTERNAL_TOOLS_DIR` (tunggal) juga disokong untuk keserasian ke belakang.

1. **Cipta fail Python**

   Anda bebas memilih nama fail, tetapi penamaan `<name>_tool.py` disyorkan (cth., `my_tool.py`).

1. **Laksanakan elemen yang diperlukan**

   - Kamus `TOOL_SPEC`
   - Fungsi `run_tool(args)`
   - Fail JSON i18n, jika perlu

1. **Mulakan semula ejen** (atau jalankan alat `system_reload`)

### Templat Penuh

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

Lihat [Bahagian 5](#5-pengantarabangsaan-i18n) untuk butiran i18n.

______________________________________________________________________

## 3. Mencipta Alat Rust + Python

Pelaksanaan Rust sesuai untuk tugas yang memerlukan prestasi tinggi (pemprosesan data berat, kriptografi, pemprosesan fail dan sebagainya).
uag boleh memuatkan fail `.pyd` prabina secara terus, jadi **pengguna akhir tidak memerlukan `pip install`**.

### Struktur Alat

Sesebuah alat Rust terdiri daripada fail berikut:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Untuk pengedaran, letakkan fail `_tool.py` + `_tool.json` + `.pyd` dalam
direktori `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Langkah-langkah

#### Langkah 1: Cipta projek Rust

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

#### Langkah 2: Pelaksanaan Rust (src/lib.rs)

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

**Perkara penting:**

- Dedahkan fungsi dengan `#[pyfunction(name = "run_<name>")]`
- Jenis pulangan ialah `PyResult<String>`
- Nama fungsi `#[pymodule]` mesti sepadan dengan nama crate (`my_rust_tools`)

#### Langkah 3: Bina

```bash
cd my_rust_tool
cargo build --release
```

Windows: namakan semula `target/release/my_rust_tools.dll` kepada `my_rust_tools.pyd`
Linux: namakan semula `target/release/libmy_rust_tools.so` kepada `my_rust_tools.so`
macOS: namakan semula `target/release/libmy_rust_tools.dylib` kepada `my_rust_tools.so`

Atau gunakan maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Langkah 4: Cipta pembalut Python

Cipta `my_rust_tool.py` dalam direktori `UAGENT_EXTERNAL_TOOLS_DIRS` anda:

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

**Tertib carian `load_rust_pyd()`:**

1. Cari `<module_name>.pyd` (atau `.so`) dalam direktori yang sama dengan `.py` pembalut
1. Jika tiada, gunakan modul yang dipasang dengan pip

#### Langkah 5: Pengedaran

Hanya 3 fail ini diperlukan. Pengguna akhir **tidak** memerlukan sebarang `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Nota

- **Semasa pembinaan sahaja:** Rantai alat Rust dan `maturin` diperlukan
  ```bash
  pip install maturin
  ```
- Nama crate Rust (`[lib] name` dalam `Cargo.toml`) mesti sepadan dengan argumen pertama `load_rust_pyd()`
- Nama fail pembalut dan nama `.pyd` tidak perlu sama, asalkan kedua-duanya berada dalam direktori yang sama

______________________________________________________________________

## 4. Rujukan TOOL_SPEC

### Struktur Asas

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

### Sifat

| Medan | Jenis | Penerangan |
|-------|------|-------------|
| `type` | str | Sentiasa `"function"` |
| `x_build` | str | `"rust"` untuk pelaksanaan Rust (tinggalkan untuk Python) |
| `tool_level` | int | 0=didayakan, 1=bersyarat (lalai), -1=dinyahdayakan |
| `x_parallel_safe` | bool | Sama ada panggilan yang tidak saling bergantung boleh dijalankan serentak |
| `function.name` | str | **Diperlukan**. Nama alat (huruf kecil + digit + garis bawah) |
| `function.description` | str | **Diperlukan**. Penerangan |
| `function.x_search_terms` | list[str] | Kata kunci carian dengan sokongan i18n (balut dengan `_(...)`) |
| `function.x_search_terms_en` | list[str] | Kata kunci carian tetap dalam bahasa Inggeris |
| `function.parameters` | dict | Takrifan parameter (format function calling OpenAI) |

______________________________________________________________________

## 5. Pengantarabangsaan (i18n)

### Mekanisme Terjemahan

Panggilan `make_tool_translator(__file__)` memuatkan terjemahan daripada fail `.json`
yang mempunyai nama asas yang sama dalam direktori yang sama.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Menggunakan Kunci Terjemahan

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Format Fail JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON alat hanya menyimpan terjemahan selain bahasa Inggeris. Nilai `default=` dalam Python ialah sumber rasmi teks bahasa Inggeris, dan `x_search_terms_en` menyimpan kata kunci tetap dalam bahasa Inggeris. Lihat fail JSON terjemahan sedia ada untuk kod bahasa yang disokong.

______________________________________________________________________

## 6. Pengujian dan Penyahpepijatan

### Semakan Sintaks

```bash
python -m py_compile my_tool.py
```

### Sahkan Alat Dimuatkan

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Log Ralat

Ralat semasa memuatkan alat dipaparkan pada stderr. Jika alat anda tidak dimuatkan,
semak log permulaan uag.

______________________________________________________________________

## 7. Contoh Rujukan

### Contoh Alat Python

- `date_calc_tool.py` (dalam `src/uagent/tools/`) — Pengiraan tarikh. Salin ke direktori anda sendiri dan sesuaikan.
- `calculator_tool.py` (dalam `src/uagent/tools/`) — Kalkulator.

### Contoh Alat Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (dalam `src/uagent/tools_rust/`) — Penjanaan UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (dalam `src/uagent/tools_rust/`) — Penukaran kepada slug

Salin fail `_tool.py` dan `.pyd` ke dalam direktori `UAGENT_EXTERNAL_TOOLS_DIRS` untuk menggunakannya sebagai alat luaran.

### Menyediakan Direktori Alat Luaran

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Berbilang direktori boleh dipisahkan dengan `:` (Linux/macOS) atau `;` (Windows).
`UAGENT_EXTERNAL_TOOLS_DIR` (tunggal) juga disokong untuk keserasian ke belakang.
