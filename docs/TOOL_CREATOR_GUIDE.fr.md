# Guide de création d'outils

Ce guide explique comment ajouter vos propres outils à uag **sans modifier uag lui-même**.
Pour ajouter un outil directement dans l'arborescence des sources d'uag, consultez [DEVELOP_TOOL.md](../src/uagent/docs/DEVELOP_TOOL.md).

______________________________________________________________________

## Table des matières

0. [Démarrage rapide : la commande de génération](#0-démarrage-rapide--la-commande-de-génération)
1. [Structure de base d'un outil](#1-structure-de-base-dun-outil)
1. [Créer un outil Python](#2-créer-un-outil-python)
1. [Créer un outil Rust + Python](#3-créer-un-outil-rust--python)
1. [Référence de TOOL_SPEC](#4-référence-de-tool_spec)
1. [Internationalisation (i18n)](#5-internationalisation-i18n)
1. [Tests et débogage](#6-tests-et-débogage)
1. [Exemples de référence](#7-exemples-de-référence)

______________________________________________________________________

## 0. Démarrage rapide : la commande de génération

Le moyen le plus simple de créer un outil est d'utiliser la commande **`:tools create`** à l'invite de la CLI. Elle génère automatiquement les fichiers de base.

### Utilisation

```
:tools create <name> --lang python|rust [--description '...'] [--output-dir <dir>]
```

| Argument | Obligatoire | Description |
|----------|----------|-------------|
| `<name>` | Oui | Nom de l'outil (par ex. `my_search`, `file_processor`) |
| `--lang` | Non | `python` (par défaut) ou `rust` |
| `--description` | Non | Brève description de l'outil |
| `--output-dir` | Non | Répertoire de sortie (par défaut : le premier chemin de `UAGENT_EXTERNAL_TOOLS_DIRS`, ou le répertoire courant) |

### Exemples

```text
# Python tool
:tools create my_search --lang python --description "Custom search tool"

# Rust tool
:tools create heavy_processor --lang rust --description "Heavy data processor"
```

### Fichiers générés

**Python (`--lang python`)**:

- `<name>_tool.py` — Implémentation de l'outil avec `TOOL_SPEC` et `run_tool()`
- `<name>_tool.json` — Modèle de traduction i18n

Les deux fichiers sont prêts à l'emploi. Placez-les dans un répertoire de `UAGENT_EXTERNAL_TOOLS_DIRS` et redémarrez l'agent (ou exécutez `system_reload`).

**Rust (`--lang rust`)**:

- `<name>/` — Répertoire du projet Cargo avec `Cargo.toml`, `pyproject.toml`, `src/lib.rs`
- `<name>_tool.py` — Wrapper Python qui charge le fichier `.pyd` compilé

Une fois la structure générée, compilez et installez :

```bash
cd <name>
maturin build --release
pip install target/wheels/*.whl
```

Placez ensuite `<name>_tool.py` et le fichier `.pyd` compilé dans un répertoire de `UAGENT_EXTERNAL_TOOLS_DIRS`, puis redémarrez l'agent.

______________________________________________________________________

## 1. Structure de base d'un outil

Un outil se compose des éléments suivants :

| Élément | Obligatoire | Description |
|---------|----------|-------------|
| `TOOL_SPEC` | Oui | Dictionnaire définissant le nom, la description et les paramètres de l'outil |
| `run_tool(args)` | Oui | Fonction exécutée lorsque l'outil est appelé. `args` est un dictionnaire et la valeur renvoyée est une chaîne. |
| i18n JSON | Recommandé | Fichier JSON de traduction (même nom de base, `<name>_tool.json`) |

### Outil Python minimal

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

## 2. Créer un outil Python

### Étapes

1. **Définissez la variable d'environnement `UAGENT_EXTERNAL_TOOLS_DIRS`** (si ce n'est pas déjà fait)

   Exemple :

   ```bash
   # Linux/macOS
   export UAGENT_EXTERNAL_TOOLS_DIRS=~/.uag/my_tools
   # Windows (cmd)
   set UAGENT_EXTERNAL_TOOLS_DIRS=%USERPROFILE%\.uag\my_tools
   ```

   Plusieurs répertoires peuvent être séparés par `:` (Linux/macOS) ou `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (au singulier) est également pris en charge pour la rétrocompatibilité.

1. **Créez un fichier Python**

   Le nom du fichier est libre, mais la forme `<name>_tool.py` est recommandée (par ex. `my_tool.py`).

1. **Implémentez les éléments obligatoires**

   - Le dictionnaire `TOOL_SPEC`
   - La fonction `run_tool(args)`
   - Éventuellement, un fichier JSON i18n

1. **Redémarrez l'agent** (ou exécutez l'outil `system_reload`)

### Modèle complet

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

Consultez la [section 5](#5-internationalisation-i18n) pour plus de détails sur l'i18n.

______________________________________________________________________

## 3. Créer un outil Rust + Python

Une implémentation en Rust est idéale pour les tâches exigeantes en performances (traitement intensif de données, cryptographie, traitement de fichiers, etc.).
uag peut charger directement des fichiers `.pyd` précompilés ; **les utilisateurs finaux n'ont donc pas besoin de `pip install`**.

### Structure de l'outil

Un outil Rust se compose des fichiers suivants :

```
my_rust_tool/
├── Cargo.toml          # Rust project definition
├── pyproject.toml      # maturin build definition (build-time only)
├── src/
│   └── lib.rs          # Rust implementation
└── my_rust_tool.pyd    # Build artifact (ship with distribution)
```

Pour la distribution, placez les fichiers `_tool.py` + `_tool.json` + `.pyd` dans un répertoire de `UAGENT_EXTERNAL_TOOLS_DIRS`.

### Étapes

#### Étape 1: Créer le projet Rust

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

#### Étape 2: Implémentation en Rust (src/lib.rs)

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

**Points clés :**

- Exposez les fonctions avec `#[pyfunction(name = "run_<name>")]`
- Le type de retour est `PyResult<String>`
- Le nom de la fonction `#[pymodule]` doit correspondre au nom du crate (`my_rust_tools`)

#### Étape 3: Compiler

```bash
cd my_rust_tool
cargo build --release
```

Windows: renommez `target/release/my_rust_tools.dll` en `my_rust_tools.pyd`
Linux: renommez `target/release/libmy_rust_tools.so` en `my_rust_tools.so`
macOS: renommez `target/release/libmy_rust_tools.dylib` en `my_rust_tools.so`

Ou avec maturin :

```bash
pip install maturin     # build-time only
maturin build --release
# Extract .pyd/.so from target/wheels/*.whl
```

#### Étape 4: Créer le wrapper Python

Créez `my_rust_tool.py` dans un répertoire de `UAGENT_EXTERNAL_TOOLS_DIRS` :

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

**Ordre de recherche de `load_rust_pyd()` :**

1. Recherche `<module_name>.pyd` (ou `.so`) dans le même répertoire que le fichier `.py` du wrapper
1. À défaut, utilise un module installé avec pip

#### Étape 5: Distribution

Seuls ces 3 fichiers sont nécessaires. Les utilisateurs finaux n'ont **pas** besoin de `pip install`.

```
my_rust_tool.py         # Python wrapper (TOOL_SPEC + run_tool)
my_rust_tool.json       # i18n translations (optional)
my_rust_tools.pyd       # Pre-built native binary
```

### Remarques

- **À la compilation uniquement :** la chaîne d'outils Rust et `maturin` sont nécessaires
  ```bash
  pip install maturin
  ```
- Le nom du crate Rust (`[lib] name`, `Cargo.toml`) doit correspondre au premier argument de `load_rust_pyd()`
- Les noms du wrapper et du fichier `.pyd` peuvent être différents, à condition que les deux fichiers se trouvent dans le même répertoire

______________________________________________________________________

## 4. Référence de TOOL_SPEC

### Structure de base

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

### Propriétés

| Champ | Type | Description |
|-------|------|-------------|
| `type` | str | Toujours `"function"` |
| `x_build` | str | `"rust"` pour une implémentation en Rust (à omettre pour Python) |
| `tool_level` | int | 0=activé, 1=conditionnel (par défaut), -1=désactivé |
| `x_parallel_safe` | bool | Indique si des appels indépendants peuvent s'exécuter simultanément |
| `function.name` | str | **Obligatoire**. Nom de l'outil (minuscules + chiffres + tiret bas) |
| `function.description` | str | **Obligatoire**. Description |
| `function.x_search_terms` | list[str] | Mots-clés de recherche compatibles i18n (à entourer de `_(...)`) |
| `function.x_search_terms_en` | list[str] | Mots-clés de recherche fixes en anglais |
| `function.parameters` | dict | Définition des paramètres (format function calling d'OpenAI) |

______________________________________________________________________

## 5. Internationalisation (i18n)

### Mécanisme de traduction

L'appel de `make_tool_translator(__file__)` charge les traductions depuis un fichier `.json` portant le même nom de base dans le même répertoire.

```python
from uagent.tools.i18n_helper import make_tool_translator
_ = make_tool_translator(__file__)
```

### Utiliser les clés de traduction

```python
description = _(
    "tool.description",                          # Key name
    default="Default English text",              # Fallback value
)
```

### Format du fichier JSON

```json
{
    "ja": {
        "tool.description": "日本語の説明文",
        "param.input": "入力テキスト"
    }
}
```

Le JSON d'un outil contient uniquement les traductions dans d'autres langues que l'anglais. Les valeurs `default=` en Python sont la source anglaise de référence, et `x_search_terms_en` contient des mots-clés de recherche fixes en anglais. Consultez les fichiers JSON de traduction existants pour connaître les codes de langue pris en charge.

______________________________________________________________________

## 6. Tests et débogage

### Vérification de la syntaxe

```bash
python -m py_compile my_tool.py
```

### Vérifier le chargement de l'outil

```python
from uagent.tools import _RUNNERS, reload_plugins
reload_plugins()

if "my_tool" in _RUNNERS:
    result = _RUNNERS["my_tool"]({"input": "test"})
    print(result)
```

### Journaux d'erreurs

Les erreurs survenues lors du chargement des outils sont affichées sur stderr. Si votre outil n'est pas chargé, consultez les journaux de démarrage d'uag.

______________________________________________________________________

## 7. Exemples de référence

### Exemples d'outils Python

- `date_calc_tool.py` (`src/uagent/tools/`) — Calcul de dates. À copier dans un répertoire externe et à personnaliser.
- `calculator_tool.py` (`src/uagent/tools/`) — Calculatrice.

### Exemples d'outils Rust

- `rust_uuid_gen_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Génération d'UUID
- `rust_slugify_tool.py` + `uag_tools_rust.pyd` (`src/uagent/tools_rust/`) — Conversion en slug

Copiez les fichiers `_tool.py` et `.pyd` dans un répertoire de `UAGENT_EXTERNAL_TOOLS_DIRS` pour les utiliser comme outils externes.

### Configurer les répertoires d'outils externes

```bash
# Linux/macOS
export UAGENT_EXTERNAL_TOOLS_DIRS=/path/to/my/tools:/path/to/other/tools

# Windows (cmd)
set UAGENT_EXTERNAL_TOOLS_DIRS=C:\path\to\my\tools;C:\path\to\other\tools

# Windows (PowerShell)
$env:UAGENT_EXTERNAL_TOOLS_DIRS = "C:\path\to\my\tools;C:\path\to\other\tools"
```

Plusieurs répertoires peuvent être séparés par `:` (Linux/macOS) ou `;` (Windows). `UAGENT_EXTERNAL_TOOLS_DIR` (au singulier) est également pris en charge pour la rétrocompatibilité.
