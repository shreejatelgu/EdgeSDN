"""Reproducible, time-aware preprocessing for CESNET institution traffic data.

Input is a TS-Zoo exported frame with ``ts_id``, ``id_time`` and the original
metric columns. ``n_bytes`` is bytes observed during a 10-minute interval, not
link utilization. No missing interval is silently converted to zero.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

EXPECTED_COLUMNS = {"ts_id", "id_time", "n_bytes", "n_packets", "n_flows"}


def inspect_frame(frame: pd.DataFrame) -> dict:
    missing = sorted(EXPECTED_COLUMNS - set(frame.columns))
    if missing:
        raise ValueError(f"Missing required columns: {missing}")
    times = pd.to_datetime(frame["id_time"], utc=True, errors="coerce", format="mixed")
    if times.isna().any():
        raise ValueError("id_time contains values that cannot be parsed as UTC")
    metrics = [c for c in frame.columns if c not in {"ts_id", "id_time"}]
    return {
        "rows": int(len(frame)),
        "series": int(frame.ts_id.nunique()),
        "time_min_utc": times.min().isoformat() if len(times) else None,
        "time_max_utc": times.max().isoformat() if len(times) else None,
        "duplicate_series_timestamps": int(frame.duplicated(["ts_id", "id_time"]).sum()),
        "metrics": {
            c: {"dtype": str(frame[c].dtype), "missing": int(frame[c].isna().sum()),
                "minimum": _finite_stat(frame[c], "min"), "maximum": _finite_stat(frame[c], "max")}
            for c in metrics
        },
        "source_measurement_note": "n_bytes is aggregate bytes per sampled interval, not utilization.",
    }


def _finite_stat(series: pd.Series, method: str):
    numeric = pd.to_numeric(series, errors="coerce")
    numeric = numeric[np.isfinite(numeric)]
    return float(getattr(numeric, method)()) if len(numeric) else None


def normalize_frame(frame: pd.DataFrame) -> pd.DataFrame:
    inspect_frame(frame)
    out = frame.copy()
    out["id_time"] = pd.to_datetime(out.id_time, utc=True, format="mixed")
    for col in ("n_bytes", "n_packets", "n_flows"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    if out.duplicated(["ts_id", "id_time"]).any():
        raise ValueError("Duplicate (ts_id, id_time) rows: resolve using documented source semantics")
    if (out[["n_bytes", "n_packets", "n_flows"]].dropna() < 0).any().any():
        raise ValueError("Negative traffic counters found")
    return out.sort_values(["ts_id", "id_time"], kind="stable").reset_index(drop=True)


def split_series(frame: pd.DataFrame, train_fraction: float = .70,
                 validation_fraction: float = .15, purge_steps: int = 0,
                 normalized: bool = False) -> dict[str, pd.DataFrame]:
    """Split chronologically per series; no sample/window crosses boundaries."""
    if not (0 < train_fraction < 1 and 0 < validation_fraction < 1 and
            train_fraction + validation_fraction < 1):
        raise ValueError("Invalid chronological split fractions")
    if purge_steps < 0: raise ValueError("purge_steps cannot be negative")
    parts = {"train": [], "validation": [], "test": []}
    ordered=frame if normalized else normalize_frame(frame)
    for _, group in ordered.groupby("ts_id", sort=False):
        n = len(group)
        a, b = int(n * train_fraction), int(n * (train_fraction + validation_fraction))
        parts["train"].append(group.iloc[:max(0,a-purge_steps)])
        parts["validation"].append(group.iloc[min(n,a+purge_steps):max(min(n,a+purge_steps),b-purge_steps)])
        parts["test"].append(group.iloc[min(n,b+purge_steps):])
    return {k: pd.concat(v, ignore_index=True) if v else pd.DataFrame(columns=frame.columns)
            for k, v in parts.items()}


def contiguous_windows(frame: pd.DataFrame, features: Iterable[str], target: str,
                       window_steps: int, horizon_steps: int, sample_stride: int = 1,
                       normalized: bool = False):
    """Yield only exact 10-minute cadence windows, with horizon target index explicit."""
    if window_steps < 1 or horizon_steps < 1 or sample_stride < 1:
        raise ValueError("window_steps, horizon_steps and sample_stride must be positive")
    rows = []
    fcols = list(features)
    value_cols=list(dict.fromkeys(fcols+[target]))
    target_index=value_cols.index(target)
    ordered=frame if normalized else normalize_frame(frame)
    for ts_id, group in ordered.groupby("ts_id", sort=False):
        group = group.reset_index(drop=True)
        t = group.id_time
        cadence = t.diff().eq(pd.Timedelta(10, unit="min"))
        vals = group[value_cols].to_numpy(dtype=np.float64)
        for end in range(window_steps - 1, len(group) - horizon_steps, sample_stride):
            start = end - window_steps + 1
            # Every adjacent point from the input through the target must be contiguous.
            if not cadence.iloc[start + 1:end + horizon_steps + 1].all():
                continue
            block = vals[start:end + 1]
            y = vals[end + horizon_steps, target_index]
            if not np.isfinite(block).all() or not np.isfinite(y):
                continue
            rows.append((ts_id, t.iloc[end], t.iloc[end + horizon_steps], block, y))
    return rows


def write_inspection(frame: pd.DataFrame, path: str | Path) -> dict:
    report = inspect_frame(frame)
    Path(path).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
