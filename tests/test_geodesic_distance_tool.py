from __future__ import annotations

import json

import pytest

from uagent.runtime.history import truncate_output
from uagent.tools import geodesic_distance_tool
from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks
from uagent.tools.geodesic_distance_tool import run_tool


def test_geodesic_distance_returns_haversine_distance() -> None:
    result = json.loads(run_tool({"lat_a": 0, "lon_a": 0, "lat_b": 0, "lon_b": 1}))
    assert result["ok"] is True
    assert 111.1 < result["d"]["distance_km"] < 111.3
    assert result["d"]["method"] == "Haversine"


def test_geodesic_distance_long_addresses_stay_valid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two 2,500-char resolved addresses push the serialized result past
    # the 4,000-char truncation limit; the envelope must still parse
    # and keep the calculated distance.
    monkeypatch.setattr(
        geodesic_distance_tool, "_reverse", lambda lat, lon, lang: "A" * 2500
    )
    previous = get_callbacks()
    init_callbacks(ToolCallbacks(truncate_output=truncate_output))
    try:
        result = json.loads(
            run_tool(
                {
                    "lat_a": 0,
                    "lon_a": 0,
                    "lat_b": 0,
                    "lon_b": 1,
                    "resolve_addresses": True,
                }
            )
        )
    finally:
        init_callbacks(previous)
    assert result["ok"] is True
    assert 111.1 < result["d"]["distance_km"] < 111.3
    assert len(result["d"]["address_a"]) < 2500
    assert len(result["d"]["address_b"]) < 2500


def test_geodesic_distance_rejects_invalid_coordinates() -> None:
    result = json.loads(run_tool({"lat_a": 91, "lon_a": 0, "lat_b": 0, "lon_b": 0}))
    assert result["ok"] is False
