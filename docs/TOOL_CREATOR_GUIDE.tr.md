# Araç Oluşturma Kılavuzu

Bu kılavuz, **uag'ın kendisini değiştirmeden** kendi araçlarınızı uag'a nasıl ekleyeceğinizi açıklar.
Bir aracı doğrudan uag kaynak ağacına eklemek istiyorsanız [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md) belgesine bakın.

______________________________________________________________________

## İçindekiler

0. [Hızlı Başlangıç: İskelet Komutu](#0-hızlı-başlangıç-i̇skelet-komutu)
1. [Bir Aracın Temel Yapısı](#1-bir-aracın-temel-yapısı)
1. [Python Aracı Oluşturma](#2-python-aracı-oluşturma)
1. [Rust + Python Aracı Oluşturma](#3-rust--python-aracı-oluşturma)
1. [TOOL_SPEC Başvurusu](#4-tool_spec-başvurusu)
1. [Uluslararasılaştırma (i18n)](#5-uluslararasılaştırma-i18n)
1. [Test ve Hata Ayıklama](#6-test-ve-hata-ayıklama)
1. [Başvuru Örnekleri](#7-başvuru-örnekleri)

______________________________________________________________________

## 0. Hızlı Başlangıç: İskelet Komutu

Yeni bir araç oluşturmanın en kolay yolu, CLI komut isteminde **`:tools create`** komutunu kullanmaktır. Bu komut temel dosyaları otomatik olarak oluşturur.

### Kullanım

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argüman | Zorunlu | Açıklama |
|----------|----------|-------------|
| `<name>` | Evet | Araç adı (ör. `my_search`, `file_processor`) |
| `--lang` | Hayır | `python` (varsayılan) veya `rust` |
| `--description` | Hayır | Aracın kısa açıklaması |
| `--output-dir` | Hayır | Çıktı dizini (varsayılan: `UAGENT_EXTERNAL_TOOLS_DIRS` içindeki ilk yol veya geçerli dizin) |

### Örnekler

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Neler Oluşturulur

**Python (`--lang python`)**:

- `<name>_tool.py` — `TOOL_SPEC` ve `run_tool()` içeren araç uygulaması
- `<name>_tool.json` — i18n çeviri şablonu

Her iki dosya da kullanıma hazırdır. Bunları `UAGENT_EXTERNAL_TOOLS_DIRS` içindeki bir dizine yerleştirip aracıyı yeniden başlatın (veya `system_reload` çalıştırın).

**Rust (`--lang rust`)**:

- `<name>/` — `Cargo.toml`, `pyproject.toml`, `src/lib.rs` içeren Cargo proje dizini
- `<name>_tool.py` — Derlenmiş `.pyd` dosyasını yükleyen Python sarmalayıcısı

İskelet oluşturulduktan sonra derleyip yükleyin:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Ardından `<name>_tool.py` ile derlenmiş `.pyd` dosyasını `UAGENT_EXTERNAL_TOOLS_DIRS` içindeki bir dizine yerleştirip aracıyı yeniden başlatın.

______________________________________________________________________

## 1. Bir Aracın Temel Yapısı

Bir araç şu öğelerden oluşur:

| Öğe | Zorunlu | Açıklama |
|---------|----------|-------------|
| `TOOL_SPEC` | Evet | Aracın adını, açıklamasını ve parametrelerini tanımlayan sözlük |
| `run_tool(args)` | Evet | Araç çağrıldığında çalıştırılan işlev. `args` bir sözlüktür, dönüş değeri ise bir dizedir. |
| i18n JSON | Önerilir | Çeviri JSON dosyası (aynı temel ad, `<name>_tool.json`) |

### En Küçük Python Aracı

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

## 2. Python Aracı Oluşturma

### Adımlar

1. **`UAGENT_EXTERNAL_TOOLS_DIRS` ortam değişkenini ayarlayın** (henüz ayarlanmadıysa)

   Örnek:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Birden çok dizin `:` (Linux/macOS) veya `;` (Windows) ile ayrılabilir. Geriye dönük uyumluluk için tekil `UAGENT_EXTERNAL_TOOLS_DIR` de desteklenir.

1. **Bir Python dosyası oluşturun**

   Dosya adını serbestçe seçebilirsiniz, ancak `<name>_tool.py` biçimi önerilir (ör. `my_tool.py`).

1. **Zorunlu öğeleri uygulayın**

   - `TOOL_SPEC` sözlüğü
   - `run_tool(args)` işlevi
   - İsteğe bağlı olarak bir i18n JSON dosyası

1. **Aracıyı yeniden başlatın** (veya `system_reload` aracını çalıştırın)

### Tam Şablon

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

i18n ayrıntıları için [Bölüm 5](#5-uluslararasılaştırma-i18n) kısmına bakın.

______________________________________________________________________

## 3. Rust + Python Aracı Oluşturma

Rust ile uygulama, performansın kritik olduğu görevler (yoğun veri işleme, kriptografi, dosya işleme vb.) için idealdir.
uag önceden derlenmiş `.pyd` dosyalarını doğrudan yükleyebilir; bu nedenle **son kullanıcıların `pip install` çalıştırması gerekmez**.

### Araç Yapısı

Bir Rust aracı şu dosyalardan oluşur:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Dağıtım için `_tool.py` + `_tool.json` + `.pyd` dosyalarını `UAGENT_EXTERNAL_TOOLS_DIRS` içindeki bir dizine yerleştirin.

### Adımlar

#### Adım 1: Rust projesini oluşturun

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

#### Adım 2: Rust uygulaması (src/lib.rs)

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

**Önemli noktalar:**

- İşlevleri `#[pyfunction(name = "run_<name>")]` ile dışa açın
- Dönüş türü `PyResult<String>` olmalıdır
- `#[pymodule]` işlevinin adı crate adıyla (`my_rust_tools`) aynı olmalıdır

#### Adım 3: Derleyin

```bash
cd my_rust_tool
cargo build --release
```

Windows: `target/release/my_rust_tools.dll` dosyasının adını `my_rust_tools.pyd` olarak değiştirin
Linux: `target/release/libmy_rust_tools.so` dosyasının adını `my_rust_tools.so` olarak değiştirin
macOS: `target/release/libmy_rust_tools.dylib` dosyasının adını `my_rust_tools.so` olarak değiştirin

Veya maturin kullanarak:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Adım 4: Python sarmalayıcısını oluşturun

`UAGENT_EXTERNAL_TOOLS_DIRS` içindeki bir dizinde `my_rust_tool.py` dosyasını oluşturun:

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

**`load_rust_pyd()` arama sırası:**

1. Sarmalayıcının `.py` dosyasıyla aynı dizinde `<module_name>.pyd` (veya `.so`) dosyasını arar
1. Bulamazsa pip ile yüklenmiş modülü kullanır

#### Adım 5: Dağıtım

Yalnızca bu 3 dosya gereklidir. Son kullanıcıların `pip install` çalıştırması **gerekmez**.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Notlar

- **Yalnızca derleme sırasında:** Rust araç zinciri ve `maturin` gereklidir
  ```bash
  pip install maturin
  ```
- Rust crate adı (`[lib] name`, `Cargo.toml`), `load_rust_pyd()` işlevinin ilk argümanıyla aynı olmalıdır
- Aynı dizinde oldukları sürece sarmalayıcı ile `.pyd` dosyasının adları farklı olabilir

______________________________________________________________________

## 4. TOOL_SPEC Başvurusu

### Temel Yapı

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

### Özellikler

| Alan | Tür | Açıklama |
|-------|------|-------------|
| `type` | str | Her zaman `"function"` |
| `x_build` | str | Rust uygulaması için `"rust"` (Python için atlanır) |
| `tool_level` | int | 0=etkin, 1=koşullu (varsayılan), -1=devre dışı |
| `x_parallel_safe` | bool | Birbirinden bağımsız çağrıların aynı anda çalışıp çalışamayacağı |
| `function.name` | str | **Zorunlu**. Araç adı (küçük harfler + rakamlar + alt çizgi) |
| `function.description` | str | **Zorunlu**. Açıklama |
| `function.x_search_terms` | list[str] | i18n destekli arama anahtar sözcükleri (`_(...)` içine alın) |
| `function.x_search_terms_en` | list[str] | Sabit İngilizce arama anahtar sözcükleri |
| `function.parameters` | dict | Parametre tanımı (OpenAI function calling biçimi) |

______________________________________________________________________

## 5. Uluslararasılaştırma (i18n)

### Çeviri Mekanizması

`make_tool_translator(__file__)` çağrısı, çevirileri aynı dizindeki aynı temel ada sahip `.json` dosyasından yükler.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Çeviri Anahtarlarını Kullanma

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON Dosya Biçimi

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Araç JSON dosyası yalnızca İngilizce dışındaki çevirileri içerir. Python'daki `default=` değerleri esas İngilizce kaynaktır; `x_search_terms_en` ise sabit İngilizce arama anahtar sözcüklerini içerir. Desteklenen dil kodları için mevcut çeviri JSON dosyalarına bakın.

______________________________________________________________________

## 6. Test ve Hata Ayıklama

### Söz Dizimi Denetimi

```bash
python -m py_compile my_tool.py
```

### Aracın Yüklendiğini Doğrulama

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Hata Günlükleri

Araçlar yüklenirken oluşan hatalar stderr'e yazdırılır. Aracınız yüklenmezse uag başlangıç günlüklerini inceleyin.

______________________________________________________________________

## 7. Başvuru Örnekleri

### Python Aracı Örnekleri

- `date_calc_tool.py` (`src/uagent/tools/`) — Tarih hesaplama. Harici bir dizine kopyalayıp özelleştirin.
- `calculator_tool.py` (`src/uagent/tools/`) — Hesap makinesi.

### Rust Aracı Örnekleri

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID oluşturma
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Slug'a dönüştürme

`_tool.py` ve `.pyd` dosyalarını harici araç olarak kullanmak için `UAGENT_EXTERNAL_TOOLS_DIRS` içindeki bir dizine kopyalayın.

### Harici Araç Dizinlerini Ayarlama

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Birden çok dizin `:` (Linux/macOS) veya `;` (Windows) ile ayrılabilir. Geriye dönük uyumluluk için tekil `UAGENT_EXTERNAL_TOOLS_DIR` de desteklenir.
