from __future__ import annotations

from ..lazy_import import lazy_module

requests = lazy_module("requests")
import warnings

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

TOOL_SPEC = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "type": "function",
    "function": {
        "name": "get_weather_wttr",
        "description": _(
            "tool.description",
            default=(
                "Get current weather and a short forecast from Open-Meteo, falling back to wttr.in if unavailable. "
                "City-name lookup can be ambiguous; provide latitude and longitude for a more precise location. "
                "Weather data may be inaccurate if a provider returns incorrect or stale results."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "weather",
                "forecast",
                "temperature",
            ],
        ),
        "x_search_terms_en": [
            "weather",
            "forecast",
            "temperature",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": _(
                        "param.city.description",
                        default=(
                            "City name (e.g. 'Tokyo', 'Osaka'). REQUIRED unless lat+lon are provided. "
                            "City-name lookup can be ambiguous; use lat+lon to specify the location more precisely."
                        ),
                    ),
                },
                "lat": {
                    "type": "number",
                    "description": _(
                        "param.lat.description",
                        default="Latitude (GPS). REQUIRED together with lon unless city is provided. More accurate than city name.",
                    ),
                },
                "lon": {
                    "type": "number",
                    "description": _(
                        "param.lon.description",
                        default="Longitude (GPS). REQUIRED together with lat unless city is provided.",
                    ),
                },
            },
            "required": [],
        },
    },
}


# --- WMO weather code to description mapping -----------------------------

WMO_CODES = {
    0: _("wmo.0", default="Clear sky"),
    1: _("wmo.1", default="Mainly clear"),
    2: _("wmo.2", default="Partly cloudy"),
    3: _("wmo.3", default="Overcast"),
    45: _("wmo.45", default="Foggy"),
    48: _("wmo.48", default="Depositing rime fog"),
    51: _("wmo.51", default="Light drizzle"),
    53: _("wmo.53", default="Moderate drizzle"),
    55: _("wmo.55", default="Dense drizzle"),
    56: _("wmo.56", default="Light freezing drizzle"),
    57: _("wmo.57", default="Dense freezing drizzle"),
    61: _("wmo.61", default="Slight rain"),
    63: _("wmo.63", default="Moderate rain"),
    65: _("wmo.65", default="Heavy rain"),
    66: _("wmo.66", default="Light freezing rain"),
    67: _("wmo.67", default="Heavy freezing rain"),
    71: _("wmo.71", default="Slight snow fall"),
    73: _("wmo.73", default="Moderate snow fall"),
    75: _("wmo.75", default="Heavy snow fall"),
    77: _("wmo.77", default="Snow grains"),
    80: _("wmo.80", default="Slight rain showers"),
    81: _("wmo.81", default="Moderate rain showers"),
    82: _("wmo.82", default="Violent rain showers"),
    85: _("wmo.85", default="Slight snow showers"),
    86: _("wmo.86", default="Heavy snow showers"),
    95: _("wmo.95", default="Thunderstorm"),
    96: _("wmo.96", default="Thunderstorm with slight hail"),
    99: _("wmo.99", default="Thunderstorm with heavy hail"),
}


def _wmo_desc(code: int) -> str:
    """Convert WMO weather code to description string."""
    return WMO_CODES.get(code, _("weather.unknown", default="Unknown"))


# --- Open-Meteo fallback -------------------------------------------------


def _fetch_openmeteo(lat: float, lon: float) -> dict | str:
    """Fetch weather from Open-Meteo API. Returns dict on success, str error."""
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code"
        f"&daily=temperature_2m_max,temperature_2m_min,weather_code"
        f"&timezone=auto"
    )
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    return resp.json()


def _geocode_openmeteo(city: str) -> tuple[float, float, str] | str:
    """Resolve city name to (lat, lon, display_name) via Open-Meteo Geocoding API."""
    url = f"https://geocoding-api.open-meteo.com/v1/search?name={city}&count=1&language=en&format=json"
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results")
    if not results:
        return _(
            "err.geocoding_failed", default="Error: Could not locate city '{city}'."
        ).format(city=city)
    r = results[0]
    lat = r["latitude"]
    lon = r["longitude"]
    display = r.get("name", city)
    admin1 = r.get("admin1", "")
    country = r.get("country", "")
    if admin1 and country:
        display = f"{display}, {admin1}, {country}"
    return lat, lon, display


def _geocode_nominatim(city: str) -> tuple[float, float, str] | str:
    """Resolve names not recognized by Open-Meteo, including local scripts."""
    resp = requests.get(
        "https://nominatim.openstreetmap.org/search",
        params={
            "q": city,
            "format": "jsonv2",
            "limit": 1,
            "accept-language": "en",
        },
        headers={"User-Agent": "uagent-weather-tool/1.0"},
        timeout=10,
    )
    resp.raise_for_status()
    results = resp.json()
    if not results:
        return _(
            "err.geocoding_failed", default="Error: Could not locate city '{city}'."
        ).format(city=city)
    result = results[0]
    return (
        float(result["lat"]),
        float(result["lon"]),
        result.get("display_name", city),
    )


def _format_openmeteo(data: dict, display_city: str) -> str:
    """Format Open-Meteo response to match wttr.in-like output."""
    current = data.get("current", {})
    daily = data.get("daily", {})

    temp = current.get("temperature_2m", "?")
    feels = current.get("apparent_temperature", "?")
    humidity = current.get("relative_humidity_2m", "?")
    wmo_code = current.get("weather_code", current.get("weathercode", -1))
    desc = _wmo_desc(wmo_code)

    output = []
    output.append(
        _("output.header", default="### Weather for {city}").format(city=display_city)
    )
    output.append(
        _(
            "output.temp",
            default="- **Temp**: {temp}°C (feels like {feels}°C)",
        ).format(temp=temp, feels=feels)
    )
    output.append(
        _(
            "output.condition",
            default="- **Condition**: {desc}",
        ).format(desc=desc)
    )
    output.append(
        _(
            "output.humidity",
            default="- **Humidity**: {humidity}%",
        ).format(humidity=humidity)
    )

    times = daily.get("time", [])
    max_temps = daily.get("temperature_2m_max", [])
    min_temps = daily.get("temperature_2m_min", [])
    codes = daily.get("weather_code", daily.get("weathercode", []))

    if times:
        output.append(_("output.forecast_header", default="\n--- Forecast ---"))
        for i in range(len(times)):
            date = times[i]
            max_t = max_temps[i] if i < len(max_temps) else "?"
            min_t = min_temps[i] if i < len(min_temps) else "?"
            wc = codes[i] if i < len(codes) else -1
            f_desc = _wmo_desc(wc)
            output.append(
                _(
                    "output.forecast_row",
                    default="- **{date}**: {min}°C / {max}°C ({desc})",
                ).format(date=date, min=min_t, max=max_t, desc=f_desc)
            )

    return "\n".join(output)


# --- Main entry point ----------------------------------------------------


def run_tool(args):
    from ..lazy_import import lazy_module

    urllib3 = lazy_module("urllib3")
    # Suppress SSL warnings only when this weather tool is executed.
    warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
    lat = args.get("lat")
    lon = args.get("lon")
    city = (args.get("city") or "").strip()
    # Some callers serialize omitted optional coordinates as (0, 0).
    # Treat that pair as omitted when a city is also supplied; (0, 0) remains
    # a valid coordinate query when no city is present.
    coordinates_are_default_pair = bool(city) and lat == 0 and lon == 0
    use_coordinates = (
        lat is not None and lon is not None and not coordinates_are_default_pair
    )

    # A coordinate query is valid only when both coordinates are present.
    # If a city is supplied, partial coordinates are ignored in favor of the city.
    if (lat is None) != (lon is None) and not city:
        return make_std_response(
            False,
            _(
                "err.location_required",
                default="Error: Provide a city name, or lat+lon coordinates.",
            ),
        )

    if lat is None and lon is None and not city:
        return make_std_response(
            False,
            _(
                "err.location_required",
                default="Error: Provide a city name, or lat+lon coordinates.",
            ),
        )

    # --- Primary: Open-Meteo ---
    openmeteo_error = None
    try:
        if use_coordinates:
            om_lat, om_lon = lat, lon
            display_city = city or f"{lat},{lon}"
        else:
            try:
                result = _geocode_openmeteo(city)
            except requests.exceptions.RequestException:
                result = _geocode_nominatim(city)
            else:
                if isinstance(result, str):
                    result = _geocode_nominatim(city)
            if isinstance(result, str):
                return make_std_response(False, result)
            om_lat, om_lon, display_city = result

        om_data = _fetch_openmeteo(om_lat, om_lon)
        if isinstance(om_data, str):
            raise ValueError(om_data)

        output = _format_openmeteo(om_data, display_city)
        _idx_text = output
        return make_std_response(
            True,
            _idx_text.splitlines()[0] if _idx_text else "",
            {"text": _idx_text},
        )
    except Exception as exc:
        # Fall through to wttr.in only when Open-Meteo cannot provide a result.
        openmeteo_error = exc

    # --- Secondary: wttr.in ---
    location = f"{lat},{lon}" if use_coordinates else city
    try:
        url = f"https://wttr.in/{location}?format=j1"
        response = requests.get(url, verify=False, timeout=10)
        response.raise_for_status()

        data = response.json()
        current_cond = data.get("current_condition", [{}])[0]

        display_city = city or f"{lat},{lon}"
        if data.get("nearest_area"):
            area = data["nearest_area"][0].get("areaName", [{}])[0].get("value")
            if area:
                display_city = area

        desc = _("weather.unknown", default="Unknown")
        if "lang_ja" in current_cond:
            desc = current_cond["lang_ja"][0].get(
                "value", _("weather.unknown", default="Unknown")
            )
        elif "weatherDesc" in current_cond:
            desc = current_cond["weatherDesc"][0].get(
                "value", _("weather.unknown", default="Unknown")
            )

        output = [
            _("output.header", default="### Weather for {city}").format(
                city=display_city
            ),
            _(
                "output.temp",
                default="- **Temp**: {temp}°C (feels like {feels}°C)",
            ).format(
                temp=current_cond.get("temp_C", "?"),
                feels=current_cond.get("FeelsLikeC", "?"),
            ),
            _(
                "output.condition",
                default="- **Condition**: {desc}",
            ).format(desc=desc),
            _(
                "output.humidity",
                default="- **Humidity**: {humidity}%",
            ).format(humidity=current_cond.get("humidity", "?")),
        ]

        if "weather" in data:
            output.append(_("output.forecast_header", default="--- Forecast ---"))
            for day in data["weather"]:
                hourly = day.get("hourly", [])
                forecast_desc = ""
                if len(hourly) > 2:
                    morning = hourly[2]
                    if "lang_ja" in morning:
                        forecast_desc = morning["lang_ja"][0].get("value", "")
                    elif "weatherDesc" in morning:
                        forecast_desc = morning["weatherDesc"][0].get("value", "")
                output.append(
                    _(
                        "output.forecast_row",
                        default="- **{date}**: {min}°C / {max}°C ({desc})",
                    ).format(
                        date=day.get("date", ""),
                        min=day.get("mintempC", "?"),
                        max=day.get("maxtempC", "?"),
                        desc=forecast_desc,
                    )
                )

        _idx_text = chr(10).join(output)
        return make_std_response(
            True,
            _idx_text.splitlines()[0] if _idx_text else "",
            {"text": _idx_text},
        )
    except Exception as wttr_err:
        return make_std_response(
            False,
            _(
                "err.fetch",
                default="Error fetching weather data: {err}",
            ).format(err=f"Open-Meteo: {openmeteo_error}; wttr.in: {wttr_err}"),
        )
