import json

import pytest

from experiments.lib.stats import describe, spearman_correlation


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
