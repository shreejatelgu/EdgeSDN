"""Aggregate one complete metadata-backed run; refuse missing or mixed conditions."""
import argparse
import datetime as dt
import hashlib
import json
import platform
import subprocess
from pathlib import Path

import numpy as np
import scipy
import yaml

from lib.stats import describe, holm_correction, paired_wilcoxon

ROOT = Path(__file__).resolve().parents[1]


def git_commit():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return "unavailable"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="experiments/config/rq1_forecaster.yaml")
    args = parser.parse_args()
    cfg_path = (ROOT / args.config).resolve()
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    base = ROOT / "results/raw" / cfg["experiment"]
    run_dirs = sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
    if not run_dirs:
        print("not run: no raw experiment run exists")
        return 1
    run_dir = run_dirs[-1]
    run_path = run_dir / "run.json"
    if not run_path.exists() or json.loads(run_path.read_text(encoding="utf-8")).get("status") != "complete":
        print(f"not run: latest run {run_dir.name} is incomplete")
        return 1

    conditions = cfg.get("conditions") or [{"name": "default", "scheduled_event_inputs":
                                              not cfg["training"].get("hide_scheduled_events", False)}]
    per_condition = {}
    for condition in conditions:
        name = condition["name"]
        condition_dir = run_dir / name if len(conditions) > 1 or name != "default" else run_dir
        seed_runs = []
        for seed in cfg["seeds"]:
            seed_dir = condition_dir / f"seed-{seed}"
            meta_path, report_path = seed_dir / "metadata.json", seed_dir / "report.json"
            if not meta_path.exists() or not report_path.exists():
                print(f"not run: missing {name} output for seed {seed}")
                return 1
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            recorded = meta.get("parameters", {})
            same_config = all(recorded.get(k) == cfg.get(k)
                              for k in ("experiment", "source", "seeds", "data", "split", "conditions"))
            same_config = same_config and all(
                recorded.get("training", {}).get(k) == value for k, value in cfg["training"].items()
            )
            recorded_condition = meta.get("condition", {"name": "default", "scheduled_event_inputs": True})
            if meta.get("status") != "complete" or recorded_condition != condition or not same_config:
                print(f"not run: failed or mismatched metadata for {name} seed {seed}")
                return 1
            seed_runs.append((meta, json.loads(report_path.read_text(encoding="utf-8"))))
        per_condition[name] = seed_runs

    rows = []
    paired_event_tests, event_p_values = [], []
    for name, seed_runs in per_condition.items():
        for horizon in (15, 30, 60):
            metrics = [report.get("horizons", {}).get(str(horizon)) for _, report in seed_runs]
            required = ("mae", "persistence_mae", "congestion_recall", "congestion_precision", "pinball", "coverage")
            if any(row is None or any(key not in row for key in required) for row in metrics):
                print(f"not run: required per-horizon metrics missing for {name} at {horizon} minutes")
                return 1
            n_obs = metrics[0]["n"]
            for key, label in (("mae", "lstm_mae"), ("persistence_mae", "persistence_mae"),
                               ("congestion_recall", "congestion_recall"),
                               ("congestion_precision", "congestion_precision"),
                               ("pinball", "pinball"), ("coverage", "coverage")):
                values = [m[key] for m in metrics]
                rows.append({"source": cfg["source"], "n": len(values), "test_observations_per_seed": n_obs,
                             "condition": name, "horizon_minutes": horizon, "metric": label,
                             **describe(values)})
        warnings = [report.get("early_warning") for _, report in seed_runs]
        if all(w is not None for w in warnings):
            for key in ("warning_recall", "mean_lead_minutes", "false_alarms_per_link_day"):
                vals = [w[key] for w in warnings if w.get(key) is not None]
                row = {"source": cfg["source"], "n": len(vals), "condition": name,
                       "metric": key, "episodes": sum(w["episodes"] for w in warnings)}
                row.update(describe(vals) if vals else {"mean": None, "std": None,
                                                       "ci95_low": None, "ci95_high": None,
                                                       "status": "not_estimable_no_events"})
                rows.append(row)
        else:
            print(f"not run: raw early-warning metrics missing for {name}")
            return 1

    names = list(per_condition)
    if len(names) == 2:
        for horizon in (15, 30, 60):
            a = [r[1]["horizons"][str(horizon)]["mae"] for r in per_condition[names[0]]]
            b = [r[1]["horizons"][str(horizon)]["mae"] for r in per_condition[names[1]]]
            paired_event_tests.append({"source": cfg["source"], "n": len(a), "horizon_minutes": horizon,
                                       "comparison": f"{names[0]}_minus_{names[1]}", **paired_wilcoxon(a, b)})
            event_p_values.append(paired_event_tests[-1]["p_value"])
        for row, adj in zip(paired_event_tests, holm_correction(event_p_values)):
            row["p_value_holm"] = float(adj)
        rows.extend(paired_event_tests)

    out_dir = ROOT / "results/summary"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = out_dir / f"{cfg['experiment']}_{stamp}.json"
    if out.exists():
        print(f"not run: refusing to overwrite {out}")
        return 1
    out.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    summary_meta = {
        "experiment": cfg["experiment"], "source": cfg["source"], "n_seed_runs_per_condition": len(cfg["seeds"]),
        "source_run_timestamp_utc": run_dir.name, "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "git_commit": git_commit(), "working_tree_dirty": bool(subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
        "summary_sha256": sha256(out), "config_sha256": sha256(cfg_path),
        "versions": {"python": platform.python_version(), "numpy": np.__version__,
                     "scipy": scipy.__version__, "pyyaml": yaml.__version__},
        "analysis_config": cfg.get("analysis", {}),
        "raw_run_metadata": {name: [meta for meta, _ in seed_runs]
                             for name, seed_runs in per_condition.items()}
    }
    out.with_suffix(".metadata.json").write_text(json.dumps(summary_meta, indent=2), encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
