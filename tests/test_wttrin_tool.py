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

    fetched_coordinates = []
    monkeypatch.setattr(
        wttrin_tool,
        "_geocode_openmeteo",
        lambda city: (35.6812, 139.7671, city),
    )

    def fetch_openmeteo(lat, lon):
        fetched_coordinates.append((lat, lon))
        return {
            "current": {
                "temperature_2m": 20,
                "apparent_temperature": 20,
                "relative_humidity_2m": 50,
                "weather_code": 0,
            },
            "daily": {
                "time": ["2026-12-23"],
                "temperature_2m_max": [21],
                "temperature_2m_min": [10],
                "weather_code": [0],
            },
        }

    monkeypatch.setattr(wttrin_tool, "_fetch_openmeteo", fetch_openmeteo)

    def fail_get(*args, **kwargs):
        raise AssertionError("wttr.in must not be called when Open-Meteo succeeds")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)

    result = wttrin_tool.run_tool({"city": " Tokyo ", "lat": 35.6812})

    assert "Tokyo" in result
    assert "20" in result
    assert "Clear sky" in result
    assert fetched_coordinates == [(35.6812, 139.7671)]


def test_weather_uses_city_when_default_zero_coordinates_are_passed(
    monkeypatch,
) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")
    fetched_coordinates = []
    monkeypatch.setattr(
        wttrin_tool,
        "_geocode_openmeteo",
        lambda city: (34.6496, 135.7829, city),
    )

    def fetch_openmeteo(lat, lon):
        fetched_coordinates.append((lat, lon))
        return {
            "current": {"temperature_2m": 11, "weather_code": 0},
            "daily": {"time": []},
        }

    monkeypatch.setattr(wttrin_tool, "_fetch_openmeteo", fetch_openmeteo)

    def fail_get(*args, **kwargs):
        raise AssertionError("wttr.in must not be called when Open-Meteo succeeds")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)

    payload = json.loads(
        wttrin_tool.run_tool({"city": "Yamatokoriyama", "lat": 0, "lon": 0})
    )

    assert payload["ok"] is True
    assert "Yamatokoriyama" in payload["d"]["text"]
    assert fetched_coordinates == [(34.6496, 135.7829)]


def test_weather_uses_local_script_geocoder_before_wttr(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")
    fetched_coordinates = []
    monkeypatch.setattr(
        wttrin_tool,
        "_geocode_openmeteo",
        lambda city: "No matching city",
    )
    monkeypatch.setattr(
        wttrin_tool,
        "_geocode_nominatim",
        lambda city: (34.6937, 135.5015, "Osaka, Japan"),
    )

    def fetch_openmeteo(lat, lon):
        fetched_coordinates.append((lat, lon))
        return {
            "current": {"temperature_2m": 8, "weather_code": 1},
            "daily": {"time": [], "weather_code": []},
        }

    monkeypatch.setattr(wttrin_tool, "_fetch_openmeteo", fetch_openmeteo)

    def fail_get(*args, **kwargs):
        raise AssertionError("wttr.in must not be called when Open-Meteo succeeds")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)

    payload = json.loads(wttrin_tool.run_tool({"city": "大阪"}))

    assert payload["ok"] is True
    assert "Osaka, Japan" in payload["d"]["text"]
    assert fetched_coordinates == [(34.6937, 135.5015)]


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
    monkeypatch.setattr(
        wttrin_tool,
        "_geocode_nominatim",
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
    assert "upstream down" in payload["msg"]


def test_weather_fallback_processing_error_keeps_failed_status(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_get(*args, **kwargs):
        raise wttrin_tool.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(wttrin_tool.requests, "get", fail_get)
    monkeypatch.setattr(wttrin_tool, "_fetch_openmeteo", lambda lat, lon: None)

    result = wttrin_tool.run_tool({"lat": 35.6812, "lon": 139.7671})

    payload = json.loads(result)
    assert payload["msg"].startswith("Error fetching weather data:")
    assert payload["ok"] is False
    assert payload["st"] == "err"


def test_weather_uses_wttr_only_when_openmeteo_fails(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "en")

    def fail_openmeteo(lat, lon):
        raise wttrin_tool.requests.exceptions.ConnectionError("Open-Meteo offline")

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

    monkeypatch.setattr(wttrin_tool, "_fetch_openmeteo", fail_openmeteo)
    monkeypatch.setattr(wttrin_tool.requests, "get", lambda *args, **kwargs: Response())

    result = wttrin_tool.run_tool({"lat": 35.6812, "lon": 139.7671})

    payload = json.loads(result)
    assert payload["ok"] is True
    assert "Tokyo" in payload["d"]["text"]
    assert "20" in payload["d"]["text"]
