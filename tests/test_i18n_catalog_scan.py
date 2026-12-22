from __future__ import annotations

from pathlib import Path

import uagent.i18n as i18n


def test_translating_does_not_scan_the_catalog_folders_every_time(monkeypatch):
    monkeypatch.setenv("UAGENT_LANG", "ja")
    i18n._("anything")
    scans: list[Path] = []
    real_glob = Path.glob

    def counting_glob(self, *args, **kwargs):
        scans.append(self)
        return real_glob(self, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", counting_glob)
    for _ in range(20):
        i18n._("anything")
    # Another language still works without a new scan.
    monkeypatch.setenv("UAGENT_LANG", "fr")
    assert i18n.detect_lang() == "fr"
    assert scans == []
