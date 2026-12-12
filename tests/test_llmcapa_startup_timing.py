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


def _counting_miss_stub(loaded: bool):
    calls = {"get": 0, "search": 0}

    def missing_get(*_args, **_kwargs):
        calls["get"] += 1
        raise LookupError("not in catalog")

    def empty_search(*_args, **_kwargs):
        calls["search"] += 1
        return []

    registry = SimpleNamespace(_loaded=loaded)
    stub = SimpleNamespace(
        get=missing_get, search=empty_search, default_registry=lambda: registry
    )
    return stub, registry, calls


def test_miss_against_the_loaded_catalog_is_remembered(monkeypatch):
    """An unknown (local or custom) model must not repeat the full lookup.

    Each capability question about a model the catalog does not know ran
    the whole fallback chain, prefix search included; a single A2A round
    asks many of them, and the TCK run measured ~16 s per round spent
    there (awaku7/agent-requests#4).
    """
    stub, _registry, calls = _counting_miss_stub(loaded=True)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        assert llmcapa_util.get_capability("my-local-model", "lmstudio") is None
        first = dict(calls)
        assert first["get"] > 0 and first["search"] > 0
        for _ in range(5):
            assert (
                llmcapa_util.supports_feature("tools", "my-local-model", "lmstudio")
                is None
            )
        assert calls == first
        # Clearing the cache forgets the miss.
        llmcapa_util.clear_capability_cache()
        llmcapa_util.get_capability("my-local-model", "lmstudio")
        assert calls["get"] > first["get"]
    finally:
        llmcapa_util._get_capability_cached.cache_clear()


def test_miss_before_the_catalog_is_loaded_is_retried(monkeypatch):
    stub, registry, calls = _counting_miss_stub(loaded=False)
    monkeypatch.setitem(sys.modules, "llmcapa", stub)
    llmcapa_util._get_capability_cached.cache_clear()
    try:
        llmcapa_util.get_capability("my-local-model", "lmstudio")
        first = calls["get"]
        llmcapa_util.get_capability("my-local-model", "lmstudio")
        assert calls["get"] == 2 * first
        registry._loaded = True
        llmcapa_util.get_capability("my-local-model", "lmstudio")
        after_load = calls["get"]
        llmcapa_util.get_capability("my-local-model", "lmstudio")
        assert calls["get"] == after_load
    finally:
        llmcapa_util._get_capability_cached.cache_clear()
