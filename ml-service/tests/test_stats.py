import numpy as np

from experiments.lib.stats import (describe, friedman_test, holm_correction,
                                   paired_wilcoxon, spearman_correlation)


def test_describe_known_sample_and_t_interval():
    result = describe([1, 2, 3, 4, 5])
    assert result["n"] == 5
    assert result["mean"] == 3
    assert result["std"] == np.sqrt(2.5)
    assert np.isclose(result["ci95_low"], 1.0367568, atol=1e-6)
    assert np.isclose(result["ci95_high"], 4.9632432, atol=1e-6)


def test_holm_correction_known_values():
    assert np.allclose(holm_correction([0.01, 0.04, 0.03]), [0.03, 0.06, 0.06])


def test_paired_wilcoxon_reports_effect_size():
    result = paired_wilcoxon([1, 2, 3, 4, 5], [2, 3, 4, 5, 6])
    assert result["n"] == 5
    assert result["p_value"] > 0
    assert result["cohen_dz"] == -np.inf
    assert result["rank_biserial"] == -1


def test_spearman_and_friedman_known_ordering():
    assert spearman_correlation([1, 2, 3, 4], [4, 3, 2, 1])["rho"] == -1
    result = friedman_test([[1, 2, 3, 4], [2, 3, 4, 5], [4, 5, 6, 7]])
    assert result["n"] == 4
    assert result["conditions"] == 3
    assert result["kendalls_w"] == 1
