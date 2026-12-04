"""Small, explicit statistical helpers for EDGE-SDN experiments."""
from __future__ import annotations

import numpy as np
from scipy import stats


def describe(values):
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    if not len(x):
        raise ValueError("at least one finite observation is required")
    mean = float(np.mean(x))
    sd = float(np.std(x, ddof=1)) if len(x) > 1 else 0.0
    half = float(stats.t.ppf(0.975, len(x) - 1) * sd / np.sqrt(len(x))) if len(x) > 1 else float("nan")
    return {"n": int(len(x)), "mean": mean, "std": sd,
            "ci95_low": mean - half, "ci95_high": mean + half}


def holm_correction(p_values):
    p = np.asarray(p_values, dtype=float)
    if np.any((p < 0) | (p > 1)):
        raise ValueError("p-values must be within [0, 1]")
    m = len(p)
    order = np.argsort(p)
    adjusted = np.empty(m, dtype=float)
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, (m - rank) * p[idx])
        adjusted[idx] = min(1.0, running)
    return adjusted


def paired_wilcoxon(left, right):
    a, b = np.asarray(left, dtype=float), np.asarray(right, dtype=float)
    if a.shape != b.shape or a.ndim != 1:
        raise ValueError("paired inputs must be one-dimensional and equally sized")
    d = a - b
    d = d[np.isfinite(d)]
    if not len(d):
        raise ValueError("at least one finite pair is required")
    result = stats.wilcoxon(d, alternative="two-sided", method="auto")
    sd = float(np.std(d, ddof=1)) if len(d) > 1 else 0.0
    dz = float(np.mean(d) / sd) if sd > 0 else (float("inf") if np.mean(d) > 0 else float("-inf") if np.mean(d) < 0 else 0.0)
    ranks = stats.rankdata(np.abs(d))
    pos, neg = float(ranks[d > 0].sum()), float(ranks[d < 0].sum())
    denom = pos + neg
    return {"n": int(len(d)), "statistic": float(result.statistic), "p_value": float(result.pvalue),
            "mean_difference": float(np.mean(d)), "cohen_dz": dz,
            "rank_biserial": float((pos - neg) / denom) if denom else 0.0}


def spearman_correlation(x, y):
    a, b = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if a.shape != b.shape:
        raise ValueError("Spearman inputs must have equal shapes")
    valid = np.isfinite(a) & np.isfinite(b)
    result = stats.spearmanr(a, b, nan_policy="omit")
    return {"n": int(valid.sum()),
            "rho": float(result.statistic), "p_value": float(result.pvalue)}


def friedman_test(conditions):
    arrays = [np.asarray(c, dtype=float) for c in conditions]
    if len(arrays) < 3 or any(a.ndim != 1 for a in arrays) or len({len(a) for a in arrays}) != 1:
        raise ValueError("Friedman test requires at least three equally sized related conditions")
    matrix = np.column_stack(arrays)
    matrix = matrix[np.isfinite(matrix).all(axis=1)]
    if len(matrix) < 2:
        raise ValueError("at least two complete related blocks are required")
    result = stats.friedmanchisquare(*(matrix[:, i] for i in range(matrix.shape[1])))
    w = float(result.statistic / (len(matrix) * (matrix.shape[1] - 1)))
    return {"n": int(len(matrix)), "conditions": int(matrix.shape[1]),
            "statistic": float(result.statistic), "p_value": float(result.pvalue), "kendalls_w": w}
