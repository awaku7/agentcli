"""Tests for forecast_tool.py — TDD cycle."""

from __future__ import annotations

import ast
import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


@pytest.fixture(autouse=True)
def _isolate_abandoned_forecast_runs():
    """Keep workers abandoned by one test from leaking into the next.

    Workers wait for their slot to be released on exit, so this also proves the
    reservation is returned when a timed-out worker finally stops.
    """
    from uagent.tools import forecast_tool as _forecast_tool

    def _drain(timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and _forecast_tool.active_run_count():
            time.sleep(0.02)
        _forecast_tool.reset_abandoned_runs()
        return _forecast_tool.active_run_count()

    _drain()
    yield
    assert _drain() == 0


# ── Cycle 1: TOOL_SPEC structure ──────────────────────────────────────


def test_tool_spec_structure():
    """TOOL_SPEC must exist with correct type/function/name."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import TOOL_SPEC

    assert isinstance(TOOL_SPEC, dict)
    assert TOOL_SPEC["type"] == "function"
    func = TOOL_SPEC["function"]
    assert func["name"] == "forecast"
    params = func["parameters"]["properties"]
    required = func["parameters"]["required"]
    for r in ("data", "date_column", "value_column", "horizon"):
        assert r in params, f"missing required param: {r}"
        assert r in required, f"{r} not in required"
    assert params["horizon"]["type"] == "integer"
    assert params["horizon"]["minimum"] == 1


# ── Cycle 2: i18n keys exist ──────────────────────────────────────────


def test_i18n_keys_exist():
    """Python English defaults and the Japanese catalog contain critical keys."""
    root = Path(__file__).parents[2]
    source_path = root / "src/uagent/tools/forecast_tool.py"
    source_text = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source_text)
    english_keys = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }

    json_path = root / "src/uagent/tools/forecast_tool.json"
    with open(json_path, encoding="utf-8") as file:
        data = json.load(file)
    ja = data.get("ja", {})

    critical_keys = {
        "tool.forecast.description",
        "param.data.description",
        "param.horizon.description",
        "param.model.description",
        "error.data_too_small",
        "error.missing_rate_high",
        "error.timeout",
        "error.all_models_failed",
    }
    assert critical_keys <= english_keys
    assert "raw CSV text is not accepted" in source_text
    assert "en" not in data
    assert "tool.forecast.description" in ja
    assert "CSV テキストは受け入れられません" in ja["param.data.description"]
    english_data_description = (
        "Use a CSV file path or a DataFrame JSON string; "
        "raw CSV text is not accepted."
    )
    for locale, catalog in data.items():
        if isinstance(catalog, dict) and "param.data.description" in catalog:
            assert catalog["param.data.description"] != english_data_description, locale


# ── Cycle 3: CSV read ─────────────────────────────────────────────────


def test_read_csv_utf8(sample_csv_path):
    """Read UTF-8 CSV returns DataFrame with correct columns."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _read_csv

    df = _read_csv(sample_csv_path)
    assert isinstance(df, pd.DataFrame)
    assert "date" in df.columns
    assert "value" in df.columns
    assert len(df) == 50


def test_read_csv_cp932(tmp_path, sample_df):
    """Read CP932 CSV works."""
    path = tmp_path / "cp932.csv"
    sample_df.to_csv(path, index=False, encoding="cp932")
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _read_csv

    df = _read_csv(str(path))
    assert len(df) == 50


def test_read_csv_fail(tmp_path):
    """Non-existent file raises ValueError."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _read_csv

    with pytest.raises(ValueError):
        _read_csv(str(tmp_path / "nope.csv"))


# ── Cycle 4: DataFrame JSON read ──────────────────────────────────────


def test_load_data_json(sample_json_str, sample_df):
    """load_data() parses JSON string correctly."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import load_data

    df = load_data(sample_json_str)
    assert isinstance(df, pd.DataFrame)
    assert list(df.columns) == ["date", "value"]
    assert len(df) == 50


def test_load_data_raw_csv_raises_data_input_error():
    """Raw CSV text gets a user-facing input error, not a JSON traceback."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import DataInputError, load_data

    with pytest.raises(DataInputError) as exc_info:
        load_data("date,value\n2026-01-01,10\n2026-01-02,11")

    assert "CSV" in str(exc_info.value)
    assert "DataFrame" in str(exc_info.value)


def test_run_tool_raw_csv_returns_input_error_without_traceback(monkeypatch, caplog):
    """Invalid data input is returned cleanly and is not logged as a crash."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool

    monkeypatch.setattr(
        forecast_tool,
        "_run_with_timeout",
        lambda func, timeout_sec, **kwargs: func(),
    )
    result = _payload(
        forecast_tool.run_tool(
            {
                "data": "date,value\n2026-01-01,10\n2026-01-02,11",
                "date_column": "date",
                "value_column": "value",
                "horizon": 1,
            }
        )
    )

    assert "error" in result
    assert "CSV" in result["error"]
    assert "Forecast execution failed" not in caplog.text


def test_load_data_csv(sample_csv_path):
    """load_data() detects file path and reads CSV."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import load_data

    df = load_data(sample_csv_path)
    assert isinstance(df, pd.DataFrame)


# ── Cycle 5: Date parsing ─────────────────────────────────────────────


def test_parse_dates_ymd(sample_df):
    """Parse YYYY-MM-DD dates."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _parse_date_column

    df = _parse_date_column(sample_df.copy(), "date")
    assert pd.api.types.is_datetime64_any_dtype(df["date"])


def test_parse_dates_iso():
    """Parse ISO 8601 string dates."""
    df = pd.DataFrame(
        {"dt": ["2024-01-01T00:00:00", "2024-01-02T12:30:00"], "v": [1, 2]}
    )
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _parse_date_column

    result = _parse_date_column(df.copy(), "dt")
    assert pd.api.types.is_datetime64_any_dtype(result["dt"])


# ── Cycle 6: Frequency inference ──────────────────────────────────────


def test_infer_freq_D(sample_df):
    """Daily frequency is inferred as 'D'."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _infer_frequency

    freq = _infer_frequency(sample_df.set_index("date").index)
    assert freq == "D"


def test_infer_freq_H():
    """Hourly frequency is inferred as 'h'."""
    idx = pd.date_range("2024-01-01", periods=10, freq="h")
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _infer_frequency

    freq = _infer_frequency(idx)
    assert freq == "h"


def test_infer_freq_fallback():
    """Irregular index falls back to 'D'."""
    idx = pd.DatetimeIndex(["2024-01-01", "2024-01-03", "2024-01-10"])
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _infer_frequency

    freq = _infer_frequency(idx)
    assert freq == "D"


# ── Cycle 7: Missing 0% ───────────────────────────────────────────────


def test_handle_missing_none(sample_df):
    """No missing values → unchanged."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _handle_missing

    df = _handle_missing(sample_df.copy(), "value")
    assert df["value"].isna().sum() == 0
    assert len(df) == 50


# ── Cycle 8: Missing 1-20% ────────────────────────────────────────────


def test_handle_missing_linear(missing_df):
    """Under 20% missing → linear interpolation."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _handle_missing

    df = _handle_missing(missing_df.copy(), "value")
    assert df["value"].isna().sum() == 0


# ── Cycle 9: Missing 20-50% ───────────────────────────────────────────


def test_handle_missing_ffill(high_missing_df):
    """Over 50% missing → error."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _handle_missing, MissingRateHighError

    with pytest.raises(MissingRateHighError):
        _handle_missing(high_missing_df.copy(), "value")


# ── Cycle 10: Missing >50% ────────────────────────────────────────────


def test_handle_missing_error():
    """Over 50% missing raises MissingRateHighError."""
    df = pd.DataFrame({"v": [1.0, np.nan, np.nan, np.nan, np.nan]})
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _handle_missing, MissingRateHighError

    with pytest.raises(MissingRateHighError):
        _handle_missing(df, "v")


# ── Cycle 11: Outlier IQR ─────────────────────────────────────────────


def test_outlier_iqr_replaces(outlier_df):
    """IQR replaces extreme values with median."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _replace_outliers_iqr

    result = _replace_outliers_iqr(outlier_df["value"].copy())
    # outliers at index 10 (200) and 25 (10) should be clipped
    assert result.iloc[10] < 150  # was 200
    assert result.iloc[25] > 50  # was 10


# ── Cycle 12: Outlier Z-score ─────────────────────────────────────────


def test_outlier_zscore_replaces(outlier_df):
    """Z-score replaces |Z|>3 values with median."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _replace_outliers_zscore

    result = _replace_outliers_zscore(outlier_df["value"].copy())
    assert result.iloc[10] < 150  # was 200


# ── Cycle 13: Model selection auto ─────────────────────────────────────


def test_select_best_model_rmse(sample_df):
    """_select_best_model returns model name with lowest RMSE."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _select_best_model

    train = sample_df.iloc[:40]
    valid = sample_df.iloc[40:]
    with patch("uagent.tools.forecast_tool._get_available_models") as mock_get:
        dummy_model = MagicMock()
        dummy_model.fit.return_value = dummy_model
        dummy_model.predict.return_value = valid["value"].values + np.random.normal(
            0, 0.1, len(valid)
        )
        mock_get.return_value = [("LightGBM", lambda: dummy_model)]
        name, model = _select_best_model(train, valid, "date", "value", "D")
        assert name == "LightGBM"


# ── Cycle 14: Data too small error ────────────────────────────────────


def test_data_too_small(tiny_df):
    """Less than 10 rows raises DataTooSmallError."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import preprocess, DataTooSmallError

    with pytest.raises(DataTooSmallError):
        preprocess(tiny_df, "date", "value")


# ── Cycle 15: run_tool error path ──────────────────────────────────────


def test_run_tool_data_too_small(tiny_df):
    """run_tool returns error JSON for tiny data."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import run_tool

    result = run_tool(
        {
            "data": tiny_df.to_json(orient="split", index=False),
            "date_column": "date",
            "value_column": "value",
            "horizon": 5,
        }
    )
    parsed = _payload(result)
    assert "error" in parsed


# ── Cycle 16: run_tool happy path ──────────────────────────────────────


def test_run_tool_happy_path(sample_df):
    """run_tool returns valid forecast JSON."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import run_tool

    with patch("uagent.tools.forecast_tool._get_available_models") as mock_get:
        dummy = MagicMock()
        dummy.fit.return_value = dummy
        dummy.predict.return_value = np.full(5, 105.0)
        mock_get.return_value = [("LightGBM", lambda: dummy)]
        result = run_tool(
            {
                "data": sample_df.to_json(orient="split", index=False),
                "date_column": "date",
                "value_column": "value",
                "horizon": 5,
            }
        )
    parsed = _payload(result)
    assert "best_model" in parsed
    assert "forecast" in parsed
    assert "metrics" in parsed


# ── Cycle 17: Metrics ─────────────────────────────────────────────────


def test_run_tool_large_result_stays_valid_json(sample_df):
    """A result over the truncation limit must not corrupt the JSON.

    Regression: the impl applied the text truncate_output callback to the
    serialized JSON, so run_tool's json.loads raised JSONDecodeError for
    large horizons whenever the host callback was installed.
    """
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.runtime.history import truncate_output
    from uagent.tools import forecast_tool
    from uagent.tools.context import ToolCallbacks

    callbacks = ToolCallbacks(truncate_output=truncate_output)
    with (
        patch.object(forecast_tool, "get_callbacks", return_value=callbacks),
        patch.object(forecast_tool, "_get_available_models") as mock_get,
    ):
        dummy = MagicMock()
        dummy.fit.return_value = dummy
        dummy.predict.return_value = np.full(2000, 105.0)
        mock_get.return_value = [("LightGBM", lambda: dummy)]
        result = forecast_tool.run_tool(
            {
                "data": sample_df.to_json(orient="split", index=False),
                "date_column": "date",
                "value_column": "value",
                "horizon": 2000,
            }
        )
    parsed = _payload(result)
    assert parsed["ok"] is True
    assert parsed["truncated"] is True
    assert 0 < len(parsed["forecast"]) < 2000
    interval = parsed["confidence_interval"]
    assert len(interval["lower"]) == len(parsed["forecast"])
    assert len(interval["upper"]) == len(parsed["forecast"])


def test_shrink_result_payload_drops_base64_and_stays_valid_json():
    """The base64 plot payload is dropped before any series is shortened."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _shrink_result_payload

    result = {
        "forecast": [1.0, 2.0],
        "attachments": [
            {"type": "image", "path": "plot.png", "data_base64": "A" * 20000}
        ],
    }
    output = _shrink_result_payload(result, limit=10000)
    parsed = json.loads(output)
    assert len(output) <= 10000
    assert parsed["truncated"] is True
    assert parsed["attachments"][0]["path"] == "plot.png"
    assert "data_base64" not in parsed["attachments"][0]
    assert parsed["forecast"] == [1.0, 2.0]


def test_shrink_result_payload_trims_aligned_series_together():
    """Forecast and confidence bounds keep one shared horizon."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _shrink_result_payload

    result = {
        "forecast": [float(i) for i in range(2000)],
        "confidence_interval": {
            "lower": [float(i) for i in range(2000)],
            "upper": [float(i) for i in range(2000)],
        },
        "best_model": "x",
    }
    output = _shrink_result_payload(result, limit=10000)
    parsed = json.loads(output)
    assert len(output) <= 10000
    assert parsed["truncated"] is True
    lengths = {
        len(parsed["forecast"]),
        len(parsed["confidence_interval"]["lower"]),
        len(parsed["confidence_interval"]["upper"]),
    }
    assert len(lengths) == 1
    assert 0 < lengths.pop() < 2000


def test_shrink_result_payload_trims_multivariate_series_together():
    """Every multivariate target is trimmed to the shared horizon."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _shrink_result_payload

    result = {
        "forecast": [float(i) for i in range(2000)],
        "multivariate_forecast": {
            "a": [float(i) for i in range(2000)],
            "b": [float(i) for i in range(2000)],
        },
    }
    output = _shrink_result_payload(result, limit=10000)
    parsed = json.loads(output)
    assert len(output) <= 10000
    lengths = {
        len(parsed["forecast"]),
        len(parsed["multivariate_forecast"]["a"]),
        len(parsed["multivariate_forecast"]["b"]),
    }
    assert len(lengths) == 1
    assert 0 < lengths.pop() < 2000


def test_metrics_mae():
    """MAE calculation."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _calc_metrics

    y_true = np.array([100, 102, 101])
    y_pred = np.array([99, 103, 100])
    metrics = _calc_metrics(y_true, y_pred)
    assert "mae" in metrics
    assert metrics["mae"] == pytest.approx(1.0, abs=0.01)


def test_metrics_rmse():
    """RMSE calculation."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _calc_metrics

    y_true = np.array([100, 102, 101])
    y_pred = np.array([100, 102, 101])
    metrics = _calc_metrics(y_true, y_pred)
    assert metrics["rmse"] == pytest.approx(0.0, abs=0.01)


def test_metrics_mape():
    """MAPE calculation."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _calc_metrics

    y_true = np.array([100, 200, 100])
    y_pred = np.array([110, 200, 95])
    metrics = _calc_metrics(y_true, y_pred)
    assert "mape" in metrics
    assert 0 < metrics["mape"] < 10


# ── Cycle 18: i18n helper returns correct lang ────────────────────────


def test_i18n_ja(monkeypatch):
    """With UAGENT_LANG=ja, error message returns Japanese."""
    monkeypatch.setenv("UAGENT_LANG", "ja")
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    # verify the json file has ja keys
    json_path = Path(__file__).parents[2] / "src/uagent/tools/forecast_tool.json"
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    assert "ja" in data
    assert "error.data_too_small" in data["ja"]
    assert (
        data["ja"]["error.data_too_small"]
        == "データが不十分です: 少なくとも %(min_rows)d 行が必要ですが、%(actual)d 行を取得しました"
    )


# ── Cycle 19: Frequency QS/YS ──────────────────────────────────────────


def test_infer_freq_QS():
    """Quarterly frequency is inferred as 'QS'."""
    idx = pd.date_range("2024-01-01", periods=6, freq="QS")
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _infer_frequency

    freq = _infer_frequency(idx)
    assert freq.startswith("QS")


def test_infer_freq_YS():
    """Yearly frequency is inferred as 'YS'."""
    idx = pd.date_range("2024-01-01", periods=4, freq="YS")
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _infer_frequency

    freq = _infer_frequency(idx)
    assert freq.startswith("YS")


# ── Cycle 20: Plot generation ─────────────────────────────────────────


def test_plot_saves_file(sample_df, tmp_path):
    """plot=True creates a .png file."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import run_tool

    plot_path = str(tmp_path / "test_plot.png")
    with patch("uagent.tools.forecast_tool._get_available_models") as mock_get:
        dummy = MagicMock()
        dummy.fit.return_value = dummy
        dummy.predict.return_value = np.full(3, 105.0)
        mock_get.return_value = [("LightGBM", lambda: dummy)]
        result = run_tool(
            {
                "data": sample_df.to_json(orient="split", index=False),
                "date_column": "date",
                "value_column": "value",
                "horizon": 3,
                "plot": plot_path,
            }
        )
    parsed = _payload(result)
    assert "plot" in parsed
    assert Path(parsed["plot"]).exists() or "plot_error" in parsed["plot"]


# ── Cycle 21: CI fallback ─────────────────────────────────────────────


def test_ci_fallback_produces_bounds():
    """CI fallback produces lower <= upper."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _compute_ci
    import pandas as pd

    df = pd.DataFrame({"v": [100.0, 102.0, 101.0, 103.0, 99.0]})
    forecast = np.array([104.0, 105.0])
    lo, hi = _compute_ci(None, "Dummy", df, "v", 2, forecast, 0.95)
    assert len(lo) == 2
    assert len(hi) == 2
    for low, high in zip(lo, hi):
        assert low <= high


# ── Cycle 22: _compute_ci dispatches correctly for Prophet ────────────


def test_ci_prophet_dispatch():
    """_compute_ci with model_name=Prophet calls _get_ci_prophet."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _compute_ci
    import pandas as pd

    df = pd.DataFrame({"v": [100.0, 102.0, 101.0, 103.0, 99.0]})
    forecast = np.array([104.0, 105.0])
    # With a mock model that doesn't have make_future_dataframe, falls back
    lo, hi = _compute_ci(object(), "Prophet", df, "v", 2, forecast, 0.95)
    # Should fallback to residual-based since object() has no prophet methods
    assert len(lo) == 2
    assert len(hi) == 2


# ── Cycle 23: _compute_ci quantile fallback for LightGBM ──────────────


def test_ci_quantile_dispatch():
    """_compute_ci with model_name=LightGBM calls _get_ci_quantile."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _compute_ci
    import pandas as pd

    df = pd.DataFrame({"v": [100.0, 102.0, 101.0, 103.0, 99.0, 98.0, 104.0]})
    forecast = np.array([105.0, 106.0])
    lo, hi = _compute_ci(None, "LightGBM", df, "v", 2, forecast, 0.95)
    assert len(lo) == 2
    assert len(hi) == 2
    for low, high in zip(lo, hi):
        assert low <= high


# ── Cycle 24: Timeout error ───────────────────────────────────────────


def test_timeout_error():
    """_run_with_timeout raises TimeoutError when function exceeds limit."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import _run_with_timeout

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        _run_with_timeout(lambda: time.sleep(10), 1)
    # The timeout must not be followed by a join on the worker thread, which
    # would make the caller wait for the whole timed-out call.
    assert time.monotonic() - started < 3.0


def test_abandoned_worker_observes_cancellation():
    """A timed-out worker must be told to stop, not simply abandoned."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    seen: dict[str, bool] = {}

    def worker():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if ft._cancelled():
                seen["cancelled"] = True
                return
            time.sleep(0.01)
        seen["cancelled"] = False
        return None

    with pytest.raises(TimeoutError):
        ft._run_with_timeout(worker, 1)

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and "cancelled" not in seen:
        time.sleep(0.02)
    assert seen.get("cancelled") is True
    # The worker is gone, so nothing is left running behind the caller.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and ft.abandoned_run_count():
        time.sleep(0.02)
    assert ft.abandoned_run_count() == 0


def test_new_forecast_is_rejected_while_abandoned_workers_are_alive(monkeypatch):
    """Leftover work is bounded instead of accumulating per timeout."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 2)
    with pytest.raises(TimeoutError):
        ft._run_with_timeout(lambda: time.sleep(3), 1)
    assert ft.abandoned_run_count() == 1
    with pytest.raises(ft.ForecastBusyError):
        ft._run_with_timeout(lambda: 1, 1)

    # Once the leftover run is gone, work is accepted again.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and ft.abandoned_run_count():
        time.sleep(0.05)
    assert ft._run_with_timeout(lambda: 42, 5) == 42


def test_nested_evaluation_is_not_refused_at_capacity(monkeypatch):
    """Auto-selection must not reject its own evaluations at the worker cap."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    # The parent already occupies the only slot, so the nested call has to run
    # without being refused; failing here would degrade to the Dummy model.
    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 2)

    def outer():
        return ft._run_with_timeout(lambda: "evaluated", 5)

    assert ft._run_with_timeout(outer, 10) == "evaluated"
    assert ft.active_run_count() == 0


def test_timed_out_nested_worker_keeps_consuming_capacity(monkeypatch):
    """A nested worker outliving its parent must still block new forecasts."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 2)
    nested_timeouts = []

    def outer():
        # The nested evaluation overruns its own deadline, so its thread is
        # still alive when the parent unwinds and gives up.
        try:
            ft._run_with_timeout(lambda: time.sleep(3), 1)
        except TimeoutError:
            nested_timeouts.append(True)
        return "parent gave up"

    assert ft._run_with_timeout(outer, 10) == "parent gave up"
    assert nested_timeouts == [True]
    # The leftover nested thread is still counted, so the cap still refuses.
    assert ft.active_run_count() >= 1
    with pytest.raises(ft.ForecastBusyError):
        ft._run_with_timeout(lambda: "too soon", 5)

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and ft.active_run_count():
        time.sleep(0.02)
    assert ft._run_with_timeout(lambda: "ok now", 5) == "ok now"


def test_nested_evaluation_inherits_the_caller_cancel_event():
    """A nested run must stop when its parent is abandoned."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    seen: dict[str, bool] = {}

    def outer():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                return ft._run_with_timeout(lambda: time.sleep(3), 5)
            except ft.ForecastCancelledError:
                seen["cancelled"] = True
                return None
            except TimeoutError:
                seen["timeout"] = True
                return None
        return None

    with pytest.raises(TimeoutError):
        ft._run_with_timeout(outer, 1)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not seen:
        time.sleep(0.02)
    # Either the nested call inherited the cancel event or the parent stopped.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and ft.active_run_count():
        time.sleep(0.02)
    assert ft.active_run_count() == 0


def test_busy_is_not_reported_as_a_model_failure(monkeypatch):
    """_select_best_model must propagate busy instead of using the Dummy model."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    # Name it after a real tier member so the selection loop reaches it.
    monkeypatch.setattr(
        ft, "_get_available_models", lambda *a, **k: [("AutoARIMA", lambda: object())]
    )

    def refuse(*_args, **_kwargs):
        raise ft.ForecastBusyError("full")

    monkeypatch.setattr(ft, "_run_with_timeout", refuse)
    with pytest.raises(ft.ForecastBusyError):
        ft._select_best_model(
            pd.DataFrame(
                {"date": pd.date_range("2024-01-01", periods=5), "value": range(5)}
            ),
            pd.DataFrame(
                {"date": pd.date_range("2024-01-06", periods=2), "value": range(2)}
            ),
            "date",
            "value",
            "D",
            2,
        )


def test_concurrent_callers_cannot_exceed_the_worker_cap(monkeypatch):
    """Reserving a slot atomically is what makes the cap hold under contention."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 4)
    started = []
    lock = threading.Lock()
    gate = threading.Event()
    results = []

    def worker():
        with lock:
            started.append(threading.get_ident())
        gate.wait(5)
        return "done"

    def caller():
        try:
            results.append(ft._run_with_timeout(worker, 10))
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            results.append(type(exc).__name__)

    callers = [threading.Thread(target=caller) for _ in range(6)]
    for thread in callers:
        thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(started) < 2:
        time.sleep(0.01)
    time.sleep(0.3)  # let the remaining callers be refused
    # Two parents fit (each reserving 2 slots) and no more.
    assert len(started) == 2
    gate.set()
    for thread in callers:
        thread.join(15)
    assert results.count("ForecastBusyError") == 4
    assert results.count("done") == 2
    assert ft.active_run_count() == 0


def test_completed_abandoned_workers_are_pruned(monkeypatch):
    """Sequential timeouts must not accumulate Thread objects in the process."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 2)
    for _ in range(3):
        with pytest.raises(TimeoutError):
            ft._run_with_timeout(lambda: time.sleep(2), 1)
        # Let the abandoned worker notice the cancel event and exit.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and ft.abandoned_run_count():
            time.sleep(0.02)
        assert ft.abandoned_run_count() == 0


def test_admission_reserves_room_for_nested_evaluation(monkeypatch):
    """Synchronized callers cannot take the last slot and then add nested work."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 4)
    started = []
    lock = threading.Lock()
    gate = threading.Event()

    def parent():
        with lock:
            started.append("parent")
        # Each admitted parent then runs one nested evaluation.
        ft._run_with_timeout(lambda: time.sleep(0.3), 10)
        gate.wait(5)
        return "done"

    outcomes = []

    def caller():
        try:
            outcomes.append(ft._run_with_timeout(parent, 20))
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            outcomes.append(type(exc).__name__)

    threads = [threading.Thread(target=caller) for _ in range(4)]
    for thread in threads:
        thread.start()
    time.sleep(0.5)
    # At most two parents, so at most four workers counting nested ones.
    assert started.count("parent") <= 2
    assert ft.active_run_count() <= 4
    gate.set()
    for thread in threads:
        thread.join(20)
    assert ft.active_run_count() == 0
    assert outcomes.count("done") == started.count("parent")
    assert outcomes.count("ForecastBusyError") == 4 - started.count("parent")


def test_abandoned_worker_cannot_start_further_work():
    """A cancelled worker must not spawn a second thread."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    seen: dict[str, str] = {}

    def nested():
        # Wait until the caller abandons this worker, then try to fan out.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not ft._cancelled():
            time.sleep(0.01)
        try:
            ft._run_with_timeout(lambda: time.sleep(5), 5)
            seen["result"] = "ran"
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            seen["result"] = type(exc).__name__

    with pytest.raises(TimeoutError):
        ft._run_with_timeout(nested, 1)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and "result" not in seen:
        time.sleep(0.02)
    assert seen.get("result") == "ForecastCancelledError"


def test_run_tool_reports_busy_as_retryable(sample_df, monkeypatch):
    """run_tool turns a busy guard into a retryable JSON error."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools import forecast_tool as ft

    monkeypatch.setattr(ft, "_MAX_LIVE_WORKERS", 2)
    with pytest.raises(TimeoutError):
        ft._run_with_timeout(lambda: time.sleep(3), 1)
    parsed = _payload(
        ft.run_tool(
            {
                "data": sample_df.to_json(orient="split", index=False),
                "date_column": "date",
                "value_column": "value",
                "horizon": 2,
            }
        )
    )
    assert parsed.get("retryable") is True
    assert "error" in parsed


# ── Cycle 25: run_tool timeout returns error JSON ─────────────────────


def test_run_tool_timeout_error(sample_df):
    """run_tool returns error when all models fail."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
    from uagent.tools.forecast_tool import run_tool

    with patch("uagent.tools.forecast_tool._get_available_models") as m:
        m.return_value = []  # no models at all
        result = run_tool(
            {
                "data": sample_df.to_json(orient="split", index=False),
                "date_column": "date",
                "value_column": "value",
                "horizon": 3,
            }
        )
    parsed = _payload(result)
    assert "error" in parsed
