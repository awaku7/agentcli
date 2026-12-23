# Työkalujen luontiopas

Tässä oppaassa kerrotaan, miten voit lisätä omia työkaluja uagiin **muuttamatta itse uagia**.
Jos haluat lisätä työkalun suoraan uagin lähdekoodipuuhun, katso [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Sisällysluettelo

0. [Pika-aloitus: pohjan luova komento](#0-pika-aloitus-pohjan-luova-komento)
1. [Työkalun perusrakenne](#1-työkalun-perusrakenne)
1. [Python-työkalun luominen](#2-python-työkalun-luominen)
1. [Rust + Python -työkalun luominen](#3-rust--python--työkalun-luominen)
1. [TOOL_SPEC-viite](#4-tool_spec-viite)
1. [Kansainvälistäminen (i18n)](#5-kansainvälistäminen-i18n)
1. [Testaus ja virheenkorjaus](#6-testaus-ja-virheenkorjaus)
1. [Esimerkkejä](#7-esimerkkejä)

______________________________________________________________________

## 0. Pika-aloitus: pohjan luova komento

Helpoin tapa luoda uusi työkalu on käyttää CLI-kehotteessa komentoa **`:tools create`**. Se luo pohjatiedostot automaattisesti.

### Käyttö

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argumentti | Pakollinen | Kuvaus |
|----------|----------|-------------|
| `<name>` | Kyllä | Työkalun nimi (esim. `my_search`, `file_processor`) |
| `--lang` | Ei | `python` (oletus) tai `rust` |
| `--description` | Ei | Työkalun lyhyt kuvaus |
| `--output-dir` | Ei | Tulostehakemisto (oletus: muuttujan `UAGENT_EXTERNAL_TOOLS_DIRS` ensimmäinen polku tai nykyinen hakemisto) |

### Esimerkkejä

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Mitä komento luo

**Python (`--lang python`)**:

- `<name>_tool.py` — Työkalun toteutus, joka sisältää osat `TOOL_SPEC` ja `run_tool()`
- `<name>_tool.json` — i18n-käännösten pohja

Molemmat tiedostot ovat käyttövalmiita. Sijoita ne muuttujassa `UAGENT_EXTERNAL_TOOLS_DIRS` määritettyyn hakemistoon ja käynnistä agentti uudelleen (tai suorita `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Cargo-projektin hakemisto, jossa ovat `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Python-kääre, joka lataa käännetyn `.pyd`-tiedoston

Kun pohja on luotu, käännä ja asenna:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Sijoita sitten `<name>_tool.py` ja käännetty `.pyd` muuttujassa `UAGENT_EXTERNAL_TOOLS_DIRS` määritettyyn hakemistoon ja käynnistä agentti uudelleen.

______________________________________________________________________

## 1. Työkalun perusrakenne

Työkalu koostuu seuraavista osista:

| Osa | Pakollinen | Kuvaus |
|---------|----------|-------------|
| `TOOL_SPEC` | Kyllä | Sanakirja, joka määrittää työkalun nimen, kuvauksen ja parametrit |
| `run_tool(args)` | Kyllä | Funktio, joka suoritetaan, kun työkalua kutsutaan. `args` on sanakirja ja paluuarvo on merkkijono. |
| i18n JSON | Suositeltu | Käännösten JSON-tiedosto (sama perusnimi, `<name>_tool.json`) |

### Mahdollisimman pieni Python-työkalu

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

## 2. Python-työkalun luominen

### Vaiheet

1. **Aseta ympäristömuuttuja `UAGENT_EXTERNAL_TOOLS_DIRS`** (jos sitä ei ole vielä asetettu)

   Esimerkki:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Useat hakemistot erotetaan merkillä `:` (Linux/macOS) tai `;` (Windows). Myös yksikkömuotoista muuttujaa `UAGENT_EXTERNAL_TOOLS_DIR` tuetaan taaksepäin yhteensopivuuden vuoksi.

1. **Luo Python-tiedosto**

   Tiedoston nimen voi valita vapaasti, mutta muoto `<name>_tool.py` on suositeltava (esim. `my_tool.py`).

1. **Toteuta pakolliset osat**

   - Sanakirja `TOOL_SPEC`
   - Funktio `run_tool(args)`
   - Valinnaisesti i18n:n JSON-tiedosto

1. **Käynnistä agentti uudelleen** (tai suorita työkalu `system_reload`)

### Täydellinen pohja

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

Lisätietoja i18n:stä on [osiossa 5](#5-kansainvälistäminen-i18n).

______________________________________________________________________

## 3. Rust + Python -työkalun luominen

Rust-toteutus sopii erinomaisesti suorituskykyä vaativiin tehtäviin (raskas tietojenkäsittely, salaus, tiedostojen käsittely jne.).
uag voi ladata valmiiksi käännettyjä `.pyd`-tiedostoja suoraan, joten **loppukäyttäjät eivät tarvitse komentoa `pip install`**.

### Työkalun rakenne

Rust-työkalu koostuu seuraavista tiedostoista:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Sijoita jakelua varten tiedostot `_tool.py` + `_tool.json` + `.pyd` muuttujassa `UAGENT_EXTERNAL_TOOLS_DIRS` määritettyyn hakemistoon.

### Vaiheet

#### Vaihe 1: Luo Rust-projekti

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

#### Vaihe 2: Rust-toteutus (src/lib.rs)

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

**Tärkeää:**

- Julkaise funktiot määritteellä `#[pyfunction(name = "run_<name>")]`
- Paluutyyppi on `PyResult<String>`
- `#[pymodule]`-funktion nimen on vastattava craten nimeä (`my_rust_tools`)

#### Vaihe 3: Käännä

```bash
cd my_rust_tool
cargo build --release
```

Windows: nimeä `target/release/my_rust_tools.dll` uudelleen nimelle `my_rust_tools.pyd`
Linux: nimeä `target/release/libmy_rust_tools.so` uudelleen nimelle `my_rust_tools.so`
macOS: nimeä `target/release/libmy_rust_tools.dylib` uudelleen nimelle `my_rust_tools.so`

Tai maturinin avulla:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Vaihe 4: Luo Python-kääre

Luo `my_rust_tool.py` muuttujassa `UAGENT_EXTERNAL_TOOLS_DIRS` määritettyyn hakemistoon:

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

**Funktion `load_rust_pyd()` hakujärjestys:**

1. Etsii tiedostoa `<module_name>.pyd` (tai `.so`) samasta hakemistosta kuin kääreen `.py`-tiedosto
1. Käyttää muussa tapauksessa pipillä asennettua moduulia

#### Vaihe 5: Jakelu

Vain nämä 3 tiedostoa tarvitaan. Loppukäyttäjät **eivät** tarvitse komentoa `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Huomautuksia

- **Vain käännettäessä:** tarvitaan Rust-työkaluketju ja `maturin`
  ```bash
  pip install maturin
  ```
- Rust-craten nimen (`[lib] name`, `Cargo.toml`) on vastattava funktion `load_rust_pyd()` ensimmäistä argumenttia
- Kääreen ja `.pyd`-tiedoston nimet voivat poiketa toisistaan, kunhan tiedostot ovat samassa hakemistossa

______________________________________________________________________

## 4. TOOL_SPEC-viite

### Perusrakenne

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

### Ominaisuudet

| Kenttä | Tyyppi | Kuvaus |
|-------|------|-------------|
| `type` | str | Aina `"function"` |
| `x_build` | str | `"rust"` Rust-toteutuksessa (jätetään pois Pythonissa) |
| `tool_level` | int | 0=käytössä, 1=ehdollinen (oletus), -1=pois käytöstä |
| `x_parallel_safe` | bool | Saako toisistaan riippumattomia kutsuja suorittaa samanaikaisesti |
| `function.name` | str | **Pakollinen**. Työkalun nimi (pienet kirjaimet + numerot + alaviiva) |
| `function.description` | str | **Pakollinen**. Kuvaus |
| `function.x_search_terms` | list[str] | i18n:ää tukevat hakusanat (ympäröi muodolla `_(...)`) |
| `function.x_search_terms_en` | list[str] | Kiinteät englanninkieliset hakusanat |
| `function.parameters` | dict | Parametrien määrittely (OpenAI:n function calling -muoto) |

______________________________________________________________________

## 5. Kansainvälistäminen (i18n)

### Käännösten toiminta

Kutsu `make_tool_translator(__file__)` lataa käännökset samassa hakemistossa olevasta `.json`-tiedostosta, jolla on sama perusnimi.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Käännösavainten käyttö

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### JSON-tiedoston muoto

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Työkalun JSON sisältää vain muut kuin englanninkieliset käännökset. Pythonin `default=`-arvot ovat ensisijainen englanninkielinen lähde, ja `x_search_terms_en` sisältää kiinteät englanninkieliset hakusanat. Tuetut kielikoodit näet olemassa olevista käännösten JSON-tiedostoista.

______________________________________________________________________

## 6. Testaus ja virheenkorjaus

### Syntaksin tarkistus

```bash
python -m py_compile my_tool.py
```

### Työkalun latautumisen varmistaminen

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Virhelokit

Työkalujen latauksen aikana tapahtuneet virheet tulostetaan stderriin. Jos työkalusi ei lataudu, tarkista uagin käynnistyslokit.

______________________________________________________________________

## 7. Esimerkkejä

### Esimerkkejä Python-työkaluista

- `date_calc_tool.py` (`src/uagent/tools/`) — Päivämäärälaskenta. Kopioi ulkoiseen hakemistoon ja muokkaa.
- `calculator_tool.py` (`src/uagent/tools/`) — Laskin.

### Esimerkkejä Rust-työkaluista

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — UUID:n luonti
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Muunto slugiksi

Kopioi `_tool.py`- ja `.pyd`-tiedostot muuttujassa `UAGENT_EXTERNAL_TOOLS_DIRS` määritettyyn hakemistoon, niin voit käyttää niitä ulkoisina työkaluina.

### Ulkoisten työkalujen hakemistojen määrittäminen

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Useat hakemistot erotetaan merkillä `:` (Linux/macOS) tai `;` (Windows). Myös yksikkömuotoista muuttujaa `UAGENT_EXTERNAL_TOOLS_DIR` tuetaan taaksepäin yhteensopivuuden vuoksi.
