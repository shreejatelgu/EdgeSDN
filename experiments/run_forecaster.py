"""Run configured Phase 0 seeds into an immutable, metadata-first directory."""
import argparse
import datetime as dt
import json
import hashlib
import os
import platform
import subprocess
import sys
import time
import traceback
from pathlib import Path

import torch
import numpy as np
import pandas as pd
import scipy
import yaml


ROOT = Path(__file__).resolve().parents[1]


def git_commit():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return "unavailable"


def host_memory_bytes():
    if os.name == "nt":
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = MEMORYSTATUSEX(); status.dwLength = ctypes.sizeof(status)
        return int(status.ullTotalPhys) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return None


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="experiments/config/rq1_forecaster.yaml")
    args = ap.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_root = ROOT / "results" / "raw" / config["experiment"] / stamp
    run_root.mkdir(parents=True, exist_ok=False)
    (ROOT / "results" / "summary").mkdir(parents=True, exist_ok=True)

    failures = []
    conditions = config.get("conditions") or [{"name": "default", "scheduled_event_inputs":
                                                not config["training"].get("hide_scheduled_events", False)}]
    condition_status = {}
    for condition in conditions:
      condition_name = condition["name"]
      condition_root = run_root / condition_name if len(conditions) > 1 or condition_name != "default" else run_root
      condition_root.mkdir(exist_ok=True)
      condition_failures = []
      for seed in config["seeds"]:
        seed_dir = condition_root / f"seed-{seed}"
        seed_dir.mkdir()
        metadata = {
            "experiment": config["experiment"], "seed": seed, "source": config["source"],
            "condition": condition,
            "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "git_commit": git_commit(),
            "versions": {"python": platform.python_version(), "torch": torch.__version__,
                         "numpy": np.__version__, "pandas": pd.__version__, "scipy": scipy.__version__,
                         "pyyaml": yaml.__version__},
            "inputs_sha256": {key: sha256(ROOT / config["data"][key])
                              for key in ("utilization_csv", "events_csv")},
            "config_sha256": sha256(config_path),
            "working_tree_dirty": bool(subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
            "host": {"platform": platform.platform(), "cpu": platform.processor(),
                     "cpu_count": os.cpu_count(), "ram_bytes": host_memory_bytes()},
            "parameters": config, "status": "running"
        }
        (seed_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        cmd = [sys.executable, "-m", "app.train", "--util-csv", str(ROOT / config["data"]["utilization_csv"]),
               "--events-csv", str(ROOT / config["data"]["events_csv"]),
               "--tz-offset-min", str(config["data"]["timezone_offset_minutes"]), "--seed", str(seed),
               "--epochs", str(config["training"]["epochs_max"]),
               "--patience", str(config["training"]["early_stopping_patience"]),
               "--samples-per-epoch", str(config["training"]["samples_per_epoch"]),
               "--hidden", str(config["training"]["hidden"]), "--lr", str(config["training"]["learning_rate"]),
               "--weight-decay", str(config["training"]["weight_decay"]), "--balance",
               str(config["training"]["balance_power"]), "--threshold", str(config["training"]["threshold"]),
               "--source", config["source"],
               "--out", str(seed_dir / "model.pt")]
        if not condition.get("scheduled_event_inputs", True):
            cmd.append("--hide-scheduled-events")
        if condition.get("exclude_types"):
            cmd.extend(["--exclude-types", *condition["exclude_types"]])
        started = time.monotonic()
        try:
            with (seed_dir / "stdout.log").open("w", encoding="utf-8") as log:
                child_env = os.environ.copy()
                child_env["PYTHONUNBUFFERED"] = "1"
                result = subprocess.run(cmd, cwd=ROOT / "ml-service", stdout=log,
                                        stderr=subprocess.STDOUT, check=False, env=child_env)
            metadata["duration_seconds"] = time.monotonic() - started
            metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
            metadata["status"] = "complete" if result.returncode == 0 else "failed"
            metadata["exit_code"] = result.returncode
            if result.returncode != 0:
                failures.append(f"{condition_name}/seed-{seed}")
                condition_failures.append(seed)
                metadata["failure"] = "training subprocess returned non-zero; see stdout.log"
            elif (seed_dir / "report.json").exists():
                metadata["metrics_file"] = "report.json"
        except KeyboardInterrupt:
            metadata["duration_seconds"] = time.monotonic() - started
            metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
            metadata["status"] = "aborted"
            metadata["failure"] = "training run interrupted by operator"
            failures.append(f"{condition_name}/seed-{seed}")
            condition_failures.append(seed)
            (seed_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            status = {"experiment": config["experiment"], "timestamp_utc": stamp,
                      "seeds": config["seeds"], "conditions": condition_status,
                      "failed_or_aborted": failures, "status": "partial"}
            (run_root / "run.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
            raise
        except BaseException:
            metadata["duration_seconds"] = time.monotonic() - started
            metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
            metadata["status"] = "aborted"
            metadata["failure"] = traceback.format_exc()
            failures.append(f"{condition_name}/seed-{seed}")
            condition_failures.append(seed)
        (seed_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        print(f"{condition_name} seed {seed}: {metadata['status']} ({seed_dir.relative_to(ROOT)})")
      condition_status[condition_name] = {"seeds": config["seeds"], "failed_or_aborted": condition_failures,
                                          "status": "complete" if not condition_failures else "partial"}

    status = {"experiment": config["experiment"], "timestamp_utc": stamp,
              "seeds": config["seeds"], "conditions": condition_status, "failed_or_aborted": failures,
              "status": "complete" if not failures else "partial"}
    (run_root / "run.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
