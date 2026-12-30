"""stat_test_tool.py — Statistical tests, descriptive statistics and correlation."""

from __future__ import annotations

import json
import math
import os
import warnings
from itertools import combinations
from typing import TYPE_CHECKING, Any

from ..runtime.workspace_context import resolve_workspace_path
from .._pip_auto import install_with_status as _auto_install_pkg
from .arg_util import get_str
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

if TYPE_CHECKING:
    import numpy as np
    import pandas as pd

_ = make_tool_translator(__file__)

BUSY_LABEL = False

_TWO_GROUP = ("student_t", "welch_t", "mann_whitney")
_PAIRED = ("paired_t", "wilcoxon")
_MULTI_GROUP = ("anova", "welch_anova", "kruskal")
_TEST_METHODS = _TWO_GROUP + _PAIRED + _MULTI_GROUP + ("chi_square",)
_CORR_METHODS = ("pearson", "spearman")
_RANK_COUNTERPART = {
    "student_t": "mann_whitney",
    "welch_t": "mann_whitney",
    "paired_t": "wilcoxon",
    "anova": "kruskal",
    "welch_anova": "kruskal",
}
_WELCH_COUNTERPART = {"student_t": "welch_t", "anova": "welch_anova"}

# Every pair is compared, so these also bound the size of the result.
_MAX_GROUPS = 20
_MAX_COLUMNS = 20
_MAX_CATEGORIES = 30
# scipy documents the Shapiro-Wilk p-value as inaccurate above this size.
_SHAPIRO_MAX = 5000
_STRONG_SKEW = 2.0
_BOOTSTRAP_RESAMPLES = 2000
_BOOTSTRAP_CELLS = 10_000_000

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "stat_test",
        "description": _(
            "tool.description",
            default=(
                "Runs statistical tests on tabular data: compares groups, "
                "describes columns, or computes correlations. Returns p-values, "
                "effect sizes, confidence intervals and assumption checks."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "statistical test",
                "hypothesis test",
                "significance",
                "p-value",
                "t-test",
                "Welch",
                "Mann-Whitney",
                "Wilcoxon",
                "ANOVA",
                "Kruskal-Wallis",
                "chi-square",
                "correlation",
                "Pearson",
                "Spearman",
                "normality",
                "Shapiro-Wilk",
                "effect size",
                "descriptive statistics",
            ],
        ),
        "x_search_terms_en": [
            "statistical test",
            "hypothesis test",
            "significance",
            "p-value",
            "t-test",
            "Welch",
            "Mann-Whitney",
            "Wilcoxon",
            "ANOVA",
            "Kruskal-Wallis",
            "chi-square",
            "correlation",
            "Pearson",
            "Spearman",
            "normality",
            "Shapiro-Wilk",
            "effect size",
            "descriptive statistics",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["test", "describe", "corr"],
                    "description": _(
                        "param.action.description",
                        default=(
                            "test: compare groups. describe: summary statistics "
                            "and normality. corr: correlations between columns."
                        ),
                    ),
                },
                "data": {
                    "type": "string",
                    "description": _(
                        "param.data.description",
                        default=(
                            "CSV file path or DataFrame JSON string, with one row "
                            "per observation. Raw CSV text is not accepted."
                        ),
                    ),
                },
                "value_column": {
                    "type": "string",
                    "description": _(
                        "param.value_column.description",
                        default=(
                            "Column to compare (test). For chi_square it is "
                            "treated as categories."
                        ),
                    ),
                },
                "group_column": {
                    "type": "string",
                    "description": _(
                        "param.group_column.description",
                        default=(
                            "Column that names the group of each row. Required for "
                            "test, optional for describe."
                        ),
                    ),
                },
                "pair_column": {
                    "type": "string",
                    "description": _(
                        "param.pair_column.description",
                        default=(
                            "Column that identifies the same subject in both "
                            "groups. Required for paired_t and wilcoxon."
                        ),
                    ),
                },
                "columns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.columns.description",
                        default=(
                            "Columns for describe and corr. If omitted, all "
                            "numeric columns are used."
                        ),
                    ),
                },
                "method": {
                    "type": "string",
                    "enum": ["auto", *_TEST_METHODS, *_CORR_METHODS],
                    "description": _(
                        "param.method.description",
                        default=(
                            "auto chooses from the shape of the data (Welch's test "
                            "for numbers, chi_square for categories, pearson for "
                            "corr), not from a normality test."
                        ),
                    ),
                    "default": "auto",
                },
                "alternative": {
                    "type": "string",
                    "enum": ["two-sided", "less", "greater"],
                    "description": _(
                        "param.alternative.description",
                        default=(
                            "Alternative hypothesis. less/greater refer to the "
                            "group that appears first in the data compared with "
                            "the second."
                        ),
                    ),
                    "default": "two-sided",
                },
                "alpha": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "exclusiveMaximum": 1,
                    "description": _(
                        "param.alpha.description",
                        default=(
                            "Significance level. Confidence intervals use 1 - alpha."
                        ),
                    ),
                    "default": 0.05,
                },
                "correction": {
                    "type": "string",
                    "enum": ["holm", "bh", "none"],
                    "description": _(
                        "param.correction.description",
                        default=(
                            "Correction of p-values when several pairs are tested "
                            "(three or more groups, or corr)."
                        ),
                    ),
                    "default": "holm",
                },
            },
            "required": ["action", "data"],
            "additionalProperties": False,
        },
    },
}


class _ArgumentError(ValueError):
    """The arguments do not fit the data or each other."""


class _AnalysisError(ValueError):
    """The data does not allow the requested analysis."""


# ── Messages ───────────────────────────────────────────────────────────


def _invalid(name: str, value: Any) -> _ArgumentError:
    return _ArgumentError(
        _("err.invalid_value", default="Invalid value for %(name)s: %(value)s")
        % {"name": name, "value": value}
    )


def _required(name: str, method: str) -> _ArgumentError:
    return _ArgumentError(
        _("err.required", default="%(name)s is required for %(method)s.")
        % {"name": name, "method": method}
    )


def _group_count(method: str, expected: str, actual: int) -> _ArgumentError:
    return _ArgumentError(
        _(
            "err.group_count",
            default="%(method)s needs %(expected)s groups or columns, but got %(actual)d.",
        )
        % {"method": method, "expected": expected, "actual": actual}
    )


def _too_few(where: str) -> _AnalysisError:
    return _AnalysisError(
        _("err.too_few", default="Not enough values to analyze: %(where)s")
        % {"where": where}
    )


def _no_variation() -> _AnalysisError:
    return _AnalysisError(
        _(
            "err.no_variation",
            default="The result is undefined because the values do not vary.",
        )
    )


def _warning(code: str, detail: str, **extra: Any) -> dict[str, Any]:
    # Read by the model together with the field names, so it stays in English.
    return {"code": code, "detail": detail, **extra}


# ── Loading ────────────────────────────────────────────────────────────


def _ensure_dependencies() -> None:
    """Load the numeric packages only when the tool is executed."""
    for name in ("numpy", "pandas", "scipy"):
        try:
            __import__(name)
        except ImportError:
            if not _auto_install_pkg(name, name):
                raise ModuleNotFoundError(f"No module named '{name}'") from None


def _load(data: Any) -> pd.DataFrame:
    """Read the same input as the forecast tool: a CSV path or DataFrame JSON."""
    import pandas as pd

    from . import forecast_tool

    if isinstance(data, (list, dict)):
        data = json.dumps(data)
    if not isinstance(data, str) or not data.strip():
        raise _required("data", "stat_test")
    forecast_tool._ensure_forecast_dependencies()
    try:
        df = forecast_tool.load_data(data)
    except forecast_tool.DataInputError as exc:
        # The forecast reader needs two columns; one is enough to describe.
        path = resolve_workspace_path(data)
        if not os.path.isfile(path):
            raise _ArgumentError(str(exc)) from exc
        for encoding in ("utf-8-sig", "cp932", "latin-1"):
            try:
                df = pd.read_csv(path, encoding=encoding)
                break
            except Exception:
                continue
        else:
            raise _ArgumentError(str(exc)) from exc
    df.columns = [str(column) for column in df.columns]
    return df


def _check_column(df: pd.DataFrame, name: str) -> str:
    matches = int((df.columns == name).sum())
    if matches == 1:
        return name
    raise _ArgumentError(
        _(
            "err.column_not_found",
            default="Column not found or not unique: %(name)s. Available: %(columns)s",
        )
        % {"name": name, "columns": ", ".join(list(df.columns)[:50])}
    )


def _as_numbers(series: pd.Series) -> tuple[pd.Series, int]:
    """Return the values as floats, and how many cells are not numbers."""
    import numpy as np
    import pandas as pd

    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.Series(np.nan, index=series.index), int(series.notna().sum())
    numbers = pd.to_numeric(series, errors="coerce")
    unreadable = int((numbers.isna() & series.notna()).sum())
    numbers = numbers.astype(float).replace([np.inf, -np.inf], np.nan)
    return numbers, unreadable


def _numbers(df: pd.DataFrame, name: str) -> pd.Series:
    numbers, unreadable = _as_numbers(df[name])
    if unreadable:
        raise _ArgumentError(
            _(
                "err.not_numeric",
                default="Column %(name)s has %(count)d values that are not numbers.",
            )
            % {"name": name, "count": unreadable}
        )
    return numbers


def _is_categorical(series: pd.Series) -> bool:
    import pandas as pd

    if pd.api.types.is_bool_dtype(series):
        return True
    unreadable = _as_numbers(series)[1]
    # A few stray marks in a column of numbers must not turn it into
    # categories: _numbers() then reports them.
    return unreadable > 0 and unreadable * 2 > int(series.notna().sum())


def _label(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _labels(series: pd.Series) -> pd.Series:
    return series.dropna().map(_label)


# ── Number helpers ─────────────────────────────────────────────────────


def _clean(value: Any) -> Any:
    """Make a result JSON-safe: six significant digits, no NaN or infinity."""
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, (str, bool, int)) or value is None:
        return value
    if hasattr(value, "item"):
        return _clean(value.item())
    number = float(value)
    return float(f"{number:.6g}") if math.isfinite(number) else None


def _adjust(p_values: list[float], correction: str) -> list[float]:
    count = len(p_values)
    order = sorted(range(count), key=lambda i: p_values[i])
    adjusted = list(p_values)
    if correction == "holm":
        highest = 0.0
        for rank, index in enumerate(order):
            highest = max(highest, min(1.0, p_values[index] * (count - rank)))
            adjusted[index] = highest
    elif correction == "bh":
        lowest = 1.0
        for rank in range(count, 0, -1):
            index = order[rank - 1]
            lowest = min(lowest, p_values[index] * count / rank)
            adjusted[index] = lowest
    return adjusted


def _around(estimate: float, error: float, alpha: float) -> list[float]:
    from scipy import stats

    half = float(stats.norm.ppf(1 - alpha / 2)) * error
    return [estimate - half, estimate + half]


def _noncentrality(cdf: Any, start: float, alpha: float) -> list[float]:
    """Invert a noncentral distribution into an interval for its parameter."""
    from scipy.optimize import brentq

    def solve(target: float) -> float:
        # The probability falls as the parameter grows.
        if cdf(0.0) <= target:
            return 0.0
        high = max(1.0, start)
        while cdf(high) > target:
            high *= 2
            if high > 1e12:
                return math.nan
        return float(brentq(lambda nc: cdf(nc) - target, 0.0, high))

    return [solve(1 - alpha / 2), solve(alpha / 2)]


# ── Descriptive statistics and assumptions ─────────────────────────────


def _outliers(values: np.ndarray, reach: float) -> int:
    import numpy as np

    q1, q3 = np.percentile(values, [25, 75])
    margin = reach * (q3 - q1)
    return int(((values < q1 - margin) | (values > q3 + margin)).sum())


def _describe(values: np.ndarray, alpha: float) -> dict[str, Any]:
    import numpy as np
    from scipy import stats

    n = len(values)
    if n == 0:
        return {"n": 0}
    q1, median, q3 = np.percentile(values, [25, 50, 75])
    out: dict[str, Any] = {
        "n": n,
        "mean": values.mean(),
        "sd": None,
        "mean_ci": None,
        "min": values.min(),
        "q1": q1,
        "median": median,
        "q3": q3,
        "max": values.max(),
        "skewness": None,
        "outliers": _outliers(values, 1.5),
        "normality": None,
    }
    if n < 2:
        return out
    sd = values.std(ddof=1)
    half = stats.t.ppf(1 - alpha / 2, n - 1) * sd / math.sqrt(n)
    out["sd"] = sd
    out["mean_ci"] = [values.mean() - half, values.mean() + half]
    if n >= 3 and np.ptp(values) > 0:
        out["skewness"] = stats.skew(values, bias=False)
        if n <= _SHAPIRO_MAX:
            shapiro = stats.shapiro(values)
            out["normality"] = {
                "test": "shapiro_wilk",
                "statistic": shapiro.statistic,
                "p_value": shapiro.pvalue,
            }
    return out


def _is_far_from_normal(values: np.ndarray, summary: dict[str, Any]) -> bool:
    skewness = summary.get("skewness")
    if skewness is not None and abs(skewness) > _STRONG_SKEW:
        return True
    return len(values) >= 5 and _outliers(values, 3.0) > 0


def _check_assumptions(
    method: str,
    samples: dict[str, np.ndarray],
    alpha: float,
) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    """Describe the samples and say which test suits them better, if any."""
    from scipy import stats

    summaries = {name: _describe(values, alpha) for name, values in samples.items()}
    far = [
        name
        for name, values in samples.items()
        if _is_far_from_normal(values, summaries[name])
    ]
    checks: dict[str, Any] = {"far_from_normal": far, "equal_variance": None}
    notes: list[dict[str, Any]] = []
    recommended = method
    unequal = False
    if len(samples) > 1 and all(len(values) >= 3 for values in samples.values()):
        levene = stats.levene(*samples.values(), center="median")
        checks["equal_variance"] = {
            "test": "brown_forsythe",
            "statistic": levene.statistic,
            "p_value": levene.pvalue,
        }
        unequal = bool(levene.pvalue < 0.05)
    if far and method in _RANK_COUNTERPART:
        recommended = _RANK_COUNTERPART[method]
        notes.append(
            _warning(
                "far_from_normal",
                "Strong skew or extreme outliers can dominate the means. "
                "Consider the recommended rank-based test, which asks whether "
                "one group tends to have larger values.",
                groups=far,
            )
        )
    elif unequal and method in _WELCH_COUNTERPART:
        recommended = _WELCH_COUNTERPART[method]
    if unequal and method in _WELCH_COUNTERPART:
        notes.append(
            _warning(
                "unequal_variance",
                "The groups differ in spread, which this test assumes they do not.",
            )
        )
    small = [name for name, values in samples.items() if len(values) < 10]
    if small:
        notes.append(
            _warning(
                "small_sample",
                "Fewer than 10 values: assumptions cannot be checked well and "
                "only large effects can be detected.",
                groups=small,
            )
        )
    return {"groups": summaries, "assumptions": checks}, recommended, notes


# ── Two samples ────────────────────────────────────────────────────────


def _mean_test(
    method: str, a: np.ndarray, b: np.ndarray, alternative: str, alpha: float
) -> dict[str, Any]:
    from scipy import stats

    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        raise _too_few(method)
    pooled = method == "student_t"
    result = stats.ttest_ind(a, b, equal_var=pooled, alternative=alternative)
    # The interval stays two-sided: it states the size of the difference.
    interval = stats.ttest_ind(a, b, equal_var=pooled).confidence_interval(1 - alpha)
    v1, v2 = a.var(ddof=1), b.var(ddof=1)
    difference = a.mean() - b.mean()
    if pooled:
        variance = ((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2)
    else:
        variance = (v1 + v2) / 2
    if not variance > 0:
        raise _no_variation()
    d = difference / math.sqrt(variance)
    if pooled:
        error = math.sqrt((n1 + n2) / (n1 * n2) + d**2 / (2 * (n1 + n2)))
    else:
        # Bonett (2008), which does not assume equal variances.
        error = math.sqrt(
            d**2 * (v1**2 / (n1 - 1) + v2**2 / (n2 - 1)) / (8 * variance**2)
            + (v1 / (n1 - 1) + v2 / (n2 - 1)) / variance
        )
    return {
        "statistic": {"name": "t", "value": result.statistic, "df": result.df},
        "p_value": result.pvalue,
        "estimate": {
            "name": "mean_difference",
            "value": difference,
            "ci": [interval.low, interval.high],
        },
        "effect_size": {
            "name": "cohens_d",
            "value": d,
            "ci": _around(d, error, alpha),
            "standardizer": "pooled_sd" if pooled else "average_sd",
        },
    }


def _mann_whitney(
    a: np.ndarray, b: np.ndarray, alternative: str, alpha: float
) -> dict[str, Any]:
    import numpy as np
    from scipy import stats

    n1, n2 = len(a), len(b)
    if n1 < 1 or n2 < 1:
        raise _too_few("mann_whitney")
    if np.ptp(np.concatenate([a, b])) == 0:
        raise _no_variation()
    result = stats.mannwhitneyu(a, b, alternative=alternative)
    superiority = result.statistic / (n1 * n2)
    delta = 2 * superiority - 1
    interval = None
    if n1 > 1 and n2 > 1 and 0 < superiority < 1:
        # DeLong's variance of P(a > b), on the logit scale to stay in range.
        both = stats.rankdata(np.concatenate([a, b]))
        over_b = (both[:n1] - stats.rankdata(a)) / n2
        over_a = 1 - (both[n1:] - stats.rankdata(b)) / n1
        error = math.sqrt(over_b.var(ddof=1) / n1 + over_a.var(ddof=1) / n2)
        slope = superiority * (1 - superiority)
        logit = math.log(superiority / (1 - superiority))
        interval = [
            math.tanh(limit / 2) for limit in _around(logit, error / slope, alpha)
        ]
    return {
        "statistic": {"name": "U", "value": result.statistic},
        "p_value": result.pvalue,
        "estimate": {
            "name": "median_difference",
            "value": np.median(a) - np.median(b),
            "ci": None,
        },
        # Equal to the rank-biserial correlation r of the two samples.
        "effect_size": {"name": "cliffs_delta", "value": delta, "ci": interval},
    }


def _paired_t(
    a: np.ndarray, b: np.ndarray, alternative: str, alpha: float
) -> dict[str, Any]:
    from scipy import stats

    n = len(a)
    if n < 2:
        raise _too_few("paired_t")
    differences = a - b
    sd = differences.std(ddof=1)
    if not sd > 0:
        raise _no_variation()
    result = stats.ttest_rel(a, b, alternative=alternative)
    interval = stats.ttest_rel(a, b).confidence_interval(1 - alpha)
    d = differences.mean() / sd
    return {
        "statistic": {"name": "t", "value": result.statistic, "df": result.df},
        "p_value": result.pvalue,
        "estimate": {
            "name": "mean_difference",
            "value": differences.mean(),
            "ci": [interval.low, interval.high],
        },
        "effect_size": {
            "name": "cohens_d",
            "value": d,
            "ci": _around(d, math.sqrt(1 / n + d**2 / (2 * n)), alpha),
            "standardizer": "sd_of_differences",
        },
    }


def _rank_biserial(differences: np.ndarray) -> float:
    import numpy as np
    from scipy import stats

    kept = differences[differences != 0]
    if not len(kept):
        return 0.0
    ranks = stats.rankdata(np.abs(kept))
    return float((ranks * np.sign(kept)).sum() / ranks.sum())


def _wilcoxon(
    a: np.ndarray, b: np.ndarray, alternative: str, alpha: float
) -> dict[str, Any]:
    import numpy as np
    from scipy import stats

    n = len(a)
    if n < 1:
        raise _too_few("wilcoxon")
    differences = a - b
    if not differences.any():
        raise _no_variation()
    result = stats.wilcoxon(differences, alternative=alternative)
    interval = None
    resamples = min(_BOOTSTRAP_RESAMPLES, _BOOTSTRAP_CELLS // n)
    if n >= 5 and resamples >= 200:
        # No simple formula exists. The fixed seed keeps the answer the same.
        rng = np.random.default_rng(0)
        values = [
            _rank_biserial(differences[rng.integers(0, n, n)])
            for _index in range(resamples)
        ]
        interval = list(np.quantile(values, [alpha / 2, 1 - alpha / 2]))
    return {
        "statistic": {"name": "W", "value": result.statistic},
        "p_value": result.pvalue,
        "zero_differences": int((differences == 0).sum()),
        "estimate": {
            "name": "median_of_differences",
            "value": np.median(differences),
            "ci": None,
        },
        "effect_size": {
            "name": "rank_biserial_r",
            "value": _rank_biserial(differences),
            "ci": interval,
            "ci_method": "bootstrap" if interval else None,
        },
    }


def _two_samples(
    method: str, a: np.ndarray, b: np.ndarray, alternative: str, alpha: float
) -> dict[str, Any]:
    if method == "mann_whitney":
        return _mann_whitney(a, b, alternative, alpha)
    if method == "paired_t":
        return _paired_t(a, b, alternative, alpha)
    if method == "wilcoxon":
        return _wilcoxon(a, b, alternative, alpha)
    return _mean_test(method, a, b, alternative, alpha)


# ── Three or more samples ──────────────────────────────────────────────


def _many_samples(
    method: str, samples: dict[str, np.ndarray], alpha: float
) -> dict[str, Any]:
    import numpy as np
    from scipy import stats

    groups = list(samples.values())
    everything = np.concatenate(groups)
    k, total = len(groups), len(everything)
    if method != "kruskal" and any(len(values) < 2 for values in groups):
        raise _too_few(method)
    if total <= k:
        raise _too_few(method)
    if np.ptp(everything) == 0:
        raise _no_variation()
    if method == "kruskal":
        result = stats.kruskal(*groups)
        return {
            "statistic": {"name": "H", "value": result.statistic, "df": k - 1},
            "p_value": result.pvalue,
            "effect_size": {
                "name": "epsilon_squared",
                "value": result.statistic / (total - 1),
                "ci": None,
            },
        }

    sizes = np.array([len(values) for values in groups], dtype=float)
    means = np.array([values.mean() for values in groups])
    within = sum(float(((values - values.mean()) ** 2).sum()) for values in groups)
    overall = float(((everything - everything.mean()) ** 2).sum())
    effect: dict[str, Any] = {
        "name": "eta_squared",
        "value": 1 - within / overall,
        "ci": None,
    }
    if method == "anova":
        if not within > 0:
            raise _no_variation()
        result = stats.f_oneway(*groups)
        df1, df2 = k - 1, total - k
        limits = _noncentrality(
            lambda nc: (
                float(stats.ncf.cdf(result.statistic, df1, df2, nc))
                if nc
                else float(stats.f.cdf(result.statistic, df1, df2))
            ),
            float(result.statistic) * df1,
            alpha,
        )
        effect["ci"] = [limit / (limit + total) for limit in limits]
        statistic, p_value, second = result.statistic, result.pvalue, float(df2)
    else:
        variances = np.array([values.var(ddof=1) for values in groups])
        if not (variances > 0).all():
            raise _no_variation()
        weights = sizes / variances
        share = weights / weights.sum()
        center = float((share * means).sum())
        lam = float(((1 - share) ** 2 / (sizes - 1)).sum())
        statistic = float((weights * (means - center) ** 2).sum()) / (k - 1)
        statistic /= 1 + 2 * (k - 2) * lam / (k**2 - 1)
        second = (k**2 - 1) / (3 * lam)
        p_value = float(stats.f.sf(statistic, k - 1, second))
    return {
        "statistic": {"name": "F", "value": statistic, "df": [k - 1, second]},
        "p_value": p_value,
        "effect_size": effect,
    }


def _compare_pairs(
    method: str, samples: dict[str, np.ndarray], alpha: float, correction: str
) -> dict[str, Any]:
    two_group = {
        "anova": "student_t",
        "welch_anova": "welch_t",
        "kruskal": "mann_whitney",
    }[method]
    rows: list[dict[str, Any]] = []
    for first, second in combinations(samples, 2):
        row: dict[str, Any] = {"first": first, "second": second}
        try:
            result = _two_samples(
                two_group, samples[first], samples[second], "two-sided", alpha
            )
        except _AnalysisError as exc:
            row.update({"p_value": None, "error": str(exc)})
        else:
            row["p_value"] = float(result["p_value"])
            row["estimate"] = result["estimate"]
            row["effect_size"] = result["effect_size"]
        rows.append(row)
    _add_adjusted(rows, correction, alpha)
    return {"method": two_group, "correction": correction, "pairs": rows}


def _add_adjusted(rows: list[dict[str, Any]], correction: str, alpha: float) -> None:
    tested = [
        row
        for row in rows
        if row["p_value"] is not None and math.isfinite(row["p_value"])
    ]
    adjusted = _adjust([row["p_value"] for row in tested], correction)
    for row, value in zip(tested, adjusted):
        row["p_adjusted"] = value
        row["significant"] = bool(value < alpha)


# ── Categories ─────────────────────────────────────────────────────────


def _chi_square(
    values: pd.Series, groups: pd.Series, alpha: float
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    import pandas as pd
    from scipy import stats

    for series in (values, groups):
        count = series.nunique()
        if not 2 <= count <= _MAX_CATEGORIES:
            raise _group_count("chi_square", f"2-{_MAX_CATEGORIES}", count)
    table = pd.crosstab(groups, values)
    counts = table.to_numpy()
    total = int(counts.sum())
    # The effect size leaves out the continuity correction of a 2x2 table.
    plain = stats.chi2_contingency(counts, correction=False)
    result = stats.chi2_contingency(counts)
    smaller = min(counts.shape) - 1
    limits = _noncentrality(
        lambda nc: (
            float(stats.ncx2.cdf(plain.statistic, plain.dof, nc))
            if nc
            else float(stats.chi2.cdf(plain.statistic, plain.dof))
        ),
        float(plain.statistic),
        alpha,
    )
    out: dict[str, Any] = {
        "statistic": {
            "name": "chi2",
            "value": result.statistic,
            "df": int(result.dof),
            "continuity_correction": counts.shape == (2, 2),
        },
        "p_value": result.pvalue,
        "effect_size": {
            "name": "cramers_v",
            "value": math.sqrt(plain.statistic / (total * smaller)),
            "ci": [min(1.0, math.sqrt(nc / (total * smaller))) for nc in limits],
        },
        "table": {
            "groups": list(table.index),
            "values": list(table.columns),
            "counts": counts.tolist(),
        },
        "assumptions": {
            "min_expected": result.expected_freq.min(),
            "share_expected_below_5": float((result.expected_freq < 5).mean()),
        },
    }
    if counts.shape == (2, 2):
        out["fisher_exact_p_value"] = stats.fisher_exact(counts).pvalue
    notes: list[dict[str, Any]] = []
    low = out["assumptions"]
    if low["share_expected_below_5"] > 0.2 or low["min_expected"] < 1:
        advice = (
            "Use fisher_exact_p_value instead."
            if counts.shape == (2, 2)
            else "Merge rare categories or collect more data."
        )
        notes.append(
            _warning(
                "low_expected_counts",
                "Expected counts are too small for the chi-square p-value. " + advice,
            )
        )
    return out, notes


# ── Actions ────────────────────────────────────────────────────────────


def _pair_up(
    df: pd.DataFrame, pair_column: str
) -> tuple[dict[str, np.ndarray], int, dict[str, int]]:
    """Line up the two values of each subject."""
    if df.duplicated(["pair", "group"]).any():
        raise _ArgumentError(
            _(
                "err.duplicate_pair",
                default="%(name)s appears more than once in the same group.",
            )
            % {"name": pair_column}
        )
    names = list(df["group"].unique())
    wide = df.pivot(index="pair", columns="group", values="value")
    complete = wide.dropna()
    samples = {name: complete[name].to_numpy(dtype=float) for name in names}
    return samples, len(complete), {"incomplete_pairs": len(wide) - len(complete)}


def _choose_method(series: pd.Series, paired: bool, group_count: int) -> str:
    if paired:
        return "paired_t"
    if _is_categorical(series):
        return "chi_square"
    return "welch_t" if group_count == 2 else "welch_anova"


_AUTO_REASONS = {
    "paired_t": "Two measurements of the same subjects.",
    "chi_square": "The value column holds categories.",
    "welch_t": "Numeric values in two groups. Welch's test does not assume "
    "equal variances.",
    "welch_anova": "Numeric values in three or more groups. Welch's test does "
    "not assume equal variances.",
    "pearson": "Default for numeric columns.",
}


def _run_test(df: pd.DataFrame, args: dict[str, Any], opts: dict[str, Any]) -> dict:
    import pandas as pd

    method, alpha = opts["method"], opts["alpha"]
    names = {key: get_str(args, key) for key in ("value_column", "group_column")}
    for key, name in names.items():
        if not name:
            raise _required(key, "test")
        _check_column(df, name)
    value_column, group_column = names["value_column"], names["group_column"]
    pair_column = get_str(args, "pair_column")
    if value_column == group_column:
        raise _invalid("group_column", group_column)
    if pair_column:
        _check_column(df, pair_column)
        if pair_column in (value_column, group_column):
            raise _invalid("pair_column", pair_column)
        if method not in ("auto", *_PAIRED):
            raise _invalid("pair_column", f"{pair_column} (method={method})")
    elif method in _PAIRED:
        raise _required("pair_column", method)

    groups = _labels(df[group_column])
    chosen = method
    if method == "auto":
        chosen = _choose_method(df[value_column], bool(pair_column), groups.nunique())
    if chosen == "chi_square":
        values = _labels(df[value_column])
    else:
        values = _numbers(df, value_column)
    columns = {"value": values, "group": groups}
    if pair_column:
        columns["pair"] = _labels(df[pair_column])
    # Building from the original index lines the columns up again.
    used = pd.DataFrame(columns, index=df.index).dropna()
    counts: dict[str, int] = {
        "rows": len(df),
        "excluded_missing": len(df) - len(used),
    }
    if used.empty:
        raise _too_few(value_column)
    notes: list[dict[str, Any]] = []
    lost = sorted(set(groups) - set(used["group"]))
    if lost:
        notes.append(
            _warning("empty_groups", "Groups without any usable value.", groups=lost)
        )

    if opts["alternative"] != "two-sided" and chosen not in _TWO_GROUP + _PAIRED:
        raise _invalid("alternative", f"{opts['alternative']} (method={chosen})")
    order = list(used["group"].unique())
    result: dict[str, Any] = {"action": "test", "method": chosen}
    if method == "auto":
        result["method_reason"] = _AUTO_REASONS[chosen]

    if chosen == "chi_square":
        outcome, more = _chi_square(used["value"], used["group"], alpha)
        recommended = chosen
        counts["n"] = len(used)
    else:
        two = chosen in _TWO_GROUP + _PAIRED
        if two and len(order) != 2:
            raise _group_count(chosen, "2", len(order))
        if not two and not 2 <= len(order) <= _MAX_GROUPS:
            raise _group_count(chosen, f"2-{_MAX_GROUPS}", len(order))
        if pair_column:
            samples, counts["n"], extra = _pair_up(used, pair_column)
            counts.update(extra)
            if counts["n"] < 2:
                raise _too_few(chosen)
            first, second = samples.values()
            shape, recommended, more = _check_assumptions(
                chosen, {"differences": first - second}, alpha
            )
            shape["groups"].update(
                {name: _describe(sample, alpha) for name, sample in samples.items()}
            )
        else:
            samples = {
                name: used.loc[used["group"] == name, "value"].to_numpy(dtype=float)
                for name in order
            }
            counts["n"] = len(used)
            shape, recommended, more = _check_assumptions(chosen, samples, alpha)
        if used["value"].nunique() == 2:
            more.append(
                _warning(
                    "two_distinct_values",
                    "The value column has only two different values. If they are "
                    "codes such as 0/1, use chi_square.",
                )
            )
        if two:
            outcome = _two_samples(
                chosen, *samples.values(), opts["alternative"], alpha
            )
            outcome["direction"] = f"{order[0]} - {order[1]}"
        else:
            outcome = _many_samples(chosen, samples, alpha)
            if len(order) > 2:
                outcome["pairwise"] = _compare_pairs(
                    chosen, samples, alpha, opts["correction"]
                )
        outcome.update(shape)
    if not math.isfinite(float(outcome["p_value"])):
        raise _no_variation()
    significant = bool(outcome["p_value"] < alpha)
    notes += more
    if not significant:
        notes.append(
            _warning(
                "not_significant",
                "This does not show that there is no difference. Look at the "
                "confidence interval for the differences that remain possible.",
            )
        )
    result.update(
        {
            "alternative": opts["alternative"],
            "alpha": alpha,
            "significant": significant,
            "counts": counts,
            **outcome,
            "recommended_method": recommended,
            "warnings": notes,
        }
    )
    return result


def _pick_columns(df: pd.DataFrame, args: dict[str, Any], action: str) -> list[str]:
    import pandas as pd

    asked = args.get("columns")
    if isinstance(asked, str):
        asked = [asked]
    if asked is not None and not isinstance(asked, list):
        raise _invalid("columns", asked)
    if not asked and action == "describe" and get_str(args, "value_column"):
        asked = [get_str(args, "value_column")]
    if asked:
        names = list(dict.fromkeys(str(name) for name in asked))
        for name in names:
            _check_column(df, name)
    else:
        group_column = get_str(args, "group_column")
        names = [
            name
            for index, name in enumerate(df.columns)
            if name != group_column
            and pd.api.types.is_numeric_dtype(df.dtypes.iloc[index])
            and not pd.api.types.is_bool_dtype(df.dtypes.iloc[index])
        ]
        for name in names:
            _check_column(df, name)
    fewest = 2 if action == "corr" else 1
    if not fewest <= len(names) <= _MAX_COLUMNS:
        raise _group_count(action, f"{fewest}-{_MAX_COLUMNS}", len(names))
    return names


def _run_describe(df: pd.DataFrame, args: dict[str, Any], opts: dict[str, Any]) -> dict:
    if opts["method"] != "auto":
        raise _invalid("method", f"{opts['method']} (action=describe)")
    alpha = opts["alpha"]
    group_column = get_str(args, "group_column")
    groups = None
    if group_column:
        groups = _labels(df[_check_column(df, group_column)])
        count = groups.nunique()
        if not 1 <= count <= _MAX_GROUPS:
            raise _group_count("describe", f"1-{_MAX_GROUPS}", count)
    rows: list[dict[str, Any]] = []
    for name in _pick_columns(df, args, "describe"):
        numbers = _numbers(df, name)
        parts = [(None, numbers)]
        if groups is not None:
            parts = [
                (label, numbers.loc[groups.index[groups == label]])
                for label in groups.unique()
            ]
        for label, part in parts:
            values = part.dropna().to_numpy(dtype=float)
            row: dict[str, Any] = {"column": name}
            if groups is not None:
                row["group"] = label
            row["missing"] = len(part) - len(values)
            row.update(_describe(values, alpha))
            rows.append(row)
    return {
        "action": "describe",
        "alpha": alpha,
        "counts": {
            "rows": len(df),
            "without_group": 0 if groups is None else len(df) - len(groups),
        },
        "columns": rows,
        "warnings": [],
    }


def _run_corr(df: pd.DataFrame, args: dict[str, Any], opts: dict[str, Any]) -> dict:
    import numpy as np
    from scipy import stats

    alpha = opts["alpha"]
    method = "pearson" if opts["method"] == "auto" else opts["method"]
    names = _pick_columns(df, args, "corr")
    numbers = {name: _numbers(df, name) for name in names}
    matrix = {name: {other: None for other in names} for name in names}
    rows: list[dict[str, Any]] = []
    for first, second in combinations(names, 2):
        x_all, y_all = numbers[first], numbers[second]
        kept = (x_all.notna() & y_all.notna()).to_numpy()
        x, y = x_all.to_numpy()[kept], y_all.to_numpy()[kept]
        n = len(x)
        row: dict[str, Any] = {"first": first, "second": second, "n": n}
        if n < 3:
            row.update({"r": None, "p_value": None, "error": str(_too_few(first))})
        elif np.ptp(x) == 0 or np.ptp(y) == 0:
            row.update({"r": None, "p_value": None, "error": str(_no_variation())})
        else:
            compute = stats.pearsonr if method == "pearson" else stats.spearmanr
            result = compute(x, y, alternative=opts["alternative"])
            r = float(result.statistic)
            interval = None
            if n > 3:
                # Fisher's z; Bonett and Wright (2000) for ranks.
                spread = 1.0 if method == "pearson" else 1 + r**2 / 2
                with np.errstate(divide="ignore"):
                    z = float(np.arctanh(r))
                interval = [
                    math.tanh(limit)
                    for limit in _around(z, math.sqrt(spread / (n - 3)), alpha)
                ]
            row.update({"r": r, "p_value": float(result.pvalue), "ci": interval})
            matrix[first][second] = matrix[second][first] = r
        rows.append(row)
    _add_adjusted(rows, opts["correction"], alpha)
    for name in names:
        matrix[name][name] = 1.0

    notes = [
        _warning(
            "not_causation",
            "A correlation does not show that one column influences the other.",
        )
    ]
    recommended = method
    far = []
    for name in names:
        values = numbers[name].dropna().to_numpy(dtype=float)
        if len(values) and _is_far_from_normal(values, _describe(values, alpha)):
            far.append(name)
    if far and method == "pearson":
        recommended = "spearman"
        notes.append(
            _warning(
                "far_from_normal",
                "Strong skew or extreme outliers can dominate pearson.",
                columns=far,
            )
        )
    result_out: dict[str, Any] = {"action": "corr", "method": method}
    if opts["method"] == "auto":
        result_out["method_reason"] = _AUTO_REASONS[method]
    result_out.update(
        {
            "alternative": opts["alternative"],
            "alpha": alpha,
            "correction": opts["correction"],
            "counts": {"rows": len(df)},
            "matrix": matrix,
            "pairs": rows,
            "recommended_method": recommended,
            "warnings": notes,
        }
    )
    return result_out


def _read_options(args: dict[str, Any], action: str) -> dict[str, Any]:
    allowed = {
        "method": ("auto", *(_CORR_METHODS if action == "corr" else _TEST_METHODS)),
        "alternative": ("two-sided", "less", "greater"),
        "correction": ("holm", "bh", "none"),
    }
    opts: dict[str, Any] = {}
    for key, choices in allowed.items():
        value = get_str(args, key) or choices[0]
        if value not in choices:
            raise _invalid(key, value)
        opts[key] = value
    alpha = args.get("alpha")
    try:
        opts["alpha"] = 0.05 if alpha is None else float(alpha)
    except (TypeError, ValueError):
        raise _invalid("alpha", alpha) from None
    if not 0 < opts["alpha"] < 1:
        raise _invalid("alpha", alpha)
    return opts


def _summary(result: dict[str, Any]) -> str:
    if result["action"] == "describe":
        return "describe: %d" % len(result["columns"])
    if result["action"] == "corr":
        return "%s: %d pairs" % (result["method"], len(result["pairs"]))
    statistic = result["statistic"]
    effect = result["effect_size"]
    return "%s: %s=%.4g, p=%.4g, %s=%.4g" % (
        result["method"],
        statistic["name"],
        statistic["value"],
        result["p_value"],
        effect["name"],
        effect["value"],
    )


def run_tool(args: dict[str, Any]) -> str:
    try:
        action = get_str(args, "action")
        runners = {"test": _run_test, "describe": _run_describe, "corr": _run_corr}
        if action not in runners:
            raise _invalid("action", action)
        opts = _read_options(args, action)
        _ensure_dependencies()
        with warnings.catch_warnings():
            # scipy reports poor data on stderr; the result says it instead.
            warnings.simplefilter("ignore")
            result = _clean(runners[action](_load(args.get("data")), args, opts))
        return make_std_response(True, _summary(result), result)
    except _ArgumentError as exc:
        return make_std_response(False, str(exc), status="invalid_args")
    except _AnalysisError as exc:
        return make_std_response(False, str(exc))
    except ModuleNotFoundError as exc:
        return make_std_response(
            False,
            _(
                "err.dependency",
                default="A required package is missing: %(error)s. Install it with: pip install numpy pandas scipy",
            )
            % {"error": exc},
        )
    except Exception as exc:
        return make_std_response(
            False,
            _("err.failed", default="The analysis failed: %(error)s")
            % {"error": f"{type(exc).__name__}: {exc}"},
        )
