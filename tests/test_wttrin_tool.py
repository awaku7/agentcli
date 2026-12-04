from __future__ import annotations

import json

from uagent.tools import wttrin_tool


def test_weather_rejects_partial_coordinates_without_network(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_get(*args, **kwargs):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)

    result = wttrin_tool.run_tool({"lat": 35.6812})

    assert "city" in result.lower()
    assert "lat+lon" in result.lower()


def test_weather_allows_city_when_partial_coordinates_are_present(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "current_condition": [
                    {
                        "temp_C": "20",
                        "FeelsLikeC": "20",
                        "humidity": "50",
                        "weatherDesc": [{"value": "Clear"}],
                    }
                ],
                "nearest_area": [{"areaName": [{"value": "Tokyo"}]}],
                "weather": [],
            }

    monkeypatch.setattr(wttrin_tool.requests, "get", lambda *args, **kwargs: Response())

    result = wttrin_tool.run_tool({"city": " Tokyo ", "lat": 35.6812})

    assert "Tokyo" in result
    assert "20" in result


def test_weather_fallback_fetch_error_keeps_failed_status(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_get(*args, **kwargs):
        raise wttrin_tool.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)

    result = wttrin_tool.run_tool({"city": "Tokyo"})

    payload = json.loads(result)
    assert payload["msg"].startswith("Error fetching weather data:")
    assert payload["ok"] is False
    assert payload["st"] == "err"


def test_weather_geocoding_failure_keeps_failed_status(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_get(*args, **kwargs):
        raise wttrin_tool.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)
    monkeypatch.setattr(
        wttrin_tool,
        "_geocode_openmeteo",
        lambda city: "Error: Could not locate city 'Nowhere'.",
    )

    result = wttrin_tool.run_tool({"city": "Nowhere"})

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert payload["msg"] == "Error: Could not locate city 'Nowhere'."


def test_weather_fallback_fetch_error_string_keeps_failed_status(
    monkeypatch,
) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_get(*args, **kwargs):
        raise wttrin_tool.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)
    monkeypatch.setattr(
        wttrin_tool, "_fetch_openmeteo", lambda lat, lon: "Error: upstream down"
    )

    result = wttrin_tool.run_tool({"lat": 35.6812, "lon": 139.7671})

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["st"] == "err"
    assert payload["msg"] == "Error: upstream down"


def test_weather_fallback_processing_error_keeps_failed_status(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_get(*args, **kwargs):
        raise wttrin_tool.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)
    monkeypatch.setattr(wttrin_tool, "_fetch_openmeteo", lambda lat, lon: None)

    result = wttrin_tool.run_tool({"lat": 35.6812, "lon": 139.7671})

    payload = json.loads(result)
    assert payload["msg"].startswith("Error processing data:")
    assert payload["ok"] is False
    assert payload["st"] == "err"
