from __future__ import annotations

import shutil
import sys as _sys
from pathlib import Path
from typing import Iterable

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "src" / "uagent" / "tools"
TEST_TMP_ROOT = REPO_ROOT / "tests" / "_tmp"


@pytest.fixture(autouse=True)
def isolate_uagent_state(monkeypatch, tmp_path):
    """Keep tests isolated and pin legacy Web tests to explicit local identity."""
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / ".uag-state"))
    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")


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


OTEL_WATCH_HISTORY = []


def _spankind_ids():
    ids = {}
    api = _sys.modules.get("opentelemetry.trace")
    if api is not None:
        ids["api"] = id(getattr(api, "SpanKind", None))
    enc = _sys.modules.get(
        "opentelemetry.exporter.otlp.proto.common._internal.trace_encoder"
    )
    if enc is not None:
        kind_map = getattr(enc, "_SPAN_KIND_MAP", None)
        if kind_map:
            ids["encoder"] = id(type(next(iter(kind_map))))
    sdk = _sys.modules.get("opentelemetry.sdk.trace")
    if sdk is not None:
        ids["sdk"] = id(getattr(sdk, "SpanKind", None))
    return ids


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    before = _spankind_ids()
    result = yield
    after = _spankind_ids()
    if before != after:
        OTEL_WATCH_HISTORY.append((item.nodeid, before, after))
    return result


@pytest.fixture()
def repo_tmp_path(request: pytest.FixtureRequest) -> Path:
    """Temporary directory under repo workdir.

    Many tools enforce "path must be under workdir". pytest's built-in tmp_path
    points to OS temp (outside repo), so we create a per-test dir under tests/_tmp.
    """

    TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    safe_name = request.node.name.replace("/", "_").replace("\\", "_")
    p = TEST_TMP_ROOT / safe_name

    if p.exists():
        shutil.rmtree(p)
    p.mkdir(parents=True, exist_ok=False)

    yield p

    # Best-effort cleanup
    try:
        shutil.rmtree(p)
    except OSError:
        pass
