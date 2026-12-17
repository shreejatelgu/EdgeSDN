import json

import numpy as np
import pytest
from scipy import stats as scipy_stats
from statsmodels.stats.proportion import proportion_confint

from experiments.lib.stats import (
    describe,
    friedman_posthoc_holm,
    friedman_test,
    holm_correction,
    mean,
    mean_t_ci95,
    paired_effect_sizes,
    paired_wilcoxon,
    spearman_correlation,
    std,
    wilson_interval,
)


def test_describe_matches_known_mean_and_t_confidence_interval():
    result = describe([1, 2, 3])

    assert result["n"] == 3
    assert result["mean"] == pytest.approx(2)
    assert result["std"] == pytest.approx(1)
    assert result["ci95_low"] == pytest.approx(-0.4841377, rel=1e-6)
    assert result["ci95_high"] == pytest.approx(4.4841377, rel=1e-6)


def test_single_observation_has_no_confidence_interval_and_is_json_safe():
    result = describe([7])

    assert result == {
        "n": 1,
        "mean": 7,
        "std": 0,
        "ci95_low": None,
        "ci95_high": None,
    }
    json.dumps(result, allow_nan=False)


def test_spearman_two_observations_preserves_rho_without_nonfinite_p_value():
    result = spearman_correlation([1, 2], [1, 3])

    assert result == {"n": 2, "rho": pytest.approx(1), "p_value": None}
    json.dumps(result, allow_nan=False)


def test_spearman_omits_nonfinite_pairs_and_handles_constant_values():
    assert spearman_correlation([1, float("nan"), 3], [3, 2, 1]) == {
        "n": 2,
        "rho": pytest.approx(-1),
        "p_value": None,
    }
    assert spearman_correlation([1, 1, 1], [1, 2, 3]) == {
        "n": 3,
        "rho": None,
        "p_value": None,
    }


def test_mean_std_and_five_seed_t_ci_warn_of_four_dof():
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    ci = mean_t_ci95(values)
    expected = scipy_stats.t.interval(0.95, 4, loc=np.mean(values), scale=np.std(values, ddof=1) / np.sqrt(5))

    assert mean(values) == pytest.approx(3.0)
    assert std(values) == pytest.approx(np.std(values, ddof=1))
    assert ci == pytest.approx(expected)


def test_paired_wilcoxon_matches_scipy_hand_example():
    left = [8, 7, 6, 5]
    right = [6, 5, 5, 3]
    result = paired_wilcoxon(left, right)
    ref = scipy_stats.wilcoxon(np.asarray(left) - np.asarray(right), alternative="two-sided", method="auto")

    assert result["n"] == 4
    assert result["statistic"] == pytest.approx(ref.statistic)
    assert result["p_value"] == pytest.approx(ref.pvalue)
    assert result["mean_difference"] == pytest.approx(1.75)
    assert result["rank_biserial"] == pytest.approx(1.0)


def test_holm_correction_matches_statsmodels_multipletests():
    from statsmodels.stats.multitest import multipletests
    p = [0.01, 0.04, 0.03]

    assert holm_correction(p) == pytest.approx(multipletests(p, method="holm")[1])


def test_spearman_matches_scipy():
    x = [10, 20, 30, 40, 50]
    y = [1, 4, 9, 16, 25]
    result = spearman_correlation(x, y)
    ref = scipy_stats.spearmanr(x, y)

    assert result["rho"] == pytest.approx(ref.statistic)
    assert result["p_value"] == pytest.approx(ref.pvalue)


def test_friedman_matches_scipy_for_six_modes():
    conditions = [
        [1, 2, 3, 4, 5],
        [2, 3, 4, 5, 6],
        [3, 4, 5, 6, 7],
        [4, 5, 6, 7, 8],
        [5, 6, 7, 8, 9],
        [6, 7, 8, 9, 10],
    ]
    result = friedman_test(conditions)
    ref = scipy_stats.friedmanchisquare(*conditions)

    assert result["n"] == 5
    assert result["conditions"] == 6
    assert result["statistic"] == pytest.approx(ref.statistic)
    assert result["p_value"] == pytest.approx(ref.pvalue)


def test_friedman_posthoc_has_holm_adjusted_six_mode_pairs():
    conditions = [
        [1, 2, 3, 4],
        [2, 3, 4, 5],
        [3, 4, 5, 6],
        [4, 5, 6, 7],
        [5, 6, 7, 8],
        [6, 7, 8, 9],
    ]
    pairs = friedman_posthoc_holm(conditions, ["m0", "m1", "m2", "m3", "m4", "m5"])

    assert len(pairs) == 15
    assert all("p_value_holm" in pair for pair in pairs)
    assert all(0 <= pair["p_value_holm"] <= 1 for pair in pairs)


def test_paired_effect_sizes_are_hand_computable():
    result = paired_effect_sizes([2, 4, 6], [1, 2, 3])

    assert result["cohen_dz"] == pytest.approx(2.0, rel=1e-6)
    assert result["hedges_gz"] == pytest.approx(result["cohen_dz"] * (1 - 3 / 11), rel=1e-6)


def test_wilson_interval_matches_statsmodels():
    for successes, trials in [(0, 10), (5, 10), (10, 10)]:
        result = wilson_interval(successes, trials)
        ref_low, ref_high = proportion_confint(successes, trials, alpha=0.05, method="wilson")
        assert result == pytest.approx((ref_low, ref_high), rel=1e-6)
