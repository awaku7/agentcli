# Panduan Membuat Alat

Panduan ini menjelaskan cara menambahkan alat Anda sendiri ke uag **tanpa mengubah uag itu sendiri**.
Jika Anda ingin menambahkan alat langsung ke pohon sumber uag, lihat [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Daftar Isi

0. [Mulai Cepat: Perintah Scaffold](#0-mulai-cepat-perintah-scaffold)
1. [Struktur Dasar Alat](#1-struktur-dasar-alat)
1. [Membuat Alat Python](#2-membuat-alat-python)
1. [Membuat Alat Rust + Python](#3-membuat-alat-rust--python)
1. [Referensi TOOL_SPEC](#4-referensi-tool_spec)
1. [Internasionalisasi (i18n)](#5-internasionalisasi-i18n)
1. [Pengujian dan Debugging](#6-pengujian-dan-debugging)
1. [Contoh Referensi](#7-contoh-referensi)

______________________________________________________________________

## 0. Mulai Cepat: Perintah Scaffold

Cara termudah untuk membuat alat baru adalah menggunakan perintah **`:tools create`** dari prompt CLI. Perintah ini membuat file kerangka secara otomatis.

### Penggunaan

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argumen | Wajib | Deskripsi |
|----------|----------|-------------|
| `<name>` | Ya | Nama alat (misalnya, `my_search`, `file_processor`) |
| `--lang` | Tidak | `python` (bawaan) atau `rust` |
| `--description` | Tidak | Deskripsi singkat alat |
| `--output-dir` | Tidak | Direktori keluaran (bawaan: jalur pertama di `UAGENT_EXTERNAL_TOOLS_DIRS`, atau direktori saat ini) |

### Contoh

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Apa yang Dihasilkan

**Python (`--lang python`)**:

- `<name>_tool.py` — Implementasi alat dengan `TOOL_SPEC` dan `run_tool()`
- `<name>_tool.json` — Templat terjemahan i18n

Kedua file siap digunakan. Letakkan di direktori `UAGENT_EXTERNAL_TOOLS_DIRS` Anda lalu mulai ulang agen (atau jalankan `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Direktori proyek Cargo dengan `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Pembungkus Python yang memuat `.pyd` hasil kompilasi

Setelah kerangka dibuat, bangun dan pasang:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Kemudian letakkan `<name>_tool.py` dan `.pyd` hasil pembangunan di direktori `UAGENT_EXTERNAL_TOOLS_DIRS` Anda lalu mulai ulang agen.

______________________________________________________________________

## 1. Struktur Dasar Alat

Sebuah alat terdiri dari elemen-elemen berikut:

| Elemen | Wajib | Deskripsi |
|---------|----------|-------------|
| `TOOL_SPEC` | Ya | Kamus yang mendefinisikan nama, deskripsi, dan parameter alat |
| `run_tool(args)` | Ya | Fungsi yang dijalankan saat alat dipanggil. `args` berupa dict, dan nilai kembaliannya berupa string. |
| i18n JSON | Disarankan | File JSON terjemahan (nama dasar sama, `<name>_tool.json`) |

### Alat Python Minimal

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

## 2. Membuat Alat Python

### Langkah-langkah

1. **Atur variabel lingkungan `UAGENT_EXTERNAL_TOOLS_DIRS`** (jika belum diatur)

   Contoh:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Beberapa direktori dapat dipisahkan dengan `:` (Linux/macOS) atau `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (tunggal) juga didukung untuk kompatibilitas mundur.

1. **Buat file Python**

   Nama file bebas, tetapi penamaan `<name>_tool.py` disarankan (misalnya `my_tool.py`).

1. **Implementasikan elemen yang wajib**

   - Kamus `TOOL_SPEC`
   - Fungsi `run_tool(args)`
   - Opsional, file JSON i18n

1. **Mulai ulang agen** (atau jalankan alat `system_reload`)

### Templat Lengkap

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

Lihat [Bagian 5](#5-internasionalisasi-i18n) untuk detail i18n.

______________________________________________________________________

## 3. Membuat Alat Rust + Python

Implementasi Rust ideal untuk tugas yang menuntut performa tinggi (pemrosesan data berat, kriptografi, pemrosesan file, dan sebagainya).
uag dapat memuat file `.pyd` yang sudah dibangun secara langsung, sehingga **pengguna akhir tidak memerlukan `pip install`**.

### Struktur Alat

Alat Rust terdiri dari file-file berikut:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Untuk distribusi, letakkan file `_tool.py` + `_tool.json` + `.pyd` di `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Langkah-langkah

#### Langkah 1: Buat proyek Rust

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

#### Langkah 2: Implementasi Rust (src/lib.rs)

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

**Poin penting:**

- Ekspos fungsi dengan `#[pyfunction(name = "run_<name>")]`
- Tipe kembaliannya adalah `PyResult<String>`
- Nama fungsi `#[pymodule]` harus sama dengan nama crate (`my_rust_tools`)

#### Langkah 3: Bangun

```bash
cd my_rust_tool
cargo build --release
```

Windows: ganti nama `target/release/my_rust_tools.dll` menjadi `my_rust_tools.pyd`
Linux: ganti nama `target/release/libmy_rust_tools.so` menjadi `my_rust_tools.so`
macOS: ganti nama `target/release/libmy_rust_tools.dylib` menjadi `my_rust_tools.so`

Atau menggunakan maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Langkah 4: Buat pembungkus Python

Buat `my_rust_tool.py` di direktori `UAGENT_EXTERNAL_TOOLS_DIRS` Anda:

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

**Urutan pencarian `load_rust_pyd()`:**

1. Mencari `<module_name>.pyd` (atau `.so`) di direktori yang sama dengan `.py` pembungkus
1. Jika tidak ada, menggunakan modul yang dipasang dengan pip

#### Langkah 5: Distribusi

Hanya 3 file ini yang diperlukan. Pengguna akhir **tidak** memerlukan `pip install` apa pun.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Catatan

- **Hanya saat membangun:** toolchain Rust dan `maturin` diperlukan
  ```bash
  pip install maturin
  ```
- Nama crate Rust (`[lib] name`, `Cargo.toml`) harus sama dengan argumen pertama `load_rust_pyd()`
- Nama file pembungkus dan nama `.pyd` tidak harus sama, asalkan keduanya berada di direktori yang sama

______________________________________________________________________

## 4. Referensi TOOL_SPEC

### Struktur Dasar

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

### Properti

| Field | Tipe | Deskripsi |
|-------|------|-------------|
| `type` | str | Selalu `"function"` |
| `x_build` | str | `"rust"` untuk implementasi Rust (hilangkan untuk Python) |
| `tool_level` | int | 0=aktif, 1=bersyarat (bawaan), -1=nonaktif |
| `x_parallel_safe` | bool | Apakah panggilan yang saling independen boleh berjalan bersamaan |
| `function.name` | str | **Wajib**. Nama alat (huruf kecil + angka + garis bawah) |
| `function.description` | str | **Wajib**. Deskripsi |
| `function.x_search_terms` | list[str] | Kata kunci pencarian yang mendukung i18n (bungkus dengan `_(...)`) |
| `function.x_search_terms_en` | list[str] | Kata kunci pencarian tetap dalam bahasa Inggris |
| `function.parameters` | dict | Definisi parameter (format function calling OpenAI) |

______________________________________________________________________

## 5. Internasionalisasi (i18n)

### Mekanisme Terjemahan

Memanggil `make_tool_translator(__file__)` akan memuat terjemahan dari file `.json` dengan nama dasar yang sama di direktori yang sama.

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

### Format File JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

JSON alat hanya menyimpan terjemahan selain bahasa Inggris. Nilai `default=` di Python adalah sumber resmi teks bahasa Inggris, dan `x_search_terms_en` menyimpan kata kunci pencarian tetap dalam bahasa Inggris. Lihat file JSON terjemahan yang ada untuk kode bahasa yang didukung.

______________________________________________________________________

## 6. Pengujian dan Debugging

### Pemeriksaan Sintaks

```bash
python -m py_compile my_tool.py
```

### Memastikan Alat Dimuat

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Log Kesalahan

Kesalahan saat memuat alat ditampilkan di stderr. Jika alat Anda tidak dimuat, periksa log startup uag.

______________________________________________________________________

## 7. Contoh Referensi

### Contoh Alat Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Perhitungan tanggal. Salin ke direktori eksternal lalu sesuaikan.
- `calculator_tool.py` (`src/uagent/tools/`) — Kalkulator.

### Contoh Alat Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Pembuatan UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Konversi slug

Salin file `_tool.py` dan `.pyd` ke `UAGENT_EXTERNAL_TOOLS_DIRS` untuk menggunakannya sebagai alat eksternal.

### Menyiapkan Direktori Alat Eksternal

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Beberapa direktori dapat dipisahkan dengan `:` (Linux/macOS) atau `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (tunggal) juga didukung untuk kompatibilitas mundur.
