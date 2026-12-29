"""Starting uag does not install packages that nothing asked for, nor keep
repeating an install that fails."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from uagent import _pip_auto

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
HOUR = 60 * 60


@pytest.fixture
def pip(monkeypatch, tmp_path):
    """A package that cannot be installed; returns (calls, clock)."""
    calls: list[list[str]] = []
    clock = {"now": 1_000_000.0}
    monkeypatch.setenv("UAGENT_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("UAGENT_AUTO_INSTALL", "allow")
    monkeypatch.setattr(_pip_auto.time, "time", lambda: clock["now"])

    def run(argv, *, timeout):
        calls.append(argv)
        return 1, "no network"

    monkeypatch.setattr(_pip_auto, "_run_captured", run)
    monkeypatch.setattr(
        _pip_auto, "_ALLOWED_PACKAGES", _pip_auto._ALLOWED_PACKAGES | {"uag-absent"}
    )
    return calls, clock


def _install(**kwargs) -> bool:
    return _pip_auto.install_with_status("uag-absent", "uag_absent_module", **kwargs)


def test_a_failed_background_install_waits_before_the_next_attempt(pip) -> None:
    calls, clock = pip
    assert not _install(background=True)
    tried = len(calls)
    assert tried > 0

    assert not _install(background=True)
    assert len(calls) == tried

    clock["now"] += HOUR + 1
    assert not _install(background=True)
    assert len(calls) == 2 * tried

    # The second failure doubles the wait.
    clock["now"] += HOUR + 1
    assert not _install(background=True)
    assert len(calls) == 2 * tried
    clock["now"] += HOUR
    assert not _install(background=True)
    assert len(calls) == 3 * tried


def test_the_wait_never_exceeds_a_day(pip) -> None:
    calls, clock = pip
    for _attempt in range(12):
        before = len(calls)
        assert not _install(background=True)
        assert len(calls) > before
        clock["now"] += 24 * HOUR + 1


def test_an_install_the_user_needs_now_is_always_tried(pip) -> None:
    calls, _clock = pip
    assert not _install(background=True)
    tried = len(calls)
    assert not _install()
    assert len(calls) == 2 * tried


def test_another_required_version_is_a_new_attempt(pip) -> None:
    calls, _clock = pip
    assert not _install(background=True, version_spec=">=1")
    tried = len(calls)
    assert not _install(background=True, version_spec=">=2")
    assert len(calls) == 2 * tried


@pytest.mark.parametrize("content", ["", "[]", "{", '{"x": 1}'])
def test_a_damaged_record_is_ignored(pip, tmp_path, content) -> None:
    calls, _clock = pip
    (tmp_path / "failed_installs.json").write_text(content, encoding="utf-8")
    assert not _install(background=True)
    assert calls


def test_a_clock_set_back_does_not_block_the_install(pip) -> None:
    calls, clock = pip
    assert not _install(background=True)
    tried = len(calls)
    clock["now"] -= 30 * 24 * HOUR
    assert not _install(background=True)
    assert len(calls) == 2 * tried


_LOAD_SCRIPT = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])

# Behave like an installation without the optional packages.
class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {"dateutil", "msoffcrypto", "PIL"}:
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Absent())

reads = set()
kind = type(os.environ)
read = kind.__getitem__
def recording(self, key):
    reads.add(key)
    return read(self, key)
kind.__getitem__ = recording

import uagent._pip_auto as pip_auto
installs = []
def record(name, *args, **kwargs):
    installs.append(name)
    return False
pip_auto.install_with_status = record
pip_auto.auto_install = record

import uagent.tools
from uagent.tools._tool_load_util import _find_tool_modules
names = [name for name, _module in _find_tool_modules()]

from uagent.tools._manifest import _affects_specs
print("OUT=" + json.dumps({
    "installs": installs,
    "missing": sorted(
        {"date_calc_tool", "excel_ops_tool", "recalc_excel_tool",
         "preprocess_image_tool"} - set(names)
    ),
    "unlisted": sorted(
        key for key in reads
        if key.startswith("UAGENT_") and not _affects_specs(key)
    ),
}))
"""


def _load(tmp_path: Path, **settings: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("UAGENT_")}
    env.update(UAGENT_STATE_DIR=str(tmp_path), PYTHONIOENCODING="utf-8", **settings)
    done = subprocess.run(
        [sys.executable, "-c", _LOAD_SCRIPT, str(SRC_DIR)],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    for line in done.stdout.splitlines():
        if line.startswith("OUT="):
            return json.loads(line[4:])
    raise AssertionError(done.stderr[-3000:])


@pytest.fixture(
    scope="module",
    params=[
        {},
        {
            "UAGENT_PROVIDER": "openai",
            "UAGENT_EMBEDDING_PROVIDER": "openai",
            "UAGENT_ENABLE_SEMANTIC_SEARCH": "1",
            "UAGENT_RESPONSES": "1",
        },
    ],
    ids=["defaults", "configured"],
)
def loaded(request, tmp_path_factory) -> dict:
    return _load(tmp_path_factory.mktemp("state"), **request.param)


def test_loading_the_tools_installs_nothing(loaded) -> None:
    # httpx is a required dependency; only a source checkout can lack it.
    assert set(loaded["installs"]) <= {"httpx"}
    assert loaded["missing"] == []


def test_every_setting_read_while_loading_is_in_the_fingerprint(loaded) -> None:
    # A name listed here needs an entry in _manifest._IMPORT_TIME_ENV, or a
    # change of that setting keeps outdated tool descriptions.
    assert loaded["unlisted"] == []


def test_a_plain_workbook_needs_no_decryption_package(tmp_path, monkeypatch) -> None:
    from uagent.tools import office_crypto

    plain = tmp_path / "plain.xlsx"
    with zipfile.ZipFile(plain, "w") as archive:
        archive.writestr("a", "b")
    encrypted = tmp_path / "encrypted.xlsx"
    encrypted.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1"))

    assert not office_crypto.may_be_encrypted(str(plain))
    assert office_crypto.may_be_encrypted(str(encrypted))


def test_the_package_is_returned_right_after_its_install(monkeypatch) -> None:
    from uagent.tools import office_crypto

    monkeypatch.setitem(sys.modules, "msoffcrypto", None)  # import fails
    module = object()

    def install(*_args, **_kwargs) -> bool:
        monkeypatch.setitem(sys.modules, "msoffcrypto", module)
        return True

    monkeypatch.setattr(_pip_auto, "install_with_status", install)
    assert office_crypto.load_msoffcrypto() is module


def test_missing_pillow_is_reported_when_the_tool_runs(tmp_path, monkeypatch) -> None:
    from uagent.tools import preprocess_image_tool as tool

    picture = tmp_path / "a.png"
    picture.write_bytes(b"x")
    monkeypatch.setattr(tool, "Image", None)
    monkeypatch.setattr(_pip_auto, "install_with_status", lambda *a, **k: False)

    result = json.loads(tool.run_tool({"img": str(picture)}))
    assert result["ok"] is False
    assert "Pillow" in result["msg"]
