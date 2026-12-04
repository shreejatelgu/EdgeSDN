"""RQ1 final-split evaluation. Refuses to summarize missing/incomplete runs."""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import yaml
from scipy.stats import wilcoxon

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml-service"))
sys.path.insert(0, str(ROOT))

from app.data_gen import load_csv
from app.features import EVENT_TYPES, HORIZONS, EventFilter, event_channels
from app.net import Net
from app.train import WindowDataset, chronological_endpoint_ranges, predict
from experiments.lib.stats import describe, holm_correction
from experiments.run_forecaster import host_memory_bytes

MODEL_ORDER = (
    "persistence", "ewma", "seasonal_naive", "lstm_events_on",
    "lstm_events_suppressed", "lstm_trained_without_events",
    "lstm_suppress_exam", "lstm_suppress_placement",
    "lstm_suppress_festival", "lstm_suppress_other",
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def git_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return "unavailable"


def read_config(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def verify_run(config: dict, config_path: Path, run_dir: Path) -> dict:
    """Check all five seeds, both conditions, their config and data hashes."""
    run_json = run_dir / "run.json"
    if not run_json.exists():
        raise RuntimeError("not run: raw training run.json is missing")
    run_status = json.loads(run_json.read_text(encoding="utf-8"))
    if run_status.get("status") != "complete" or run_status.get("seeds") != config["seeds"]:
        raise RuntimeError("not run: training run is partial or seed list differs from config")
    data_paths = {k: (ROOT / config["data"][k]).resolve() for k in ("utilization_csv", "events_csv")}
    expected_hashes = {k: sha256(v) for k, v in data_paths.items()}
    expected_config_hash = sha256(config_path)
    conditions = {c["name"]: c for c in config["conditions"]}
    for name, condition in conditions.items():
        for seed in config["seeds"]:
            seed_dir = run_dir / name / f"seed-{seed}"
            meta_path, model_path = seed_dir / "metadata.json", seed_dir / "model.pt"
            if not meta_path.exists() or not model_path.exists():
                raise RuntimeError(f"not run: missing {name} checkpoint/metadata for seed {seed}")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if (meta.get("status") != "complete" or meta.get("exit_code") != 0 or
                    meta.get("seed") != seed or meta.get("condition") != condition or
                    meta.get("inputs_sha256") != expected_hashes or
                    meta.get("config_sha256") != expected_config_hash):
                raise RuntimeError(f"not run: incomplete or mismatched {name} seed {seed} metadata")
    if set(conditions) != {"events_on", "trained_no_events"}:
        raise RuntimeError("not run: config must contain events_on and trained_no_events conditions")
    all_types = list(EVENT_TYPES)
    if conditions["events_on"].get("exclude_types", []) or not conditions["events_on"].get("scheduled_event_inputs", True):
        raise RuntimeError("not run: events_on condition must expose scheduled events and exclude no types")
    if sorted(conditions["trained_no_events"].get("exclude_types", [])) != sorted(all_types):
        raise RuntimeError("not run: trained_no_events must use --exclude-types for all four event types")
    return run_status


def _filter(checkpoint: dict) -> EventFilter:
    raw = checkpoint.get("filter", {})
    return EventFilter(include_types=raw.get("include_types"),
                       exclude_types=list(raw.get("exclude_types", [])),
                       min_intensity=float(raw.get("min_intensity", 0.0)),
                       group_scoped=bool(raw.get("group_scoped", True)),
                       scheduled_types=list(raw.get("scheduled_types", EVENT_TYPES)))


def load_model(checkpoint_path: Path):
    checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=False)
    model = Net(int(checkpoint.get("cfg", {}).get("hidden", 32)))
    model.load_state_dict(checkpoint["state"])
    model.eval()
    return model, checkpoint


def test_dataset(series, events, flt, threshold, stride):
    if len({len(s.util) for s in series}) != 1:
        raise ValueError("per-link series must have equal duration, matching the trainer")
    split = chronological_endpoint_ranges(len(series[0].util))
    return WindowDataset(series, events, flt, 0.85, 1.0, stride, threshold, split["test"])


def baseline_predictions(series, ds, alpha, period):
    n = len(ds)
    result = {"persistence": np.empty((n, len(HORIZONS)), np.float32),
              "ewma": np.empty((n, len(HORIZONS)), np.float32),
              "seasonal_naive": np.empty((n, len(HORIZONS)), np.float32)}
    ewma = []
    for s in series:
        values = np.asarray(s.util, dtype=np.float64)
        smoothed = np.empty_like(values)
        smoothed[0] = values[0]
        for i in range(1, len(values)):
            smoothed[i] = alpha * values[i] + (1.0 - alpha) * smoothed[i - 1]
        ewma.append(smoothed)
    for row, (link_i, endpoint) in enumerate(ds.idx):
        s = series[link_i]
        result["persistence"][row, :] = s.util[endpoint]
        result["ewma"][row, :] = ewma[link_i][endpoint]
        for h_i, h in enumerate(HORIZONS):
            previous_day_index = endpoint + h - period
            if previous_day_index < 0:
                raise ValueError("not run: seasonal-naive test target lacks the previous-day sample")
            result["seasonal_naive"][row, h_i] = s.util[previous_day_index]
    return result


def event_window_masks(series, events, ds):
    masks = np.zeros((len(ds), len(HORIZONS)), dtype=bool)
    for row, (link_i, endpoint) in enumerate(ds.idx):
        s = series[link_i]
        for h_i, horizon in enumerate(HORIZONS):
            tm = s.start_min + np.arange(endpoint, endpoint + horizon + 1, dtype=np.int64)
            channels = event_channels(events, s.groups, EventFilter(), tm)
            masks[row, h_i] = bool(channels.max() > 0)
    return masks


def crossing_leads(series, ds, point, horizon_i, threshold):
    horizon = HORIZONS[horizon_i]
    rows_by_link = {}
    for row, (link_i, endpoint) in enumerate(ds.idx):
        rows_by_link.setdefault(link_i, []).append((endpoint, row))
    leads = []
    for link_i, records in rows_by_link.items():
        s = series[link_i]
        records.sort()
        endpoints = np.asarray([r[0] for r in records], dtype=int)
        row_by_endpoint = {e: r for e, r in records}
        first = int(endpoints[0])
        stop = min(len(s.util) - 1, int(endpoints[-1]) + horizon)
        for crossing in range(max(1, first + 1), stop + 1):
            if s.util[crossing] < threshold or s.util[crossing - 1] >= threshold:
                continue
            eligible = endpoints[(endpoints < crossing) & (endpoints >= crossing - horizon)]
            alarms = [int(e) for e in eligible if point[row_by_endpoint[int(e)], horizon_i] >= threshold]
            if alarms:
                leads.append(float(crossing - min(alarms)))
    return leads


def exposure_link_days(ds, horizon_i):
    horizon = HORIZONS[horizon_i]
    spans = []
    for link_i in np.unique(ds.link):
        indices = np.asarray(ds.idx, dtype=object)
        endpoints = [int(pair[1]) for pair in indices if int(pair[0]) == int(link_i)]
        if endpoints:
            spans.append((max(endpoints) - min(endpoints) + horizon) / 1440.0)
    return float(sum(spans))


def scalar_metrics(point, lower, upper, actual, series, ds, horizon_i, threshold, exposure_days):
    p = point[:, horizon_i].astype(float)
    y = actual[:, horizon_i].astype(float)
    err = p - y
    positive, alarm = y >= threshold, p >= threshold
    tp = int(np.count_nonzero(positive & alarm)); fp = int(np.count_nonzero(~positive & alarm))
    fn = int(np.count_nonzero(positive & ~alarm))
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision is not None and recall is not None and precision + recall else (0.0 if precision is not None and recall is not None else None)
    leads = crossing_leads(series, ds, point, horizon_i, threshold)
    if lower is None or upper is None:
        coverage = width = None
    else:
        lo, hi = lower[:, horizon_i], upper[:, horizon_i]
        coverage = float(np.mean((y >= lo) & (y <= hi)))
        width = float(np.mean(hi - lo))
    return {
        "mae": float(np.mean(np.abs(err))), "rmse": float(np.sqrt(np.mean(err ** 2))),
        "warning_precision": precision, "warning_recall": recall, "warning_f1": f1,
        "false_alarms_per_link_day": float(fp / exposure_days) if exposure_days else None,
        "false_alarm_windows": fp, "mean_lead_minutes": float(np.mean(leads)) if leads else None,
        "warned_crossings": len(leads), "interval_coverage_q10_q90": coverage,
        "interval_width_q10_q90": width,
    }


def describe_or_na(values):
    finite = [float(v) for v in values if v is not None and np.isfinite(v)]
    if not finite:
        return {"n": 0, "mean": None, "std": None, "ci95_low": None, "ci95_high": None}
    return describe(finite)


def model_source(model):
    return "ablation" if model.startswith("lstm_") and model != "lstm_events_on" else "simulation"


def evaluate_metrics(predictions, targets, series, ds, threshold, model_sources):
    seed_count = len(next(iter(predictions.values())))
    n = len(ds)
    summary_rows = []
    diagnostics = []
    horizon_points = {h_i: exposure_link_days(ds, h_i) for h_i in range(len(HORIZONS))}
    metric_names = ("mae", "rmse", "warning_precision", "warning_recall", "warning_f1",
                    "false_alarms_per_link_day", "mean_lead_minutes", "interval_coverage_q10_q90",
                    "interval_width_q10_q90")
    seed_metrics = {}
    for model_name in MODEL_ORDER:
        seed_metrics[model_name] = {}
        for h_i, horizon in enumerate(HORIZONS):
            metric_rows = []
            for seed in sorted(predictions[model_name]):
                point, lower, upper = predictions[model_name][seed]
                metric_rows.append(scalar_metrics(point, lower, upper, targets, series, ds, h_i,
                                                  threshold, horizon_points[h_i]))
            seed_metrics[model_name][horizon] = metric_rows
            row = {"source": model_sources[model_name], "n": int(n), "n_seeds": int(seed_count),
                   "model": model_name, "horizon_minutes": int(horizon),
                   "threshold": float(threshold), "ewma_alpha": None}
            for metric in metric_names:
                described = describe_or_na([m[metric] for m in metric_rows])
                row[f"{metric}_n_seeds"] = described["n"]
                for key in ("mean", "std", "ci95_low", "ci95_high"):
                    row[f"{metric}_{key}"] = described[key]
            row["interval_status"] = "measured_quantiles" if metric_rows[0]["interval_coverage_q10_q90"] is not None else "not_applicable_point_forecast"
            if metric_rows[0]["interval_coverage_q10_q90"] is None:
                row["interval_coverage_q10_q90_mean"] = None
                row["interval_width_q10_q90_mean"] = None
            summary_rows.append(row)

    # One paired error value per unique test window: average a model's five
    # seed-level absolute errors first so repeated windows across seeds do not
    # inflate the Wilcoxon sample size.
    raw_p = []
    paired_rows = []
    persistence = predictions["persistence"]
    for h_i, horizon in enumerate(HORIZONS):
        base_errors = np.mean([np.abs(p[:, h_i] - targets[:, h_i]) for p, _, _ in persistence.values()], axis=0)
        for row in summary_rows:
            if row["horizon_minutes"] != horizon:
                continue
            model_name = row["model"]
            model_errors = np.mean([np.abs(p[:, h_i] - targets[:, h_i])
                                    for p, _, _ in predictions[model_name].values()], axis=0)
            if model_name == "persistence" or np.allclose(model_errors, base_errors):
                stat, p_value = 0.0, 1.0
            else:
                test = wilcoxon(model_errors, base_errors, zero_method="pratt", alternative="two-sided", method="auto")
                stat, p_value = float(test.statistic), float(test.pvalue)
            row["wilcoxon_vs_persistence_n_windows"] = int(n)
            row["wilcoxon_vs_persistence_statistic"] = stat
            row["wilcoxon_vs_persistence_p"] = p_value
            raw_p.append(p_value)
            paired_rows.append(row)
    adjusted = holm_correction(raw_p) if raw_p else []
    for row, p_adjusted in zip(paired_rows, adjusted):
        row["wilcoxon_vs_persistence_p_holm"] = float(p_adjusted)
    return summary_rows, seed_metrics


def collect_diagnostics(predictions, targets, event_masks, ds, series, model_sources):
    rows = []
    seeds = sorted(next(iter(predictions.values())))
    for model_name in MODEL_ORDER:
        for h_i, horizon in enumerate(HORIZONS):
            for kind in ("event_window", "time_of_day", "link"):
                if kind == "event_window":
                    masks = [("inside", event_masks[:, h_i]), ("outside", ~event_masks[:, h_i])]
                elif kind == "time_of_day":
                    masks = [(f"{b*6:02d}-{(b+1)*6:02d}", ds.hb == b) for b in range(4)]
                else:
                    masks = [(str(s.link_id), ds.link == li) for li, s in enumerate(series)]
                for label, mask in masks:
                    if not np.any(mask):
                        continue
                    per_seed = [float(np.mean(np.abs(predictions[model_name][seed][0][mask, h_i] - targets[mask, h_i]))) for seed in seeds]
                    desc = describe_or_na(per_seed)
                    rows.append({"source": model_sources[model_name], "n": int(np.count_nonzero(mask)),
                                 "n_seeds": len(per_seed), "model": model_name,
                                 "horizon_minutes": int(horizon), "slice_type": kind,
                                 "slice": label, "mae_mean": desc["mean"], "mae_std": desc["std"],
                                 "mae_ci95_low": desc["ci95_low"], "mae_ci95_high": desc["ci95_high"]})
    return rows


def save_plots(eval_dir, predictions, targets, ds, series):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    first_link = int(ds.link[0])
    indices = np.flatnonzero(ds.link == first_link)
    indices = indices[:min(288, len(indices))]
    x = np.arange(len(indices)) * 5
    names = list(MODEL_ORDER)
    for h_i, horizon in enumerate(HORIZONS):
        fig, axes = plt.subplots(5, 2, figsize=(16, 18), sharex=True, sharey=True)
        for ax, name in zip(axes.ravel(), names):
            by_seed = predictions[name]
            forecasts = np.mean([by_seed[s][0][indices, h_i] for s in sorted(by_seed)], axis=0)
            ax.plot(x, targets[indices, h_i], color="black", linewidth=1.2, label="observed")
            ax.plot(x, forecasts, linewidth=1.0, label="forecast")
            ax.axhline(0.8, color="red", linestyle="--", linewidth=.7)
            ax.set_title(name); ax.set_ylim(-.02, 1.02); ax.grid(alpha=.2)
        axes[0, 0].legend(loc="upper right", fontsize=8)
        fig.suptitle(f"RQ1 prediction vs target — {horizon} min — link {series[first_link].link_id}")
        fig.supxlabel("Test forecast origin (minutes from start)"); fig.supylabel("Utilization")
        fig.tight_layout()
        fig.savefig(eval_dir / f"prediction_vs_target_{horizon}m.png", dpi=150)
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True, help="complete results/raw/rq1_forecast/<timestamp> directory")
    parser.add_argument("--config", default="experiments/config/rq1_forecast.yaml")
    parser.add_argument("--ewma-alpha", type=float, default=None)
    parser.add_argument("--summary", default="results/summary/rq1_forecast.csv")
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = read_config(config_path)
    run_dir = (ROOT / args.run_dir).resolve()
    summary_path = (ROOT / args.summary).resolve()
    if summary_path.exists():
        print(f"not run: refusing to overwrite existing summary {summary_path}")
        return 1
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    eval_dir = run_dir / f"evaluation_{stamp}"
    eval_dir.mkdir(parents=True, exist_ok=False)
    try:
        torch.set_num_threads(int(os.getenv("EDGE_ML_THREADS", "2")))
        run_status = verify_run(config, config_path, run_dir)
        eval_cfg = config["evaluation"]
        alpha = eval_cfg["ewma_alpha"] if args.ewma_alpha is None else args.ewma_alpha
        if not 0 < alpha <= 1:
            raise ValueError("EWMA alpha must be in (0, 1]")
        threshold = float(eval_cfg["threshold"])
        data = config["data"]
        util_path = (ROOT / data["utilization_csv"]).resolve()
        event_path = (ROOT / data["events_csv"]).resolve()
        series, events = load_csv(str(util_path), str(event_path), int(data["timezone_offset_minutes"]))
        if not series:
            raise RuntimeError("not run: no input link series loaded")
        split = chronological_endpoint_ranges(len(series[0].util))
        stride = int(eval_cfg.get("stride_minutes", 5))
        seeds = list(config["seeds"])
        predictions = {name: {} for name in MODEL_ORDER}
        targets = None
        shared_idx = None
        shared_link = shared_hb = None

        for seed in seeds:
            on_dir = run_dir / "events_on" / f"seed-{seed}"
            no_dir = run_dir / "trained_no_events" / f"seed-{seed}"
            on_model, on_ckpt = load_model(on_dir / "model.pt")
            no_model, no_ckpt = load_model(no_dir / "model.pt")
            on_filter = _filter(on_ckpt)
            no_filter = _filter(no_ckpt)

            # Inference ablations only mask scheduled future features; observed
            # event history and actual-event masks remain intact.
            variant_filters = {"lstm_events_on": on_filter}
            suppressed = copy.deepcopy(on_filter); suppressed.scheduled_types = []
            variant_filters["lstm_events_suppressed"] = suppressed
            for event_type in EVENT_TYPES:
                flt = copy.deepcopy(on_filter)
                flt.scheduled_types = [t for t in EVENT_TYPES if t != event_type]
                variant_filters[f"lstm_suppress_{event_type.lower()}"] = flt
            variant_filters["lstm_trained_without_events"] = no_filter

            for model_name, flt in variant_filters.items():
                print(f"evaluating seed {seed} / {model_name}", flush=True)
                ds = WindowDataset(series, events, flt, 0.85, 1.0, stride,
                                   threshold, split["test"])
                if shared_idx is None:
                    shared_idx = list(ds.idx); shared_link = ds.link.copy(); shared_hb = ds.hb.copy()
                elif list(ds.idx) != shared_idx:
                    raise RuntimeError("test windows differ across inference conditions")
                if model_name == "lstm_trained_without_events":
                    model = no_model
                else:
                    model = on_model
                pred, actual, _ = predict(model, ds)
                if targets is None:
                    targets = actual
                elif not np.array_equal(targets, actual):
                    raise RuntimeError("test targets differ across conditions")
                predictions[model_name][seed] = (pred[:, :, 1], pred[:, :, 0], pred[:, :, 2])

            base = baseline_predictions(series, ds, float(alpha), int(eval_cfg["seasonal_period_minutes"]))
            for model_name, point in base.items():
                predictions[model_name][seed] = (point, None, None)

            seed_arrays = {"targets": targets, "link_index": shared_link,
                           "time_of_day_bin": shared_hb,
                           "test_endpoints": np.asarray([i for _, i in shared_idx], dtype=np.int32)}
            for model_name in MODEL_ORDER:
                point, lower, upper = predictions[model_name][seed]
                seed_arrays[f"{model_name}_median"] = point
                if lower is not None:
                    seed_arrays[f"{model_name}_q10"] = lower
                    seed_arrays[f"{model_name}_q90"] = upper
            np.savez_compressed(eval_dir / f"window_predictions_seed-{seed}.npz", **seed_arrays)
            print(f"completed seed {seed} predictions", flush=True)

        # Rebuild canonical test dataset for link/time/event diagnostics and
        # confirm the same exact endpoint order used by app.train.
        diagnostic_filter = _filter(on_ckpt)
        test_ds = WindowDataset(series, events, diagnostic_filter, 0.85, 1.0, stride,
                                threshold, split["test"])
        if list(test_ds.idx) != shared_idx:
            raise RuntimeError("evaluation endpoint order differs from the trainer's chronological test split")
        event_masks = event_window_masks(series, events, test_ds)
        model_sources = {m: model_source(m) for m in MODEL_ORDER}
        summary_rows, seed_metrics = evaluate_metrics(predictions, targets, series, test_ds,
                                                      threshold, model_sources)
        for row in summary_rows:
            if row["model"] == "ewma":
                row["ewma_alpha"] = float(alpha)
        diag_rows = collect_diagnostics(predictions, targets, event_masks, test_ds, series, model_sources)

        save_plots(eval_dir, predictions, targets, test_ds, series)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        if summary_path.exists():
            raise FileExistsError(f"Refusing to overwrite {summary_path}")
        pd.DataFrame(diag_rows).to_csv(eval_dir / "rq1_forecast_diagnostics.csv", index=False)
        seed_rows = []
        for model_name in MODEL_ORDER:
            for h_i, horizon in enumerate(HORIZONS):
                for seed in seeds:
                    point, lower, upper = predictions[model_name][seed]
                    metrics = scalar_metrics(point, lower, upper, targets, series, test_ds,
                                             h_i, threshold, exposure_link_days(test_ds, h_i))
                    seed_rows.append({"source": model_sources[model_name], "n": len(test_ds),
                                      "seed": seed, "model": model_name,
                                      "horizon_minutes": horizon, "threshold": threshold,
                                      "ewma_alpha": float(alpha) if model_name == "ewma" else None,
                                      **metrics})
        pd.DataFrame(seed_rows).to_csv(eval_dir / "rq1_forecast_seed_metrics.csv", index=False)
        arrays = {"targets": targets, "link_index": shared_link, "time_of_day_bin": shared_hb,
                  "test_endpoints": np.asarray([i for _, i in shared_idx], dtype=np.int32)}
        for model_name, by_seed in predictions.items():
            arrays[f"{model_name}_median"] = np.stack([by_seed[s][0] for s in seeds])
            if by_seed[seeds[0]][1] is not None:
                arrays[f"{model_name}_q10"] = np.stack([by_seed[s][1] for s in seeds])
                arrays[f"{model_name}_q90"] = np.stack([by_seed[s][2] for s in seeds])
        np.savez_compressed(eval_dir / "window_predictions.npz", **arrays)
        metadata = {
            "status": "complete", "experiment": config["experiment"], "source": config["source"],
            "run_directory": str(run_dir), "run_timestamp_utc": run_dir.name,
            "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "git_commit": git_commit(), "working_tree_dirty": bool(subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
            "python": platform.python_version(), "platform": platform.platform(),
            "cpu": platform.processor(), "cpu_count": os.cpu_count(),
            "ram_bytes": host_memory_bytes(),
            "versions": {name: importlib.metadata.version(name) for name in ("numpy", "pandas", "torch", "scipy", "PyYAML", "matplotlib")},
            "config_sha256": sha256(config_path), "input_sha256": {
                "utilization_csv": sha256(util_path), "events_csv": sha256(event_path)},
            "parameters": {"seeds": seeds, "horizons_minutes": list(HORIZONS), "threshold": threshold,
                           "ewma_alpha": float(alpha), "seasonal_period_minutes": int(eval_cfg["seasonal_period_minutes"]),
                           "test_stride_minutes": stride, "test_windows": len(test_ds),
                           "test_split": "chronological_endpoint_ranges from app.train; same as train/eval_horizons",
                           "paired_unit": "unique test window after averaging absolute errors over five seeds",
                           "interval_ci_unit": "five seed-level metrics; two-sided t interval, df=4",
                           "false_alarm_rate_unit": "false-positive forecast windows per link-day"},
            "condition_run_status": run_status,
            "outputs": {"summary_csv": str(summary_path), "evaluation_raw_dir": str(eval_dir)},
        }
        (eval_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        # Publish the fixed summary last, only after all raw outputs and metadata
        # have been durably written. Atomic replacement prevents partial CSVs.
        temporary_summary = summary_path.with_name(f"{summary_path.stem}.{stamp}.tmp")
        pd.DataFrame(summary_rows).to_csv(temporary_summary, index=False)
        if summary_path.exists():
            temporary_summary.unlink(missing_ok=True)
            raise FileExistsError(f"Refusing to overwrite {summary_path}")
        temporary_summary.replace(summary_path)
        print(summary_path)
        return 0
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            failure = {"status": "aborted", "experiment": config.get("experiment"),
                       "error": "evaluation interrupted", "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
            (eval_dir / "metadata.json").write_text(json.dumps(failure, indent=2), encoding="utf-8")
            print("not run: evaluation aborted")
            return 130
        failure = {"status": "failed", "experiment": config.get("experiment"),
                   "error": str(exc), "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
        (eval_dir / "metadata.json").write_text(json.dumps(failure, indent=2), encoding="utf-8")
        print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
