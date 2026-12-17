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
    if len(x) == 1:
        ci95_low = ci95_high = None
    else:
        half = float(stats.t.ppf(0.975, len(x) - 1) * sd / np.sqrt(len(x)))
        ci95_low, ci95_high = mean - half, mean + half
    return {"n": int(len(x)), "mean": mean, "std": sd,
            "ci95_low": ci95_low, "ci95_high": ci95_high}


def mean(values):
    return float(describe(values)["mean"])


def std(values, ddof=1):
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    if not len(x):
        raise ValueError("at least one finite observation is required")
    return float(np.std(x, ddof=ddof))


def mean_t_ci95(values):
    """95% t interval for a sample mean. With five seeds the dof are 4."""
    result = describe(values)
    if result["ci95_low"] is None:
        return (None, None)
    return (float(result["ci95_low"]), float(result["ci95_high"]))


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


def paired_effect_sizes(left, right):
    """Paired Cohen dz and Hedges gz (small-sample correction)."""
    a, b = np.asarray(left, dtype=float), np.asarray(right, dtype=float)
    if a.shape != b.shape or a.ndim != 1:
        raise ValueError("paired inputs must be one-dimensional and equally sized")
    d = a[np.isfinite(a) & np.isfinite(b)] - b[np.isfinite(a) & np.isfinite(b)]
    if not len(d):
        raise ValueError("at least one finite pair is required")
    sd = float(np.std(d, ddof=1)) if len(d) > 1 else 0.0
    dz = float(np.mean(d) / sd) if sd > 0 else (float("inf") if np.mean(d) > 0 else
                                                float("-inf") if np.mean(d) < 0 else 0.0)
    correction = 1.0
    n = len(d)
    if n > 2:
        correction = 1.0 - (3.0 / (4.0 * n - 1.0))
    return {"cohen_dz": dz, "hedges_gz": dz * correction}


def wilson_interval(successes, trials, alpha=0.05):
    successes = int(successes)
    trials = int(trials)
    if trials < 0 or successes < 0 or successes > trials:
        raise ValueError("successes must be between 0 and trials")
    if trials == 0:
        return (None, None)
    z = float(stats.norm.ppf(1.0 - alpha / 2.0))
    phat = successes / trials
    den = 1.0 + z * z / trials
    center = (phat + z * z / (2.0 * trials)) / den
    half = z * np.sqrt(phat * (1.0 - phat) / trials + z * z / (4.0 * trials * trials)) / den
    return (float(center - half), float(center + half))


def spearman_correlation(x, y):
    a, b = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if a.shape != b.shape or a.ndim != 1:
        raise ValueError("Spearman inputs must be equally sized one-dimensional arrays")
    valid = np.isfinite(a) & np.isfinite(b)
    a, b = a[valid], b[valid]
    if len(a) < 2 or np.all(a == a[0]) or np.all(b == b[0]):
        return {"n": int(len(a)), "rho": None, "p_value": None}
    result = stats.spearmanr(a, b)
    rho = float(result.statistic)
    p_value = float(result.pvalue)
    return {"n": int(len(a)),
            "rho": rho if np.isfinite(rho) else None,
            "p_value": p_value if np.isfinite(p_value) else None}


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


def friedman_posthoc_holm(conditions, labels=None):
    """All pairwise Wilcoxon post-hoc comparisons for k conditions, Holm-adjusted."""
    arrays = [np.asarray(c, dtype=float) for c in conditions]
    if len(arrays) < 3 or any(a.ndim != 1 for a in arrays) or len({len(a) for a in arrays}) != 1:
        raise ValueError("Friedman post-hoc requires at least three equally sized conditions")
    k = len(arrays)
    names = list(labels) if labels is not None else [str(i) for i in range(k)]
    if len(names) != k:
        raise ValueError("labels must have one entry per condition")
    pairs = []
    raw = []
    for i in range(k):
        for j in range(i + 1, k):
            result = paired_wilcoxon(arrays[i], arrays[j])
            pairs.append((i, j, names[i], names[j]))
            raw.append(result["p_value"])
    adjusted = holm_correction(raw)
    output = []
    for index, ((i, j, left, right), p_value) in enumerate(zip(pairs, raw)):
        comparison = paired_wilcoxon(arrays[i], arrays[j])
        output.append({"left": left, "right": right,
                       "p_value": float(p_value),
                       "p_value_holm": float(adjusted[index]),
                       "statistic": comparison["statistic"],
                       "mean_difference": comparison["mean_difference"],
                       "rank_biserial": comparison["rank_biserial"]})
    return output
