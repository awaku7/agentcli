# Οδηγός δημιουργίας εργαλείων

Αυτός ο οδηγός εξηγεί πώς να προσθέσετε τα δικά σας εργαλεία στο uag **χωρίς να τροποποιήσετε το ίδιο το uag**.
Αν θέλετε να προσθέσετε ένα εργαλείο απευθείας στο δέντρο πηγαίου κώδικα του uag, δείτε το [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Πίνακας περιεχομένων

0. [Γρήγορη έναρξη: εντολή δημιουργίας σκελετού](#0-γρήγορη-έναρξη-εντολή-δημιουργίας-σκελετού)
1. [Βασική δομή εργαλείου](#1-βασική-δομή-εργαλείου)
1. [Δημιουργία εργαλείου Python](#2-δημιουργία-εργαλείου-python)
1. [Δημιουργία εργαλείου Rust + Python](#3-δημιουργία-εργαλείου-rust--python)
1. [Αναφορά TOOL_SPEC](#4-αναφορά-tool_spec)
1. [Διεθνοποίηση (i18n)](#5-διεθνοποίηση-i18n)
1. [Δοκιμές και αποσφαλμάτωση](#6-δοκιμές-και-αποσφαλμάτωση)
1. [Παραδείγματα αναφοράς](#7-παραδείγματα-αναφοράς)

______________________________________________________________________

## 0. Γρήγορη έναρξη: εντολή δημιουργίας σκελετού

Ο ευκολότερος τρόπος για να δημιουργήσετε ένα νέο εργαλείο είναι η εντολή **`:tools create`** στη γραμμή εντολών του CLI. Δημιουργεί αυτόματα τα βασικά αρχεία.

### Χρήση

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Όρισμα | Υποχρεωτικό | Περιγραφή |
|----------|----------|-------------|
| `<name>` | Ναι | Όνομα του εργαλείου (π.χ. `my_search`, `file_processor`) |
| `--lang` | Όχι | `python` (προεπιλογή) ή `rust` |
| `--description` | Όχι | Σύντομη περιγραφή του εργαλείου |
| `--output-dir` | Όχι | Κατάλογος εξόδου (προεπιλογή: η πρώτη διαδρομή στη `UAGENT_EXTERNAL_TOOLS_DIRS` ή ο τρέχων κατάλογος) |

### Παραδείγματα

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Τι δημιουργείται

**Python (`--lang python`)**:

- `<name>_tool.py` — Υλοποίηση του εργαλείου με `TOOL_SPEC` και `run_tool()`
- `<name>_tool.json` — Πρότυπο μεταφράσεων i18n

Και τα δύο αρχεία είναι έτοιμα για χρήση. Τοποθετήστε τα σε έναν κατάλογο της `UAGENT_EXTERNAL_TOOLS_DIRS` και επανεκκινήστε τον πράκτορα (ή εκτελέστε το `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Κατάλογος έργου Cargo με `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Περιτύλιγμα Python που φορτώνει το μεταγλωττισμένο `.pyd`

Μετά τη δημιουργία του σκελετού, κάντε μεταγλώττιση και εγκατάσταση:

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Στη συνέχεια, τοποθετήστε το `<name>_tool.py` και το μεταγλωττισμένο `.pyd` σε έναν κατάλογο της `UAGENT_EXTERNAL_TOOLS_DIRS` και επανεκκινήστε τον πράκτορα.

______________________________________________________________________

## 1. Βασική δομή εργαλείου

Ένα εργαλείο αποτελείται από τα εξής στοιχεία:

| Στοιχείο | Υποχρεωτικό | Περιγραφή |
|---------|----------|-------------|
| `TOOL_SPEC` | Ναι | Λεξικό που ορίζει το όνομα, την περιγραφή και τις παραμέτρους του εργαλείου |
| `run_tool(args)` | Ναι | Συνάρτηση που εκτελείται όταν καλείται το εργαλείο. Το `args` είναι λεξικό και η τιμή επιστροφής είναι συμβολοσειρά. |
| i18n JSON | Συνιστάται | Αρχείο JSON μεταφράσεων (ίδιο βασικό όνομα, `<name>_tool.json`) |

### Ελάχιστο εργαλείο Python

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

## 2. Δημιουργία εργαλείου Python

### Βήματα

1. **Ορίστε τη μεταβλητή περιβάλλοντος `UAGENT_EXTERNAL_TOOLS_DIRS`** (αν δεν έχει ήδη οριστεί)

   Παράδειγμα:

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Πολλοί κατάλογοι διαχωρίζονται με `:` (Linux/macOS) ή `;` (Windows). Για συμβατότητα με παλαιότερες εκδόσεις υποστηρίζεται και η `UAGENT_EXTERNAL_TOOLS_DIR` (στον ενικό).

1. **Δημιουργήστε ένα αρχείο Python**

   Το όνομα του αρχείου είναι ελεύθερο, αλλά συνιστάται η μορφή `<name>_tool.py` (π.χ. `my_tool.py`).

1. **Υλοποιήστε τα υποχρεωτικά στοιχεία**

   - Το λεξικό `TOOL_SPEC`
   - Η συνάρτηση `run_tool(args)`
   - Προαιρετικά, ένα αρχείο JSON για i18n

1. **Επανεκκινήστε τον πράκτορα** (ή εκτελέστε το εργαλείο `system_reload`)

### Πλήρες πρότυπο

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

Για λεπτομέρειες σχετικά με το i18n, δείτε την [ενότητα 5](#5-διεθνοποίηση-i18n).

______________________________________________________________________

## 3. Δημιουργία εργαλείου Rust + Python

Η υλοποίηση σε Rust είναι ιδανική για εργασίες όπου η απόδοση είναι κρίσιμη (απαιτητική επεξεργασία δεδομένων, κρυπτογραφία, επεξεργασία αρχείων κ.λπ.).
Το uag μπορεί να φορτώσει απευθείας προμεταγλωττισμένα αρχεία `.pyd`, επομένως **οι τελικοί χρήστες δεν χρειάζονται `pip install`**.

### Δομή του εργαλείου

Ένα εργαλείο Rust αποτελείται από τα εξής αρχεία:

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Για διανομή, τοποθετήστε τα αρχεία `_tool.py` + `_tool.json` + `.pyd` σε έναν κατάλογο της `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Βήματα

#### Βήμα 1: Δημιουργία του έργου Rust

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

#### Βήμα 2: Υλοποίηση σε Rust (src/lib.rs)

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

**Βασικά σημεία:**

- Διαθέστε τις συναρτήσεις με `#[pyfunction(name = "run_<name>")]`
- Ο τύπος επιστροφής είναι `PyResult<String>`
- Το όνομα της συνάρτησης `#[pymodule]` πρέπει να ταιριάζει με το όνομα του crate (`my_rust_tools`)

#### Βήμα 3: Μεταγλώττιση

```bash
cd my_rust_tool
cargo build --release
```

Windows: μετονομάστε το `target/release/my_rust_tools.dll` σε `my_rust_tools.pyd`
Linux: μετονομάστε το `target/release/libmy_rust_tools.so` σε `my_rust_tools.so`
macOS: μετονομάστε το `target/release/libmy_rust_tools.dylib` σε `my_rust_tools.so`

Ή με το maturin:

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Βήμα 4: Δημιουργία του περιτυλίγματος Python

Δημιουργήστε το `my_rust_tool.py` σε έναν κατάλογο της `UAGENT_EXTERNAL_TOOLS_DIRS`:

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

**Σειρά αναζήτησης της `load_rust_pyd()`:**

1. Αναζητά το `<module_name>.pyd` (ή `.so`) στον ίδιο κατάλογο με το `.py` του περιτυλίγματος
1. Διαφορετικά, χρησιμοποιεί μια μονάδα εγκατεστημένη με το pip

#### Βήμα 5: Διανομή

Χρειάζονται μόνο αυτά τα 3 αρχεία. Οι τελικοί χρήστες **δεν** χρειάζονται κανένα `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Σημειώσεις

- **Μόνο κατά τη μεταγλώττιση:** απαιτούνται τα εργαλεία της Rust και το `maturin`
  ```bash
  pip install maturin
  ```
- Το όνομα του crate της Rust (`[lib] name`, `Cargo.toml`) πρέπει να ταιριάζει με το πρώτο όρισμα της `load_rust_pyd()`
- Τα ονόματα του περιτυλίγματος και του αρχείου `.pyd` μπορεί να διαφέρουν, αρκεί τα δύο αρχεία να βρίσκονται στον ίδιο κατάλογο

______________________________________________________________________

## 4. Αναφορά TOOL_SPEC

### Βασική δομή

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

### Ιδιότητες

| Πεδίο | Τύπος | Περιγραφή |
|-------|------|-------------|
| `type` | str | Πάντα `"function"` |
| `x_build` | str | `"rust"` για υλοποίηση σε Rust (παραλείπεται για Python) |
| `tool_level` | int | 0=ενεργό, 1=υπό όρους (προεπιλογή), -1=ανενεργό |
| `x_parallel_safe` | bool | Αν επιτρέπεται να εκτελούνται ταυτόχρονα ανεξάρτητες κλήσεις |
| `function.name` | str | **Υποχρεωτικό**. Όνομα του εργαλείου (πεζά γράμματα + ψηφία + κάτω παύλα) |
| `function.description` | str | **Υποχρεωτικό**. Περιγραφή |
| `function.x_search_terms` | list[str] | Λέξεις-κλειδιά αναζήτησης με υποστήριξη i18n (περικλείστε τες σε `_(...)`) |
| `function.x_search_terms_en` | list[str] | Σταθερές αγγλικές λέξεις-κλειδιά αναζήτησης |
| `function.parameters` | dict | Ορισμός παραμέτρων (μορφή function calling της OpenAI) |

______________________________________________________________________

## 5. Διεθνοποίηση (i18n)

### Μηχανισμός μετάφρασης

Η κλήση `make_tool_translator(__file__)` φορτώνει τις μεταφράσεις από ένα αρχείο `.json` με το ίδιο βασικό όνομα στον ίδιο κατάλογο.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Χρήση κλειδιών μετάφρασης

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Μορφή αρχείου JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Το JSON του εργαλείου περιέχει μόνο μεταφράσεις σε γλώσσες εκτός των αγγλικών. Οι τιμές `default=` στην Python είναι η επίσημη αγγλική πηγή, και το `x_search_terms_en` περιέχει σταθερές αγγλικές λέξεις-κλειδιά αναζήτησης. Για τους υποστηριζόμενους κωδικούς γλωσσών, δείτε τα υπάρχοντα αρχεία JSON μεταφράσεων.

______________________________________________________________________

## 6. Δοκιμές και αποσφαλμάτωση

### Έλεγχος σύνταξης

```bash
python -m py_compile my_tool.py
```

### Επαλήθευση φόρτωσης του εργαλείου

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Αρχεία καταγραφής σφαλμάτων

Τα σφάλματα κατά τη φόρτωση εργαλείων εμφανίζονται στο stderr. Αν το εργαλείο σας δεν φορτώνεται, ελέγξτε τα αρχεία καταγραφής εκκίνησης του uag.

______________________________________________________________________

## 7. Παραδείγματα αναφοράς

### Παραδείγματα εργαλείων Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Υπολογισμός ημερομηνιών. Αντιγράψτε το σε εξωτερικό κατάλογο και προσαρμόστε το.
- `calculator_tool.py` (`src/uagent/tools/`) — Αριθμομηχανή.

### Παραδείγματα εργαλείων Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Δημιουργία UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Μετατροπή σε slug

Αντιγράψτε τα αρχεία `_tool.py` και `.pyd` σε έναν κατάλογο της `UAGENT_EXTERNAL_TOOLS_DIRS` για να τα χρησιμοποιήσετε ως εξωτερικά εργαλεία.

### Ρύθμιση καταλόγων εξωτερικών εργαλείων

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Πολλοί κατάλογοι διαχωρίζονται με `:` (Linux/macOS) ή `;` (Windows). Για συμβατότητα με παλαιότερες εκδόσεις υποστηρίζεται και η `UAGENT_EXTERNAL_TOOLS_DIR` (στον ενικό).
