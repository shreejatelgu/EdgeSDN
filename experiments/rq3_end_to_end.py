"""Authorized RQ3 runner and paired episode-level analysis.

This runner controls a live testbed. It never runs without --execute and it
preserves every failed attempt in the timestamped raw output directory.
"""
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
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
from experiments.lib.stats import describe, friedman_posthoc_holm, friedman_test, mean

MODES = ("NO_ACTION", "REACTIVE_THRESHOLD", "EDGE_NO_TWIN_GATE", "EDGE_EVENT_UNAWARE",
         "EDGE_MANUAL", "EDGE_AUTO")
METRICS = ("congestion_minutes", "mean_loss_pct", "p95_latency_ms", "throughput_mbps",
           "time_to_mitigate_seconds", "recovery_seconds", "action_count")


class Api:
    def __init__(self, base: str, username: str, password: str):
        auth = base64.b64encode(f"{username}:{password}".encode()).decode()
        self.base = base.rstrip("/")
        self.headers = {"Authorization": f"Basic {auth}", "Accept": "application/json"}

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = response.read()
                content_type = response.headers.get("Content-Type", "")
                if "text/csv" in content_type:
                    return payload.decode("utf-8")
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{method} {path}: HTTP {exc.code}: "
                               f"{exc.read().decode('utf-8', 'replace')}") from exc


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def write_json(path: Path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")


def append_jsonl(path: Path, value):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, allow_nan=False) + "\n")
        stream.flush()


def host_metadata():
    try:
        import psutil
        ram = int(psutil.virtual_memory().total)
    except ImportError:
        ram = None
    versions = {}
    for package in ("PyYAML", "numpy", "scipy"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = "not installed"
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "unavailable"
    return {"git_commit": commit, "python": platform.python_version(), "libraries": versions,
            "host": platform.platform(), "cpu_count": os.cpu_count(), "ram_bytes": ram}


def credentials():
    username, password = os.getenv("EDGE_SECURITY_ADMIN_USERNAME"), os.getenv("EDGE_SECURITY_ADMIN_PASSWORD")
    if not username or not password:
        raise RuntimeError("Set EDGE_SECURITY_ADMIN_USERNAME and EDGE_SECURITY_ADMIN_PASSWORD; "
                           "repository defaults are not used by experiment runners")
    return username, password


def read_csv(text: str):
    return list(csv.DictReader(text.splitlines()))


def csv_write(path: Path, rows):
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def preflight(api: Api):
    api.call("GET", "/api/experiments/status")
    network = api.call("GET", "/api/network/status")
    agent = network.get("agent", {})
    controller = network.get("controller", {})
    if agent.get("status") != "UP" or not agent.get("live") or not agent.get("twin"):
        raise RuntimeError(f"Mininet/twin-agent health preflight failed: {agent}")
    if controller.get("reachable") is not True or int(controller.get("connectedSwitches", 0)) < 1:
        raise RuntimeError(f"SDN controller health preflight failed: {controller}")
    active = api.call("GET", "/api/experiments/control-mode")
    if active.get("active"):
        raise RuntimeError("An RQ3 control-mode session is already active")
    pending = [item for item in api.call("GET", "/api/enforcements") or []
               if item.get("status") in {"APPLYING", "MONITORING", "VERIFIED", "ACTIVE"}]
    if pending:
        raise RuntimeError(f"Network has active/in-progress enforcement before RQ3: {pending}")
    return network


def restore_baseline(api: Api):
    api.call("POST", "/api/scenarios/live-traffic/stop")
    for enforcement in api.call("GET", "/api/enforcements") or []:
        if enforcement.get("status") in {"APPLYING", "MONITORING", "VERIFIED", "ACTIVE"}:
            eid = enforcement.get("id")
            api.call("POST", f"/api/enforcements/{eid}/revert", {"reason": "RQ3 baseline restore"})
    health = api.call("GET", "/api/network/status")
    agent = health.get("agent", {})
    controller = health.get("controller", {})
    if (agent.get("status") != "UP" or not agent.get("live") or not agent.get("twin")
            or controller.get("reachable") is not True
            or int(controller.get("connectedSwitches", 0)) < 1):
        raise RuntimeError(f"Network health check failed after baseline restore: {health}")
    still_active = [item for item in api.call("GET", "/api/enforcements") or []
                    if item.get("status") in {"APPLYING", "MONITORING", "VERIFIED", "ACTIVE"}]
    if still_active:
        raise RuntimeError(f"Enforcements remain after baseline restore: {still_active}")


def create_events(api: Api, scenario, started_at):
    ids = []
    for item in scenario.get("events", []):
        start = started_at + dt.timedelta(seconds=int(item["start_offset_seconds"]))
        event = api.call("POST", "/api/events", {
            "name": item["name"],
            "type": item["type"],
            "startTime": start.isoformat().replace("+00:00", "Z"),
            "durationMinutes": int(item["duration_minutes"]),
            "expectedIntensity": float(item["expected_intensity"]),
            "affectedGroups": item.get("affected_groups", []),
            "description": f"RQ3 {scenario['scenario']} randomized episode",
        })
        ids.append(event["id"])
    return ids


def record_mark(api: Api, marker: str):
    api.call("POST", "/api/experiments/control-mode/marker", {"marker": marker})


def approve_pending(api: Api, mode: str):
    if mode not in {"EDGE_NO_TWIN_GATE", "EDGE_EVENT_UNAWARE", "EDGE_MANUAL"}:
        return
    for recommendation in api.call("GET", "/api/recommendations?status=PENDING_APPROVAL") or []:
        if recommendation.get("controlMode") == mode:
            api.call("POST", f"/api/recommendations/{recommendation['id']}/approve", {})
            return


def episode_samples(api: Api, duration: int, mode: str, threshold: float, session_id: str):
    sample_path_rows = []
    above = False
    mitigation_marker_seen = False
    began = time.monotonic()
    next_approval_check = began
    while time.monotonic() - began < duration:
        sampled_at = utc_now().isoformat()
        telemetry = api.call("GET", "/api/telemetry/latest")
        links = telemetry.get("links", [])
        max_util = max((float(link.get("utilization", 0.0)) for link in links), default=None)
        sample_path_rows.append({"sampled_at": sampled_at, "max_utilization": max_util})
        now_above = max_util is not None and max_util >= threshold
        if now_above and not above:
            record_mark(api, "CONGESTION_START")
        elif above and not now_above:
            record_mark(api, "CONGESTION_END")
        above = now_above
        if mode in {"EDGE_NO_TWIN_GATE", "EDGE_EVENT_UNAWARE", "EDGE_MANUAL"} \
                and time.monotonic() >= next_approval_check:
            approve_pending(api, mode)
            next_approval_check = time.monotonic() + 5
        if mode == "EDGE_AUTO" and time.monotonic() - began > 10:
            pending = api.call("GET", "/api/recommendations?status=PENDING_APPROVAL") or []
            if any(item.get("controlMode") == mode for item in pending):
                raise RuntimeError("EDGE_AUTO left a recommendation pending; low-risk AUTO policy is required")
        time.sleep(max(0, 1 - (time.monotonic() - began) % 1))
    return sample_path_rows


def run_episode(api: Api, scenario, mode, repetition, seed, config, raw_dir: Path):
    attempt_id = str(uuid.uuid4())
    run = {"attempt_id": attempt_id, "scenario": scenario["scenario"], "control_mode": mode,
           "repetition_index": repetition, "seed": seed, "source": scenario["source"], "status": "started",
           "started_at": utc_now().isoformat()}
    event_ids = []
    session_id = None
    samples = []
    failure = None
    try:
        restore_baseline(api)
        episode_start = utc_now() + dt.timedelta(seconds=5)
        event_ids = create_events(api, scenario, episode_start)
        session = api.call("POST", "/api/experiments/control-mode", {
            "controlMode": mode, "theta": float(config["theta"]),
            "consecutiveSamples": int(config["consecutive_threshold_samples"]),
            "scenario": scenario["scenario"], "protectedClassIds": scenario["protected_class_ids"],
            "repetitionIndex": repetition, "seed": seed,
        })
        session_id = session["sessionId"]
        run["session_id"] = session_id
        run["mode_started_at"] = session["startedAt"]
        wait_seconds = max(0, (episode_start - utc_now()).total_seconds())
        if wait_seconds:
            time.sleep(wait_seconds)
        traffic_id = str(uuid.uuid4())
        api.call("POST", "/api/scenarios/live-traffic", {
            "demands": {scenario["traffic_class_id"]: float(scenario["demand_mbps"])},
            "durationSec": int(scenario["workload_duration_seconds"]),
            "protocol": "UDP", "experimentId": traffic_id,
        })
        samples = episode_samples(api, int(scenario["workload_duration_seconds"]), mode,
                                  float(config["theta"]), session_id)
        run["status"] = "completed"
    except Exception as exc:
        failure = f"{type(exc).__name__}: {exc}"
        run["status"] = "failed"
        run["failure_reason"] = failure
    except KeyboardInterrupt:
        failure = "KeyboardInterrupt: episode aborted by operator"
        run["status"] = "aborted"
        run["failure_reason"] = failure
        raise
    finally:
        try:
            api.call("POST", "/api/scenarios/live-traffic/stop")
        except Exception as exc:
            failure = (failure + "; " if failure else "") + f"stop traffic failed: {exc}"
        if session_id:
            try:
                api.call("DELETE", "/api/experiments/control-mode")
            except Exception as exc:
                failure = (failure + "; " if failure else "") + f"deactivate failed: {exc}"
        for event_id in event_ids:
            try:
                api.call("DELETE", f"/api/events/{event_id}")
            except Exception as exc:
                failure = (failure + "; " if failure else "") + f"delete event {event_id} failed: {exc}"
        try:
            restore_baseline(api)
            time.sleep(int(scenario.get("cooldown_seconds", config["design"]["cooldown_seconds"])))
            api.call("GET", "/api/network/status")
        except Exception as exc:
            failure = (failure + "; " if failure else "") + f"cleanup failed: {exc}"
        if session_id:
            try:
                rows = read_csv(api.call("GET", "/api/experiments/rq3-metrics.csv"))
                rows = [row for row in rows if row.get("session_id") == session_id]
                csv_write(raw_dir / f"metrics-{session_id}.csv", rows)
                run["metric_samples"] = len(rows)
            except Exception as exc:
                failure = (failure + "; " if failure else "") + f"metrics export failed: {exc}"
        if failure and run["status"] != "aborted":
            run["status"] = "failed"
            run["failure_reason"] = failure
        run["telemetry_samples"] = samples
        run["ended_at"] = utc_now().isoformat()
        append_jsonl(raw_dir / "attempts.jsonl", run)
    return run


def run_experiment(args):
    config = yaml.safe_load((ROOT / "experiments" / "config" / "rq3_closed_loop.yaml").read_text(encoding="utf-8"))
    scenario_dir = ROOT / "experiments" / "scenarios"
    scenarios = [yaml.safe_load(path.read_text(encoding="utf-8"))
                 for path in sorted(scenario_dir.glob("*.yaml"))]
    timestamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    raw_dir = ROOT / "results" / "raw" / config["experiment"] / timestamp
    raw_dir.mkdir(parents=True, exist_ok=False)
    target = int(config["pilot_valid_repetitions_per_condition"] if args.pilot
                 else config["confirmatory_valid_repetitions_per_scenario_condition"])
    metadata = {**host_metadata(), "created_at": utc_now().isoformat(), "status": "started",
                "parameters": config, "scenarios": [item["scenario"] for item in scenarios],
                "scenario_parameters": scenarios,
                "run_type": "pilot" if args.pilot else "confirmatory",
                "target_valid_repetitions_per_condition": target}
    write_json(raw_dir / "metadata.json", metadata)
    try:
        api = Api(args.api, *credentials())
        network = preflight(api)
        metadata["preflight"] = {"status": "passed", "network": network}
        write_json(raw_dir / "metadata.json", metadata)
        rng = random.Random(int(config["seeds"][0]))
        completion_counts = {}
        for scenario in scenarios:
            scenario_complete = 0
            for repetition in range(int(config["max_attempts_per_scenario_condition"])):
                seed = int(config["seeds"][repetition % len(config["seeds"])])
                order = list(MODES)
                rng.shuffle(order)
                block_runs = []
                for mode in order:
                    result = run_episode(api, scenario, mode, repetition, seed, config, raw_dir)
                    block_runs.append(result)
                if all(run["status"] == "completed" for run in block_runs):
                    scenario_complete += 1
                append_jsonl(raw_dir / "blocks.jsonl", {
                    "scenario": scenario["scenario"], "repetition_index": repetition, "seed": seed,
                    "complete": all(run["status"] == "completed" for run in block_runs),
                    "order": order,
                })
                if scenario_complete >= target:
                    break
            completion_counts[scenario["scenario"]] = scenario_complete
        metadata["status"] = "complete" if all(count >= target for count in completion_counts.values()) else "incomplete"
        metadata["completed_blocks_by_scenario"] = completion_counts
        write_json(raw_dir / "metadata.json", metadata)
        print(f"Raw RQ3 attempts saved to {raw_dir}")
        return 0
    except Exception as exc:
        metadata["status"] = "failed"
        metadata["failure_reason"] = f"{type(exc).__name__}: {exc}"
        write_json(raw_dir / "metadata.json", metadata)
        print(f"not run: {metadata['failure_reason']}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        metadata["status"] = "aborted"
        metadata["failure_reason"] = "KeyboardInterrupt: experiment aborted by operator"
        write_json(raw_dir / "metadata.json", metadata)
        print(f"aborted: raw output preserved in {raw_dir}", file=sys.stderr)
        return 130


def episode_metrics(rows, theta):
    by_time = {}
    markers = []
    for row in rows:
        marker = row.get("event_marker")
        if marker:
            markers.append((row.get("sampled_at"), marker))
        if not row.get("link_id"):
            continue
        at = row.get("sampled_at")
        entry = by_time.setdefault(at, {"utilizations": [], "loss": [], "p95": [], "throughput": []})
        for key, column in (("utilizations", "utilization"), ("loss", "loss_pct"),
                            ("p95", "latency_p95_ms"), ("throughput", "throughput_mbps")):
            try:
                value = float(row[column])
                if value == value and (key == "utilizations" or not entry[key]):
                    entry[key].append(value)
            except (TypeError, ValueError, KeyError):
                pass
    ordered = sorted((at, data) for at, data in by_time.items() if at)
    util_series = [(at, max(data["utilizations"]) if data["utilizations"] else None)
                   for at, data in ordered]
    above = [(at, util) for at, util in util_series if util is not None and util >= theta]
    congestion_minutes = sum(1 for _, util in above) / 60.0
    values = {}
    for metric, key in (("mean_loss_pct", "loss"), ("p95_latency_ms", "p95"),
                        ("throughput_mbps", "throughput")):
        samples = [v for _, data in ordered for v in data[key]]
        values[metric] = mean(samples) if samples else None
    mitigation_times = [at for at, marker in markers if marker == "mitigation_applied"]
    congestion_start = next((at for at, marker in markers if marker == "congestion_start"), None)
    recoveries = []
    if mitigation_times:
        mitigation = mitigation_times[0]
        for at, util in util_series:
            if at >= mitigation and util is not None and util < theta:
                recoveries.append(max(0.0, (dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
                                             - dt.datetime.fromisoformat(mitigation.replace("Z", "+00:00")))
                                      .total_seconds()))
                break
    values["congestion_minutes"] = congestion_minutes
    observation_seconds = 0.0
    if len(ordered) > 1:
        observation_seconds = max(0.0, (dt.datetime.fromisoformat(ordered[-1][0].replace("Z", "+00:00"))
                                         - dt.datetime.fromisoformat(ordered[0][0].replace("Z", "+00:00")))
                                 .total_seconds())
    starts = [at for at, marker in markers if marker == "congestion_start"]
    mitigation = mitigation_times[0] if mitigation_times else None
    if starts and mitigation:
        time_to_mitigate = max(0.0, (
            dt.datetime.fromisoformat(mitigation.replace("Z", "+00:00"))
            - dt.datetime.fromisoformat(starts[0].replace("Z", "+00:00"))).total_seconds())
        mitigation_censored = False
    elif starts and ordered:
        time_to_mitigate = max(0.0, (
            dt.datetime.fromisoformat(ordered[-1][0].replace("Z", "+00:00"))
            - dt.datetime.fromisoformat(starts[0].replace("Z", "+00:00"))).total_seconds())
        mitigation_censored = True
    else:
        time_to_mitigate = 0.0
        mitigation_censored = False
    values["time_to_mitigate_seconds"] = time_to_mitigate
    values["mitigation_censored"] = mitigation_censored
    recovery_start = mitigation or (starts[0] if starts else None)
    if recoveries:
        recovery_seconds = recoveries[0]
    elif recovery_start and ordered:
        recovery_seconds = max(0.0, (
            dt.datetime.fromisoformat(ordered[-1][0].replace("Z", "+00:00"))
            - dt.datetime.fromisoformat(recovery_start.replace("Z", "+00:00"))).total_seconds())
    else:
        recovery_seconds = 0.0
    values["recovery_seconds"] = recovery_seconds
    values["recovery_censored"] = recovery_start is not None and not bool(recoveries)
    values["action_count"] = float(len(mitigation_times))
    return values


def analyze(raw_dir: Path):
    required = (raw_dir / "metadata.json", raw_dir / "attempts.jsonl", raw_dir / "blocks.jsonl")
    if not all(path.exists() for path in required):
        print("not run: timestamped raw metadata, attempts, or pairing blocks are missing", file=sys.stderr)
        return 2
    metadata = json.loads((raw_dir / "metadata.json").read_text(encoding="utf-8"))
    if metadata.get("run_type") != "confirmatory":
        print("not run: pilot episodes are feasibility-only and cannot populate the confirmatory summary",
              file=sys.stderr)
        return 2
    attempts = [json.loads(line) for line in (raw_dir / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
    complete_blocks = [json.loads(line) for line in (raw_dir / "blocks.jsonl").read_text(encoding="utf-8").splitlines()
                       if json.loads(line).get("complete")]
    target = int(metadata["target_valid_repetitions_per_condition"])
    expected = {(block["scenario"], block["repetition_index"], block["seed"]) for block in complete_blocks}
    summaries = []
    for scenario in sorted({run["scenario"] for run in attempts}):
        by_condition = {mode: {} for mode in MODES}
        source = next((run["source"] for run in attempts if run["scenario"] == scenario), "not run")
        for run in attempts:
            if run["scenario"] != scenario or run["status"] != "completed" or not run.get("session_id"):
                continue
            key = (scenario, run["repetition_index"], run["seed"])
            path = raw_dir / f"metrics-{run['session_id']}.csv"
            if not path.exists():
                continue
            metrics = episode_metrics(read_csv(path.read_text(encoding="utf-8")), 0.8)
            by_condition[run["control_mode"]][key] = metrics
        paired = sorted(key for key in expected if key[0] == scenario
                        and all(key in by_condition[mode] for mode in MODES))
        if len(paired) < target:
            print(f"not run: {scenario} has {len(paired)}/{target} complete paired blocks", file=sys.stderr)
            return 2
        for metric in METRICS:
            arrays = [[by_condition[mode][key][metric] for key in paired] for mode in MODES]
            if any(any(value is None for value in values) for values in arrays):
                print(f"not run: missing {metric} observations for {scenario}", file=sys.stderr)
                return 2
            overall = friedman_test(arrays)
            posthoc = friedman_posthoc_holm(arrays, MODES)
            for mode, values in zip(MODES, arrays):
                d = describe(values)
                summaries.append({"scenario": scenario, "metric": metric, "control_mode": mode,
                                  "source": source, "n": d["n"], "mean": d["mean"],
                                  "std": d["std"], "ci95_low": d["ci95_low"], "ci95_high": d["ci95_high"],
                                  "test": "friedman", "statistic": overall["statistic"],
                                  "p_value": overall["p_value"], "p_value_holm": "",
                                  "effect_size": overall["kendalls_w"],
                                  "recovery_censored_n": sum(
                                      by_condition[mode][key]["recovery_censored"] for key in paired)
                                  if metric == "recovery_seconds" else "",
                                  "mitigation_censored_n": sum(
                                      by_condition[mode][key]["mitigation_censored"] for key in paired)
                                  if metric == "time_to_mitigate_seconds" else ""})
            for comparison in posthoc:
                differences = [arrays[MODES.index(comparison["left"])][index]
                               - arrays[MODES.index(comparison["right"])][index]
                               for index in range(len(paired))]
                difference_summary = describe(differences)
                summaries.append({"scenario": scenario, "metric": metric,
                                  "control_mode": comparison["left"] + "_vs_" + comparison["right"],
                                  "source": source, "n": difference_summary["n"],
                                  "mean": difference_summary["mean"], "std": difference_summary["std"],
                                  "ci95_low": difference_summary["ci95_low"],
                                  "ci95_high": difference_summary["ci95_high"], "test": "paired_wilcoxon",
                                  "statistic": comparison["statistic"], "p_value": comparison["p_value"],
                                  "p_value_holm": comparison["p_value_holm"],
                                  "effect_size": comparison["rank_biserial"],
                                  "recovery_censored_n": "", "mitigation_censored_n": ""})
    if not summaries:
        print("not run: no complete RQ3 blocks are available", file=sys.stderr)
        return 2
    output = ROOT / "results" / "summary" / "rq3_end_to_end.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        print(f"not run: refusing to overwrite existing summary {output}", file=sys.stderr)
        return 2
    csv_write(output, summaries)
    print(f"RQ3 summary written to {output}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8080")
    parser.add_argument("--execute", action="store_true", help="run live testbed episodes")
    parser.add_argument("--pilot", action="store_true", help="use the registered feasibility sample size")
    parser.add_argument("--analyze", type=Path, help="analyze one timestamped raw directory")
    args = parser.parse_args()
    if args.analyze:
        return analyze(args.analyze)
    if not args.execute:
        parser.error("live RQ3 runs require the explicit --execute flag")
    return run_experiment(args)


if __name__ == "__main__":
    raise SystemExit(main())
