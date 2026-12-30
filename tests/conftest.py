from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path
from typing import Iterable

import pytest

from tests.recorded_rounds import recorded  # noqa: F401  (a fixture)

# Tests that assert default user-facing strings should not inherit the host's
# system locale. Individual locale tests can still override this explicitly.
os.environ.setdefault("UAGENT_LANG", "en")

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "src" / "uagent" / "tools"
TEST_TMP_ROOT = REPO_ROOT / "tests" / "_tmp"


@pytest.fixture(autouse=True)
def isolate_uagent_state(monkeypatch, tmp_path):
    """Keep tests isolated and pin legacy Web tests to explicit local identity."""
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / ".uag-state"))
    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")
    # The startup skill catalog lists the developer's own ~/.agents/skills,
    # ~/.uag/skills, ... skills; keep initial messages independent of them.
    # Catalog tests turn it back on.
    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "0")
    # Attaching a store starts a background thread that may install a language
    # analyzer. Its tests call the work directly.
    from uagent.runtime.session_store import SessionStore

    monkeypatch.setattr(SessionStore, "kick_keyword_refresh", lambda self: None)


def iter_tool_module_paths() -> Iterable[Path]:
    # Only python files directly under tools/ (not subpackages)
    for p in sorted(TOOLS_DIR.glob("*.py")):
        if p.name == "__init__.py":
            continue
        yield p


def module_name_from_path(p: Path) -> str:
    # src layout
    return f"uagent.tools.{p.stem}"


@pytest.fixture(scope="session")
def tool_modules() -> list[object]:
    import importlib

    mods: list[object] = []
    for p in iter_tool_module_paths():
        modname = module_name_from_path(p)
        mods.append(importlib.import_module(modname))
    return mods


@pytest.fixture(scope="session")
def tool_modules_with_spec(tool_modules: list[object]) -> list[object]:
    return [m for m in tool_modules if isinstance(getattr(m, "TOOL_SPEC", None), dict)]


@pytest.fixture()
def repo_tmp_path(request: pytest.FixtureRequest) -> Path:
    """Temporary directory under repo workdir.

    Many tools enforce "path must be under workdir". pytest's built-in tmp_path
    points to OS temp (outside repo), so we create a per-test dir under tests/_tmp.
    """

    TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    nodeid = request.node.nodeid
    worker_id = getattr(request.config, "workerinput", {}).get("workerid", "master")
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", nodeid)[:80]
    node_hash = hashlib.sha256(nodeid.encode("utf-8")).hexdigest()[:12]
    p = TEST_TMP_ROOT / worker_id / f"{safe_name}-{node_hash}"

    if p.exists():
        shutil.rmtree(p)
    p.mkdir(parents=True, exist_ok=False)

    yield p

    # Best-effort cleanup
    try:
        shutil.rmtree(p)
    except OSError:
        pass
