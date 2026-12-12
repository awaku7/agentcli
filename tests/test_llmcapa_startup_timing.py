"""Timing instrumentation for the startup llmcapa capability lookup."""

import sys
from types import SimpleNamespace

from uagent import llmcapa_util


def test_llmcapa_catalog_import_and_scoped_lookup_timing(monkeypatch, capsys):
    monkeypatch.setenv("UAGENT_STARTUP_TIMING", "1")
    capability = SimpleNamespace()
    stub = SimpleNamespace(get=lambda *_args, **_kwargs: capability)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        assert llmcapa_util.get_capability("test-model", "openai") is capability
        output = capsys.readouterr().err
        assert "[startup-timing] detail.llmcapa.catalog_import=" in output
        assert "[startup-timing] detail.llmcapa.scoped_get=" in output
    finally:
        llmcapa_util._get_capability_cached.cache_clear()


def test_capability_miss_during_catalog_load_is_not_cached(monkeypatch):
    """A lookup that misses while the catalog loads must be retried later.

    llmcapa raises ModelNotFoundError for existing models while its first
    load runs in another thread. If that miss were cached, the model would
    stay "unknown" for the whole process (e.g. native tool_search would
    never engage for gpt-6-luna on the Responses route).
    """
    capability = SimpleNamespace()
    state = {"loading": True}
    calls = {"n": 0}

    def flaky_get(*_args, **_kwargs):
        calls["n"] += 1
        if state["loading"]:
            raise RuntimeError("catalog still loading")
        return capability

    stub = SimpleNamespace(get=flaky_get)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        assert llmcapa_util.get_capability("test-model", "openai") is None
        state["loading"] = False
        assert llmcapa_util.get_capability("test-model", "openai") is capability
        calls_after_hit = calls["n"]
        # A successful result is cached: no further llmcapa calls.
        assert llmcapa_util.get_capability("test-model", "openai") is capability
        assert calls["n"] == calls_after_hit
    finally:
        llmcapa_util._get_capability_cached.cache_clear()


class _FakeNotFoundError(Exception):
    """Stand-in for llmcapa.ModelNotFoundError in stub catalogs."""


def test_capability_definitive_miss_is_cached(monkeypatch):
    """A miss after a fully consulted catalog must not be re-paid per call.

    Models absent from the catalog (e.g. a local server model under a
    custom name) otherwise pay the full multi-stage lookup, including
    the prefix search, on every capability check in every round.
    """
    calls = {"n": 0}

    def missing_get(*_args, **_kwargs):
        calls["n"] += 1
        raise _FakeNotFoundError("no such model")

    stub = SimpleNamespace(get=missing_get, ModelNotFoundError=_FakeNotFoundError)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        assert llmcapa_util.get_capability("test-model", "openai") is None
        calls_after_first = calls["n"]
        assert calls_after_first > 0
        assert llmcapa_util.get_capability("test-model", "openai") is None
        assert calls["n"] == calls_after_first
    finally:
        llmcapa_util._get_capability_cached.cache_clear()


def test_capability_definitive_miss_cache_expires(monkeypatch):
    """A cached miss expires, so a model added later resolves again."""
    capability = SimpleNamespace()
    state = {"present": False}
    calls = {"n": 0}

    def evolving_get(*_args, **_kwargs):
        calls["n"] += 1
        if not state["present"]:
            raise _FakeNotFoundError("no such model")
        return capability

    stub = SimpleNamespace(get=evolving_get, ModelNotFoundError=_FakeNotFoundError)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    monkeypatch.setattr(llmcapa_util, "_CAPABILITY_MISS_TTL_SEC", 0.0)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        assert llmcapa_util.get_capability("test-model", "openai") is None
        state["present"] = True
        assert llmcapa_util.get_capability("test-model", "openai") is capability
    finally:
        llmcapa_util._get_capability_cached.cache_clear()


def test_definitive_miss_while_catalog_loads_is_not_cached(monkeypatch):
    """A ModelNotFoundError seen before the catalog has loaded may be transient.

    The registry reports its load state; until it is loaded, even a
    definitive-looking miss is looked up again on the next call.
    """
    calls = {"n": 0}

    def missing_get(*_args, **_kwargs):
        calls["n"] += 1
        raise _FakeNotFoundError("no such model")

    registry = SimpleNamespace(_loaded=False)
    stub = SimpleNamespace(
        get=missing_get,
        ModelNotFoundError=_FakeNotFoundError,
        default_registry=lambda: registry,
    )
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        assert llmcapa_util.get_capability("test-model", "openai") is None
        first = calls["n"]
        assert llmcapa_util.get_capability("test-model", "openai") is None
        assert calls["n"] == 2 * first
        registry._loaded = True
        assert llmcapa_util.get_capability("test-model", "openai") is None
        after_load = calls["n"]
        assert llmcapa_util.get_capability("test-model", "openai") is None
        assert calls["n"] == after_load
    finally:
        llmcapa_util._get_capability_cached.cache_clear()


def test_concurrent_capability_lookups_share_one_catalog_load(monkeypatch):
    """Two threads missing the cache together must not each pay the load.

    The first llmcapa lookup parses the whole bundled catalog. Before
    the lookups were serialized, the startup banner and a background
    worker could miss at the same time and each run a full load (tens
    of seconds on a slow disk), racing the load itself.
    """
    import threading
    import time

    capability = SimpleNamespace()
    calls = {"n": 0}

    def slow_get(*_args, **_kwargs):
        calls["n"] += 1
        time.sleep(0.25)
        return capability

    stub = SimpleNamespace(get=slow_get)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    barrier = threading.Barrier(2)
    results = []

    def lookup():
        barrier.wait()
        results.append(llmcapa_util.get_capability("test-model", "openai"))

    threads = [threading.Thread(target=lookup) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert results == [capability, capability]
        assert calls["n"] == 1
    finally:
        llmcapa_util._get_capability_cached.cache_clear()
