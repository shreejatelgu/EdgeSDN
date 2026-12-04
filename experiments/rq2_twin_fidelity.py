"""Phase 2A pilot: UDP workload and twin-gated REROUTE only.

The runner changes live Mininet state. It requires a configured ADMIN account,
backend experiment mode, an idle baseline, and MANUAL approval. It never
bypasses the existing twin eligibility gate.
"""
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import platform
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.lib.stats import describe

KPI_FIELDS = {
    "target_link_util": ("twin_target_link_util", "live_target_link_util", 0.01, "fraction"),
    "avg_latency_ms": ("twin_latency_ms", "live_avg_latency_ms", 1.0, "end-to-end mean ping RTT ms"),
    "loss_pct": ("twin_loss_pct", "live_loss_pct", 1.0, "ping loss percentage points"),
}
ACTIVE = {"APPLYING", "MONITORING", "VERIFIED"}


class Api:
    def __init__(self, base: str, username: str, password: str):
        self.base = base.rstrip("/")
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
        self.clock_offset_ms = None

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        sent = time.time()
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                received = time.time()
                date_header = response.headers.get("Date")
                if date_header:
                    try:
                        server = dt.datetime.strptime(date_header, "%a, %d %b %Y %H:%M:%S %Z")
                        self.clock_offset_ms = (server.replace(tzinfo=dt.timezone.utc).timestamp()
                                                - (sent + received) / 2) * 1000
                    except ValueError:
                        pass
                payload = response.read()
                if "text/csv" in response.headers.get("Content-Type", ""):
                    return payload.decode("utf-8")
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"{method} {path}: HTTP {exc.code}: {detail}") from exc


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def git_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return "unavailable"


def ram_bytes():
    try:
        import psutil
        return int(psutil.virtual_memory().total)
    except Exception:
        return None


def library_versions():
    versions = {}
    for name in ("numpy", "scipy", "PyYAML", "matplotlib"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "not installed"
    return versions


def admin_credentials():
    """Use Spring's ADMIN environment settings; never fall back to repository defaults."""
    username = os.getenv("EDGE_SECURITY_ADMIN_USERNAME")
    password = os.getenv("EDGE_SECURITY_ADMIN_PASSWORD")
    source = "environment"
    if not username or not password:
        raise RuntimeError("ADMIN credentials are not configured in the Spring environment or application config")
    return str(username), str(password), source


def write_json(path: Path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")


def append_jsonl(path: Path, value):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, allow_nan=False) + "\n")
        stream.flush()


def parse_number(value):
    if value in (None, "", "NA", "null"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def health(api: Api):
    result = api.call("GET", "/api/network/status")
    agent = result.get("agent", {})
    controller = result.get("controller", {})
    if agent.get("status") != "UP" or not agent.get("live") or not agent.get("twin"):
        raise RuntimeError(f"network is not healthy (agent must report live and twin UP): {result}")
    if controller.get("reachable") is not True or int(controller.get("connectedSwitches", 0)) < 1:
        raise RuntimeError(f"SDN controller is not healthy: {controller}")
    return result


def validate_ml_predictor(ml_status):
    model_info = ml_status.get("modelInfo") or {}
    if (ml_status.get("activeProvider") != "ML" or ml_status.get("reachable") is not True
            or model_info.get("isTrainedModel") is not True):
        raise RuntimeError("not run: a reachable trained ML predictor must be active; "
                           "rule-based fallback is not valid for this pilot")
    return {"active_provider": ml_status.get("activeProvider"),
            "reachable": ml_status.get("reachable"),
            "model_version": model_info.get("modelVersion"),
            "model_type": model_info.get("type"),
            "is_trained_model": model_info.get("isTrainedModel")}


def active_enforcements(api: Api):
    rows = api.call("GET", "/api/enforcements")
    return [e for e in rows if e.get("status") in ACTIVE]


def check_baseline(api: Api):
    active = active_enforcements(api)
    if active:
        raise RuntimeError("baseline is not clean; active enforcements exist: "
                           + ", ".join(str(e.get("id")) for e in active))


def fresh_recommendation(api: Api, prior_ids: set[int], prediction_run_id: str,
                         timeout_sec: int, poll_sec: int):
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        for item in api.call("GET", "/api/recommendations"):
            if int(item["id"]) in prior_ids:
                continue
            full = api.call("GET", f"/api/recommendations/{item['id']}")
            rec = full.get("recommendation", {})
            if rec.get("predictionRunId") != prediction_run_id:
                continue
            if rec.get("status") == "PENDING_APPROVAL":
                return full
            if rec.get("status") in {"FAILED", "NO_ACTION_RECOMMENDED", "REJECTED"}:
                raise RuntimeError(f"recommendation {rec.get('id')} completed as {rec.get('status')}")
        time.sleep(poll_sec)
    raise TimeoutError("no PENDING_APPROVAL recommendation appeared before timeout")


def wait_monitor(api: Api, enforcement_id: int, window_sec: int, poll_sec: int):
    deadline = time.monotonic() + window_sec
    state = api.call("GET", f"/api/enforcements/{enforcement_id}")
    while time.monotonic() < deadline:
        if state.get("status") == "ROLLED_BACK":
            return state
        time.sleep(min(poll_sec, max(0, deadline - time.monotonic())))
        state = api.call("GET", f"/api/enforcements/{enforcement_id}")
    return state


def revert_if_active(api: Api, enforcement_id: int, reason: str):
    state = api.call("GET", f"/api/enforcements/{enforcement_id}")
    if state.get("status") in ACTIVE:
        return api.call("POST", f"/api/enforcements/{enforcement_id}/revert", {"reason": reason})
    return state


def fetch_experiment_samples(api: Api, experiment_id: str):
    text = api.call("GET", "/api/experiments/twin-vs-live.csv")
    return [row for row in csv.DictReader(text.splitlines()) if row.get("experiment_id") == experiment_id]


def summarize_pairs(paired, kpi_name: str):
    errors = [row["predicted_delta"] - row["measured_delta"] for row in paired]
    absolute = [abs(e) for e in errors]
    squared = [e * e for e in errors]
    if not errors:
        return {"n": 0, "mae": None, "rmse": None, "signed_bias": None,
                "mae_ci95": [None, None], "rmse_ci95": [None, None],
                "bias_ci95": [None, None], "mape_percent": None, "mape_n": 0,
                "mape_zero_or_small_delta_n": 0, "mape_not_applicable_n": 0}
    mae_desc = describe(absolute)
    bias_desc = describe(errors)
    square_desc = describe(squared)
    ci_or_missing = lambda desc: ([desc["ci95_low"], desc["ci95_high"]]
                                  if desc["n"] > 1 else [None, None])
    square_ci = ci_or_missing(square_desc)
    root_ci = ([max(0.0, square_ci[0]) ** 0.5, max(0.0, square_ci[1]) ** 0.5]
               if square_ci[0] is not None else [None, None])
    threshold = KPI_FIELDS[kpi_name][2]
    mape = ([] if kpi_name == "loss_pct" else
            [abs(row["predicted_delta"] - row["measured_delta"]) / abs(row["measured_delta"]) * 100
             for row in paired if abs(row["measured_delta"]) >= threshold])
    small_delta_n = (sum(abs(row["measured_delta"]) < threshold for row in paired)
                     if kpi_name != "loss_pct" else 0)
    return {"n": len(errors), "mae": mae_desc["mean"], "rmse": square_desc["mean"] ** 0.5,
            "signed_bias": bias_desc["mean"],
            "mae_ci95": ci_or_missing(mae_desc),
            "rmse_ci95": root_ci, "bias_ci95": ci_or_missing(bias_desc),
            "mape_percent": sum(mape) / len(mape) if mape else None, "mape_n": len(mape),
            "mape_zero_or_small_delta_n": small_delta_n,
            "mape_not_applicable_n": len(errors) if kpi_name == "loss_pct" else 0}


def build_paired_runs(records, samples):
    by_experiment = {}
    for row in samples:
        by_experiment.setdefault(row.get("experiment_id"), []).append(row)
    paired_by_kpi = {name: [] for name in KPI_FIELDS}
    details = []
    for run in records:
        if run.get("status") != "complete":
            continue
        run_samples = by_experiment.get(run["experiment_id"], [])
        baseline = next((s for s in run_samples if s.get("sample_phase") == "baseline_live"), None)
        post = [s for s in run_samples if s.get("sample_phase") == "post_enforcement_live"]
        if baseline is None or not post:
            run["sample_validity"] = "invalid: missing baseline or post-enforcement samples"
            continue
        record = {"run_index": run["run_index"], "experiment_id": run["experiment_id"],
                  "enforcement_id": run["enforcement_id"], "source": "simulation",
                  "n_post_samples": len(post), "post_offsets_sec": [int(parse_number(s.get("t_offset_sec")) or 0)
                                                                        for s in post]}
        for kpi, (twin_field, live_field, _, unit) in KPI_FIELDS.items():
            base_live = parse_number(baseline.get(live_field))
            post_live = [parse_number(s.get(live_field)) for s in post]
            post_live = [v for v in post_live if v is not None]
            twin_base = parse_number(baseline.get("baseline_twin_" + {
                "target_link_util": "target_link_util", "avg_latency_ms": "latency_ms", "loss_pct": "loss_pct"
            }[kpi]))
            twin_candidate = parse_number(baseline.get(twin_field))
            if twin_candidate is None:
                twin_candidate = next((parse_number(s.get(twin_field)) for s in post
                                       if parse_number(s.get(twin_field)) is not None), None)
            if base_live is None or not post_live or twin_base is None or twin_candidate is None:
                record[kpi] = {"status": "missing", "unit": unit}
                continue
            live_delta = sum(post_live) / len(post_live) - base_live
            twin_delta = twin_candidate - twin_base
            pair = {"run_index": run["run_index"], "experiment_id": run["experiment_id"],
                    "predicted_delta": twin_delta, "measured_delta": live_delta,
                    "baseline_live": base_live, "post_live_mean": sum(post_live) / len(post_live),
                    "baseline_twin": twin_base, "candidate_twin": twin_candidate,
                    "n_post_samples": len(post_live)}
            paired_by_kpi[kpi].append(pair)
            record[kpi] = {**pair, "status": "paired", "unit": unit}
        details.append(record)
    return paired_by_kpi, details


def plot_pairs(paired_by_kpi: dict[str, list], output_dir: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    output_dir.mkdir(parents=True, exist_ok=False)
    for name, pairs in paired_by_kpi.items():
        fig, ax = plt.subplots(figsize=(6.4, 5.2))
        x = [p["predicted_delta"] for p in pairs]
        y = [p["measured_delta"] for p in pairs]
        if x:
            ax.scatter(x, y, alpha=.8)
            lo, hi = min(x + y), max(x + y)
            pad = max((hi - lo) * .05, 1e-6)
            ax.plot([lo - pad, hi + pad], [lo - pad, hi + pad], "--", color="black", linewidth=1)
            ax.set_xlim(lo - pad, hi + pad); ax.set_ylim(lo - pad, hi + pad)
        ax.set_xlabel("Twin predicted KPI change")
        ax.set_ylabel("Live measured KPI change")
        ax.set_title(f"RQ2 Phase 2A: {name} (n={len(pairs)})")
        ax.grid(alpha=.2)
        fig.tight_layout()
        fig.savefig(output_dir / f"{name}_change_scatter.png", dpi=150)
        plt.close(fig)


def record_run(api, config, run_index, repetition, raw_dir):
    pilot = config["pilot"]
    experiment_id = str(uuid.uuid4())
    run = {"source": "simulation", "run_index": run_index, "repetition": repetition,
           "experiment_id": experiment_id, "protocol": "UDP", "action_type": "REROUTE",
           "status": "running", "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
           "enforcement_id": None, "recommendation_id": None, "candidate_id": None}
    started_traffic = False
    try:
        health(api)
        check_baseline(api)
        prior_ids = {int(r["id"]) for r in api.call("GET", "/api/recommendations")}
        api.call("POST", "/api/scenarios/live-traffic", {
            "demands": {pilot["traffic_class_id"]: float(pilot["demand_mbps"])},
            "durationSec": int(pilot["workload_duration_sec"]), "protocol": "UDP",
            "experimentMode": "RQ2_TWIN_FIDELITY", "experimentId": experiment_id,
        })
        started_traffic = True
        time.sleep(int(pilot["workload_startup_sec"]))
        evaluation = api.call("POST", "/api/recommendations/evaluate")
        recommendation = fresh_recommendation(api, prior_ids, evaluation["runId"],
                                              int(pilot["recommendation_timeout_sec"]),
                                              int(pilot["poll_interval_sec"]))
        rec = recommendation["recommendation"]
        run["recommendation_id"] = int(rec["id"])
        run["prediction_run_id"] = evaluation["runId"]
        reroutes = [c for c in recommendation.get("candidates", [])
                    if c.get("status") == "SELECTABLE" and c.get("actionType") == "REROUTE"]
        selected_id = rec.get("selectedCandidateId")
        candidate = next((c for c in reroutes if c.get("id") == selected_id), None)
        if candidate is None:
            raise RuntimeError("the recommendation has no twin-selectable selected REROUTE candidate")
        run["candidate_id"] = int(candidate["id"])
        run["baseline_twin_kpi"] = json.loads(rec["baselineKpiJson"]) if rec.get("baselineKpiJson") else None
        run["candidate_twin_kpi"] = json.loads(candidate["twinKpiJson"]) if candidate.get("twinKpiJson") else None
        if not run["baseline_twin_kpi"] or not run["candidate_twin_kpi"]:
            raise RuntimeError("recommendation did not preserve both baseline and candidate twin KPIs")
        if rec.get("status") != "PENDING_APPROVAL":
            raise RuntimeError(f"expected existing manual approval state; got {rec.get('status')}")
        approved = api.call("POST", f"/api/recommendations/{rec['id']}/approve", {
            "candidateId": int(candidate["id"]), "comment": f"RQ2 Phase 2A pilot {experiment_id}"})
        run["enforcement_id"] = approved.get("enforcementId")
        if run["enforcement_id"] is None:
            raise RuntimeError("existing approval endpoint returned no enforcement id")
        state = wait_monitor(api, int(run["enforcement_id"]), int(pilot["monitoring_window_sec"]),
                             int(pilot["poll_interval_sec"]))
        run["enforcement_final_status"] = state.get("status")
        if state.get("status") == "ROLLED_BACK":
            raise RuntimeError("automatic rollback occurred before the registered monitoring window ended")
        final = revert_if_active(api, int(run["enforcement_id"]),
                                 "RQ2 Phase 2A pilot complete; restore baseline routing")
        run["revert_status"] = final.get("status")
        if final.get("status") != "REVERTED":
            raise RuntimeError(f"manual revert did not restore baseline; status={final.get('status')}")
        api.call("POST", "/api/scenarios/live-traffic/stop")
        started_traffic = False
        time.sleep(int(pilot["cooldown_sec"]))
        health(api)
        check_baseline(api)
        samples = fetch_experiment_samples(api, experiment_id)
        run["baseline_sample_count"] = sum(s.get("sample_phase") == "baseline_live" for s in samples)
        run["post_sample_count"] = sum(s.get("sample_phase") == "post_enforcement_live" for s in samples)
        with (raw_dir / f"samples_{run_index:02d}.csv").open("w", newline="", encoding="utf-8") as stream:
            if samples:
                writer = csv.DictWriter(stream, fieldnames=list(samples[0].keys()))
                writer.writeheader(); writer.writerows(samples)
        if run["baseline_sample_count"] != 1 or run["post_sample_count"] < 1:
            raise RuntimeError("invalid run: expected one baseline and at least one post-enforcement sample")
        run["status"] = "complete"
    except BaseException as exc:
        run["status"] = "aborted" if isinstance(exc, KeyboardInterrupt) else "failed"
        run["failure_reason"] = f"{type(exc).__name__}: {exc}"
    finally:
        eid = run.get("enforcement_id")
        if eid is not None:
            try:
                cleanup = revert_if_active(api, int(eid), "RQ2 pilot cleanup")
                run["cleanup_enforcement_status"] = cleanup.get("status")
            except Exception as exc:
                run["cleanup_failure"] = f"revert: {exc}"
        if started_traffic:
            try:
                api.call("POST", "/api/scenarios/live-traffic/stop")
                run["traffic_stopped_in_cleanup"] = True
            except Exception as exc:
                run["cleanup_failure"] = (run.get("cleanup_failure", "") + f" stop traffic: {exc}").strip()
        try:
            health(api); check_baseline(api)
            run["cleanup_health"] = "healthy_baseline"
        except Exception as exc:
            run["cleanup_health"] = "failed"
            run["cleanup_failure"] = (run.get("cleanup_failure", "") + f" final health/baseline: {exc}").strip()
    run["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    append_jsonl(raw_dir / "runs.jsonl", run)
    return run


def summary_outputs(config, records, samples, raw_dir, timestamp):
    paired_by_kpi, paired_records = build_paired_runs(records, samples)
    summary_rows = []
    for kpi, pairs in paired_by_kpi.items():
        stats = summarize_pairs(pairs, kpi)
        summary_rows.append({"source": "simulation", "n": stats["n"], "kpi": kpi,
                             "unit": KPI_FIELDS[kpi][3], "attempted_repetitions": len(records),
                             "mean_absolute_error": stats["mae"], "mae_ci95_low": stats["mae_ci95"][0],
                             "mae_ci95_high": stats["mae_ci95"][1], "rmse": stats["rmse"],
                             "rmse_ci95_low": stats["rmse_ci95"][0], "rmse_ci95_high": stats["rmse_ci95"][1],
                             "signed_bias": stats["signed_bias"], "bias_ci95_low": stats["bias_ci95"][0],
                             "bias_ci95_high": stats["bias_ci95"][1], "mape_percent": stats["mape_percent"],
                             "mape_n": stats["mape_n"],
                             "mape_zero_or_small_delta_n": stats["mape_zero_or_small_delta_n"],
                             "mape_not_applicable_n": stats["mape_not_applicable_n"]})
    if not any(row["n"] for row in summary_rows):
        raise RuntimeError("not run: pilot produced no valid repetition-level paired observations")
    summary_root = ROOT / "results" / "summary"
    summary_csv = summary_root / "rq2_twin_fidelity.csv"
    summary_json = summary_root / "rq2_twin_fidelity.json"
    if summary_csv.exists() or summary_json.exists():
        summary_csv = summary_root / f"rq2_twin_fidelity_{timestamp}.csv"
        summary_json = summary_root / f"rq2_twin_fidelity_{timestamp}.json"
    plots_root = ROOT / "results" / "summary" / "rq2_twin_fidelity_plots"
    for path in (summary_csv, summary_json):
        if path.exists():
            raise FileExistsError(f"refusing to overwrite existing result: {path}")
    plot_dir = plots_root / timestamp
    plot_pairs(paired_by_kpi, plot_dir)
    metadata = {"experiment": config["experiment"], "phase": config["phase"],
                "source": "simulation", "valid_unit": "one aggregated repetition",
                "post_samples_aggregated": "mean of available 15-second samples within enforcement window",
                "comparison": "(twin candidate - twin baseline) vs (mean post-live - baseline live)",
                "runs_attempted": len(records),
                "runs_complete": sum(r.get("status") == "complete" for r in records),
                "runs_failed_or_aborted": [r for r in records if r.get("status") != "complete"],
                "paired_repetition_details": paired_records,
                "summary": summary_rows,
                "outputs": {"raw_directory": str(raw_dir), "summary_csv": str(summary_csv),
                            "summary_json": str(summary_json), "plots": str(plot_dir)}}
    summary_csv.parent.mkdir(parents=True, exist_ok=True)
    with summary_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader(); writer.writerows(summary_rows)
    write_json(summary_json, metadata)
    return summary_csv, summary_json, plot_dir


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="experiments/config/rq2_twin_fidelity.yaml")
    parser.add_argument("--api", default=os.getenv("EDGE_SDN_API", "http://localhost:8080"))
    parser.add_argument("--repetitions", type=int, default=None,
                        help="pilot is five attempts; after pilot validation, target 10-15 valid repetitions")
    parser.add_argument("--pilot-validation", help="completed five-run pilot summary JSON required for 10-15 valid repetitions")
    parser.add_argument("--preflight-only", action="store_true",
                        help="verify Spring-configured ADMIN authentication and experiment mode without starting traffic")
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    repetitions = (int(config["pilot"]["attempted_repetitions"])
                   if args.repetitions is None else args.repetitions)
    extended = repetitions > int(config["pilot"]["attempted_repetitions"])
    if repetitions != int(config["pilot"]["attempted_repetitions"]) and not extended:
        print("not run: the registered pilot is exactly five attempts")
        return 1
    if repetitions > int(config["pilot"]["maximum_repetitions"]):
        print("not run: target valid repetitions must be at most 15")
        return 1
    if extended:
        if not args.pilot_validation:
            print("not run: 10-15 valid repetitions require --pilot-validation from a completed five-run pilot")
            return 1
        try:
            validation = json.loads(Path(args.pilot_validation).read_text(encoding="utf-8"))
            pairs = validation.get("paired_repetition_details", [])
            valid_pilot = (validation.get("experiment") == config["experiment"]
                           and validation.get("phase") == "2A"
                           and validation.get("runs_attempted") == 5
                           and validation.get("runs_complete") == 5
                           and not validation.get("runs_failed_or_aborted")
                           and len(pairs) == 5
                           and all(all(p.get(k, {}).get("status") == "paired"
                                       for k in KPI_FIELDS) for p in pairs))
            if not valid_pilot:
                raise ValueError("pilot summary must contain five complete, paired repetitions for all KPIs")
        except Exception as exc:
            print(f"not run: invalid pilot validation record: {exc}")
            return 1
    # Match Spring Boot's property names; environment overrides take precedence.
    try:
        username, password, credential_source = admin_credentials()
    except Exception as exc:
        username = password = None
        credential_source = "unavailable"
    if args.preflight_only:
        if not username or not password:
            print(f"ADMIN preflight failed: {exc if 'exc' in locals() else 'credentials are unavailable'}")
            return 1
        try:
            api = Api(args.api, username, password)
            mode = api.call("GET", "/api/experiments/status")
            if mode.get("role") != "ADMIN":
                print("ADMIN preflight failed: authenticated role is not ADMIN")
                return 1
            if mode.get("experimentMode") is not True:
                print("ADMIN authentication verified; experiment mode is disabled")
                return 2
            print("ADMIN authentication verified; experiment mode is enabled")
            return 0
        except Exception as exc:
            message = str(exc)
            if "HTTP 409" in message and "Experiment mode is disabled" in message:
                print("ADMIN authentication verified; experiment mode is disabled")
                return 2
            print(f"ADMIN preflight failed: {message}")
            return 1
    timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw_dir = ROOT / "results" / "raw" / config["experiment"] / timestamp
    raw_dir.mkdir(parents=True, exist_ok=False)
    (raw_dir / "config.yaml").write_text(config_path.read_text(encoding="utf-8"), encoding="utf-8")
    metadata = {"experiment": config["experiment"], "phase": config["phase"], "status": "not_run",
                "source": "simulation", "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "git_commit": git_commit(), "config_sha256": sha256_file(config_path),
                "python": platform.python_version(), "platform": platform.platform(),
                "cpu": platform.processor(), "cpu_count": os.cpu_count(), "ram_bytes": ram_bytes(),
                "library_versions": library_versions(),
                "parameters": {**config, "target_valid_repetitions": repetitions if extended else None,
                               "attempted_repetitions": 5 if not extended else "up to 15"},
                "environment": {"admin_credentials_present": bool(username and password),
                                "admin_credential_source": credential_source,
                                "experiment_mode_required": True}}
    api = None
    records = []
    try:
        if not username or not password:
            raise RuntimeError("not run: ADMIN credentials are not configured in Spring settings")
        if importlib.util.find_spec("matplotlib") is None:
            raise RuntimeError("not run: matplotlib is required to generate the registered summary plots")
        api = Api(args.api, username, password)
        mode = api.call("GET", "/api/experiments/status")
        if mode.get("experimentMode") is not True or mode.get("role") != "ADMIN":
            raise RuntimeError("not run: backend experiment mode and ADMIN authorization are required")
        ml_status = api.call("GET", "/api/ml/status")
        metadata["ml_predictor"] = validate_ml_predictor(ml_status)
        policy = api.call("GET", "/api/policy")
        pilot = config["pilot"]
        if policy.get("approvalMode") != "MANUAL":
            raise RuntimeError("not run: policy must use MANUAL approval; runner does not change policy")
        if int(policy.get("monitorWindowSec", -1)) != int(pilot["monitoring_window_sec"]):
            raise RuntimeError("not run: policy monitor window must match the registered 180 seconds")
        topology_view = api.call("GET", "/api/topology")
        if not topology_view.get("loaded"):
            raise RuntimeError("not run: topology is not loaded")
        topology = topology_view.get("topology") or {}
        groups = {g.get("name") for g in topology.get("groups", [])}
        if pilot["traffic_class_id"] not in groups:
            raise RuntimeError(f"not run: traffic class {pilot['traffic_class_id']} is absent from loaded topology")
        health_state = health(api)
        check_baseline(api)
        metadata.update({"status": "running", "topology_sha256": sha256_bytes(
                            json.dumps(topology, sort_keys=True).encode()),
                        "traffic_profile_sha256": sha256_bytes(json.dumps({
                            "traffic_class": pilot["traffic_class_id"], "demand_mbps": pilot["demand_mbps"],
                            "protocol": "UDP", "duration_sec": pilot["workload_duration_sec"]},
                            sort_keys=True).encode()),
                        "agent_version": health_state.get("agent", {}).get("agentVersion"),
                        "controller_version": "unavailable through current controller status endpoint",
                        "clock_offset_ms": api.clock_offset_ms})
        write_json(raw_dir / "metadata.json", metadata)
        max_attempts = int(config["pilot"]["maximum_repetitions"]) if extended else repetitions
        order = list(range(1, max_attempts + 1))
        if pilot.get("randomize_repetition_order"):
            random.Random(int(config["seed"])).shuffle(order)
        write_json(raw_dir / "randomization.json", {"seed": int(config["seed"]), "attempt_order": order})
        for run_index, repetition in enumerate(order, start=1):
            if extended and sum(r.get("status") == "complete" for r in records) >= repetitions:
                break
            print(f"Phase 2A pilot {run_index}/{repetitions}: UDP REROUTE repetition {repetition}", flush=True)
            run = record_run(api, config, run_index, repetition, raw_dir)
            records.append(run)
            write_json(raw_dir / "runs.json", records)
            if run.get("cleanup_failure"):
                raise RuntimeError(f"run cleanup failed; aborting pilot: {run['cleanup_failure']}")
        rows = []
        for run in records:
            if run.get("enforcement_id"):
                rows.extend(fetch_experiment_samples(api, run["experiment_id"]))
        with (raw_dir / "twin-vs-live.csv").open("w", newline="", encoding="utf-8") as stream:
            fields = list(rows[0].keys()) if rows else ["source", "experiment_id", "enforcement_id"]
            writer = csv.DictWriter(stream, fieldnames=fields); writer.writeheader(); writer.writerows(rows)
        summary_csv, summary_json, plot_dir = summary_outputs(config, records, rows, raw_dir, timestamp)
        target_met = (sum(r.get("status") == "complete" for r in records) >= repetitions
                      if extended else all(r.get("status") == "complete" for r in records))
        metadata["status"] = "complete" if target_met else "partial"
        metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        metadata["outputs"] = {"summary_csv": str(summary_csv), "summary_json": str(summary_json),
                               "plots": str(plot_dir), "raw_live_csv": str(raw_dir / "twin-vs-live.csv")}
        write_json(raw_dir / "metadata.json", metadata)
        print(summary_csv)
        return 0 if metadata["status"] == "complete" else 1
    except BaseException as exc:
        metadata["status"] = "aborted" if isinstance(exc, KeyboardInterrupt) else "not_run"
        metadata["failure_reason"] = f"{type(exc).__name__}: {exc}"
        metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        if api is not None:
            try:
                for run in records:
                    eid = run.get("enforcement_id")
                    if eid:
                        run["final_cleanup_enforcement"] = revert_if_active(api, int(eid),
                                                                             "RQ2 pilot final cleanup")
                    if run.get("status") == "running":
                        run["status"] = "aborted"
                health(api); check_baseline(api)
                metadata["final_cleanup"] = "healthy_baseline"
            except Exception as cleanup_exc:
                metadata["final_cleanup"] = f"failed: {cleanup_exc}"
        write_json(raw_dir / "metadata.json", metadata)
        write_json(raw_dir / "runs.json", records)
        append_jsonl(raw_dir / "failures.jsonl", {"at_utc": metadata["finished_utc"],
                                                   "status": metadata["status"],
                                                   "reason": metadata["failure_reason"]})
        print(f"not run: {metadata['failure_reason']}")
        return 130 if isinstance(exc, KeyboardInterrupt) else 1


if __name__ == "__main__":
    raise SystemExit(main())
