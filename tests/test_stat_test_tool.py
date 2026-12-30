"""stat_test: results are checked against published examples (R datasets)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("scipy")
np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")

from uagent.tools import stat_test_tool as tool  # noqa: E402

# R: datasets::sleep
_SLEEP = pd.DataFrame(
    {
        "extra": [0.7, -1.6, -0.2, -1.2, -0.1, 3.4, 3.7, 0.8, 0.0, 2.0]
        + [1.9, 0.8, 1.1, 0.1, -0.1, 4.4, 5.5, 1.6, 4.6, 3.4],
        "drug": [1] * 10 + [2] * 10,
        "id": list(range(1, 11)) * 2,
    }
)
# R: datasets::PlantGrowth
_PLANTS = pd.DataFrame(
    {
        "weight": [4.17, 5.58, 5.18, 6.11, 4.50, 4.61, 5.17, 4.53, 5.33, 5.14]
        + [4.81, 4.17, 4.41, 3.59, 5.87, 3.83, 6.03, 4.89, 4.32, 4.69]
        + [6.31, 5.12, 5.54, 5.50, 5.37, 5.29, 4.92, 6.15, 5.80, 5.26],
        "group": ["ctrl"] * 10 + ["trt1"] * 10 + ["trt2"] * 10,
    }
)
# R: datasets::mtcars
_CARS = pd.DataFrame(
    {
        "mpg": [21.0, 21.0, 22.8, 21.4, 18.7, 18.1, 14.3, 24.4, 22.8, 19.2, 17.8]
        + [16.4, 17.3, 15.2, 10.4, 10.4, 14.7, 32.4, 30.4, 33.9, 21.5, 15.5]
        + [15.2, 13.3, 19.2, 27.3, 26.0, 30.4, 15.8, 19.7, 15.0, 21.4],
        "wt": [2.620, 2.875, 2.320, 3.215, 3.440, 3.460, 3.570, 3.190, 3.150]
        + [3.440, 3.440, 4.070, 3.730, 3.780, 5.250, 5.424, 5.345, 2.200]
        + [1.615, 1.835, 2.465, 3.520, 3.435, 3.840, 3.845, 1.935, 2.140]
        + [1.513, 3.170, 2.770, 3.570, 2.780],
    }
)


def _run(df: Any, **args: Any) -> dict[str, Any]:
    data = df if isinstance(df, str) else df.to_json(orient="split", index=False)
    return json.loads(tool.run_tool({"data": data, **args}))


def _test(df: Any, value: str, group: str, **args: Any) -> dict[str, Any]:
    out = _run(df, action="test", value_column=value, group_column=group, **args)
    assert out["ok"], out
    return out["d"]


def _codes(result: dict[str, Any]) -> set[str]:
    return {item["code"] for item in result["warnings"]}


def test_auto_uses_welch_for_two_groups() -> None:
    out = _test(_SLEEP, "extra", "drug")
    assert out["method"] == "welch_t"
    assert out["direction"] == "1 - 2"
    assert out["statistic"]["value"] == pytest.approx(-1.8608, abs=1e-4)
    assert out["statistic"]["df"] == pytest.approx(17.776, abs=1e-3)
    assert out["p_value"] == pytest.approx(0.07939, abs=1e-5)
    assert out["estimate"]["ci"] == pytest.approx([-3.3654832, 0.2054832], abs=1e-4)
    assert out["significant"] is False
    assert "not_significant" in _codes(out)
    low, high = out["effect_size"]["ci"]
    assert low < out["effect_size"]["value"] < high


def test_student_t() -> None:
    out = _test(_SLEEP, "extra", "drug", method="student_t")
    assert out["statistic"]["df"] == 18
    assert out["p_value"] == pytest.approx(0.07919, abs=1e-5)
    assert out["effect_size"]["value"] == pytest.approx(-0.8322, abs=1e-4)


def test_pairs_are_matched_by_the_pair_column_not_by_order() -> None:
    shuffled = _SLEEP.sample(frac=1, random_state=3).sort_values("drug", kind="stable")
    out = _test(shuffled, "extra", "drug", pair_column="id")
    assert out["method"] == "paired_t"
    assert out["statistic"]["value"] == pytest.approx(-4.0621, abs=1e-4)
    assert out["p_value"] == pytest.approx(0.002833, abs=1e-6)
    assert out["estimate"]["ci"] == pytest.approx([-2.4598858, -0.7001142], abs=1e-4)


def test_incomplete_pairs_are_left_out_and_counted() -> None:
    df = _SLEEP.copy()
    df.loc[0, "extra"] = None
    out = _test(df, "extra", "drug", pair_column="id")
    assert out["counts"] == {
        "rows": 20,
        "excluded_missing": 1,
        "n": 9,
        "incomplete_pairs": 1,
    }


def test_wilcoxon_is_repeatable() -> None:
    first = _test(_SLEEP, "extra", "drug", pair_column="id", method="wilcoxon")
    again = _test(_SLEEP, "extra", "drug", pair_column="id", method="wilcoxon")
    assert first == again
    # Every nonzero difference has the same sign.
    assert first["effect_size"]["value"] == -1
    assert first["zero_differences"] == 1
    assert first["significant"] is True


def test_duplicate_pairs_are_refused() -> None:
    df = _SLEEP.assign(id=[1, 1] + list(range(3, 11)) + list(range(1, 11)))
    out = _run(
        df,
        action="test",
        value_column="extra",
        group_column="drug",
        pair_column="id",
    )
    assert out["st"] == "args"


def test_mann_whitney_effect_matches_a_direct_count() -> None:
    out = _test(_SLEEP, "extra", "drug", method="mann_whitney")
    a = _SLEEP.extra[:10].to_numpy()
    b = _SLEEP.extra[10:].to_numpy()
    direct = float(np.sign(a[:, None] - b[None, :]).mean())
    assert out["effect_size"]["value"] == pytest.approx(direct)
    assert out["p_value"] == pytest.approx(0.06933, abs=1e-5)
    low, high = out["effect_size"]["ci"]
    assert -1 <= low < direct < high <= 1


def test_the_interval_of_cliffs_delta_covers_the_true_value() -> None:
    rng = np.random.default_rng(1)
    true = 2 * 0.7602499 - 1  # P(a > b) for normal values one sd apart
    covered = 0
    for _index in range(400):
        result = tool._mann_whitney(
            rng.normal(1, 1, 25), rng.normal(0, 1, 40), "two-sided", 0.05
        )
        low, high = result["effect_size"]["ci"]
        covered += low <= true <= high
    assert 0.92 <= covered / 400 <= 0.98


@pytest.mark.parametrize(
    ("method", "statistic", "p_value"),
    [
        ("anova", 4.846, 0.01591),
        ("auto", 5.181, 0.01739),
        ("kruskal", 7.9882, 0.01842),
    ],
)
def test_three_groups(method: str, statistic: float, p_value: float) -> None:
    out = _test(_PLANTS, "weight", "group", method=method)
    assert out["statistic"]["value"] == pytest.approx(statistic, abs=1e-3)
    assert out["p_value"] == pytest.approx(p_value, abs=1e-5)
    pairs = out["pairwise"]["pairs"]
    assert [(p["first"], p["second"]) for p in pairs] == [
        ("ctrl", "trt1"),
        ("ctrl", "trt2"),
        ("trt1", "trt2"),
    ]
    assert all(p["p_adjusted"] >= p["p_value"] for p in pairs)


def test_anova_effect_size() -> None:
    effect = _test(_PLANTS, "weight", "group", method="anova")["effect_size"]
    assert effect["value"] == pytest.approx(0.2641, abs=1e-4)
    low, high = effect["ci"]
    assert 0 <= low < effect["value"] < high < 1


def test_auto_uses_chi_square_for_categories() -> None:
    # Agresti (2007), p. 39: party by gender.
    rows = []
    for gender, counts in {"F": (762, 327, 468), "M": (484, 239, 477)}.items():
        for party, count in zip(("Dem", "Ind", "Rep"), counts):
            rows += [(gender, party)] * count
    out = _test(pd.DataFrame(rows, columns=["gender", "party"]), "party", "gender")
    assert out["method"] == "chi_square"
    assert out["statistic"]["value"] == pytest.approx(30.07, abs=1e-2)
    assert out["statistic"]["df"] == 2
    assert out["p_value"] == pytest.approx(2.954e-07, rel=1e-3)
    assert out["table"]["counts"] == [[762, 327, 468], [484, 239, 477]]


def test_small_table_points_to_fisher() -> None:
    df = pd.DataFrame({"g": list("aaaabbbb"), "v": list("xxxyxyyy")})
    out = _test(df, "v", "g")
    # The lady tasting tea.
    assert out["fisher_exact_p_value"] == pytest.approx(0.4857, abs=1e-4)
    assert "low_expected_counts" in _codes(out)


def test_strong_outlier_recommends_ranks_but_keeps_the_method() -> None:
    df = pd.DataFrame(
        {
            "v": [1, 2, 3, 4, 5, 6, 7, 900, 2, 3, 4, 5, 6, 7, 8, 9],
            "g": [0] * 8 + [1] * 8,
        }
    )
    out = _test(df, "v", "g")
    assert out["method"] == "welch_t"
    assert out["recommended_method"] == "mann_whitney"
    assert out["assumptions"]["far_from_normal"] == ["0"]


def test_unequal_spread_recommends_welch() -> None:
    rng = np.random.default_rng(0)
    df = pd.DataFrame(
        {
            "v": np.concatenate([rng.normal(0, 1, 40), rng.normal(0, 8, 40)]),
            "g": ["a"] * 40 + ["b"] * 40,
        }
    )
    out = _test(df, "v", "g", method="student_t")
    assert out["recommended_method"] == "welch_t"
    assert "unequal_variance" in _codes(out)


def test_direction_of_one_sided_tests() -> None:
    less = _test(_SLEEP, "extra", "drug", alternative="less")
    greater = _test(_SLEEP, "extra", "drug", alternative="greater")
    assert less["p_value"] == pytest.approx(0.07939 / 2, abs=1e-5)
    assert less["p_value"] + greater["p_value"] == pytest.approx(1)
    # The interval describes the difference and stays two-sided.
    assert None not in less["estimate"]["ci"]


@pytest.mark.parametrize(
    ("correction", "expected"),
    [
        ("holm", [0.03, 0.06, 0.06, 0.02]),
        ("bh", [0.02, 0.04, 0.04, 0.02]),
        ("none", [0.01, 0.04, 0.03, 0.005]),
    ],
)
def test_corrections(correction: str, expected: list[float]) -> None:
    # R: p.adjust(c(0.01, 0.04, 0.03, 0.005), method)
    assert tool._adjust([0.01, 0.04, 0.03, 0.005], correction) == pytest.approx(
        expected
    )


def test_pearson() -> None:
    out = _run(_CARS, action="corr")["d"]
    (pair,) = out["pairs"]
    assert pair["r"] == pytest.approx(-0.8676594, abs=1e-6)
    assert pair["ci"] == pytest.approx([-0.9338264, -0.7440872], abs=1e-5)
    assert pair["p_value"] == pytest.approx(1.294e-10, rel=1e-3)
    assert out["matrix"]["mpg"]["wt"] == out["matrix"]["wt"]["mpg"] == pair["r"]


def test_spearman() -> None:
    out = _run(_CARS, action="corr", method="spearman")["d"]
    assert out["pairs"][0]["r"] == pytest.approx(-0.886422, abs=1e-6)


def test_corr_with_a_constant_column_keeps_the_other_pairs() -> None:
    out = _run(_CARS.assign(same=1), action="corr")["d"]
    by_pair = {(p["first"], p["second"]): p for p in out["pairs"]}
    assert by_pair[("mpg", "same")]["r"] is None
    assert by_pair[("mpg", "wt")]["p_adjusted"] == by_pair[("mpg", "wt")]["p_value"]


def test_describe_by_group() -> None:
    df = _PLANTS.copy()
    df.loc[0, "weight"] = None
    rows = _run(df, action="describe", group_column="group")["d"]["columns"]
    assert [(r["group"], r["n"], r["missing"]) for r in rows] == [
        ("ctrl", 9, 1),
        ("trt1", 10, 0),
        ("trt2", 10, 0),
    ]
    # R: shapiro.test(PlantGrowth$weight[PlantGrowth$group == "trt1"])
    assert rows[1]["normality"]["statistic"] == pytest.approx(0.93041, abs=1e-5)
    assert rows[1]["normality"]["p_value"] == pytest.approx(0.4519, abs=1e-4)
    assert rows[1]["mean"] == pytest.approx(4.661)


def test_csv_input_with_one_or_more_columns(tmp_path: Path) -> None:
    several = tmp_path / "several.csv"
    _SLEEP.to_csv(several, index=False)
    assert _test(str(several), "extra", "drug")["counts"]["n"] == 20
    single = tmp_path / "single.csv"
    _SLEEP[["extra"]].to_csv(single, index=False)
    assert _run(str(single), action="describe")["d"]["columns"][0]["n"] == 20


@pytest.mark.parametrize(
    "args",
    [
        {"action": "nothing"},
        {"action": "test"},
        {"action": "test", "value_column": "extra"},
        {"action": "test", "value_column": "missing", "group_column": "drug"},
        {"action": "test", "value_column": "drug", "group_column": "drug"},
        {"action": "test", "method": "pearson"},
        {"action": "test", "method": "paired_t", **{"group_column": "drug"}},
        {"action": "corr", "method": "welch_t"},
        {"action": "corr", "columns": ["extra"]},
        {"action": "describe", "alpha": 1},
        {"action": "describe", "alpha": "x"},
        {"action": "describe", "alpha": math.nan},
    ],
)
def test_bad_arguments_are_reported(args: dict[str, Any]) -> None:
    out = _run(_SLEEP, **args)
    assert (out["ok"], out["st"]) == (False, "args")
    assert out["msg"]


def test_two_group_tests_refuse_three_groups() -> None:
    out = _run(
        _PLANTS,
        action="test",
        value_column="weight",
        group_column="group",
        method="welch_t",
    )
    assert out["st"] == "args"
    assert "3" in out["msg"]


def test_a_stray_mark_is_reported_instead_of_changing_the_test() -> None:
    df = _SLEEP.astype({"extra": object})
    df.loc[0, "extra"] = "-"
    out = _run(df, action="test", value_column="extra", group_column="drug")
    assert out["st"] == "args"
    assert "1" in out["msg"]


@pytest.mark.parametrize(
    "method", ["student_t", "welch_t", "mann_whitney", "anova", "kruskal", "auto"]
)
def test_values_that_do_not_vary_are_an_error(method: str) -> None:
    df = pd.DataFrame({"v": [1.0] * 6, "g": list("aaabbb")})
    out = _run(df, action="test", value_column="v", group_column="g", method=method)
    assert (out["ok"], out["st"]) == (False, "err")


def test_the_output_is_strict_json() -> None:
    df = pd.DataFrame({"a": [1.0, 2.0, None], "b": [1.0, None, 3.0]})
    text = tool.run_tool(
        {"action": "corr", "data": df.to_json(orient="split", index=False)}
    )

    def refuse(name: str) -> None:
        raise AssertionError(name)

    assert json.loads(text, parse_constant=refuse)["ok"] is True
