"""Phase 2A pilot: UDP workload and twin-gated REROUTE only.

The runner changes live Mininet state. It requires a configured ADMIN account,
backend experiment mode, an idle baseline, and MANUAL approval. It never
bypasses the existing twin eligibility gate.
"""
from __future__ import annotations

import argparse
import base64
import copy
from collections import deque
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
from experiments.lib.stats import describe, spearman_correlation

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


def save_run_checkpoint(path: Path, run):
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    for index, existing in enumerate(rows):
        if existing.get("attempt_id") == run["attempt_id"]:
            rows[index] = run
            break
    else:
        rows.append(run)
    temporary = path.with_suffix(path.suffix + ".tmp")
    write_json(temporary, rows)
    temporary.replace(path)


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


def validate_ml_forecast(run, model_version: str, max_age_sec: int, now=None):
    if not run:
        raise RuntimeError("no persisted forecast is available")
    generated = dt.datetime.fromisoformat(run["generatedAt"].replace("Z", "+00:00"))
    now = now or dt.datetime.now(dt.timezone.utc)
    age = (now - generated).total_seconds()
    if age < -30 or age > max_age_sec:
        raise RuntimeError(f"latest forecast is stale or has a future timestamp (age={age:.1f}s)")
    if run.get("provider") != "ML" or run.get("fallbackUsed") is not False:
        raise RuntimeError(f"latest forecast is not an ML forecast (provider={run.get('provider')}, "
                           f"fallbackUsed={run.get('fallbackUsed')})")
    forecasts = run.get("forecasts") or []
    if not forecasts or any(f.get("source") not in {"ML", "ML/SHAP"} for f in forecasts):
        raise RuntimeError("latest forecast contains a non-ML prediction source")
    versions = {f.get("modelVersion") for f in forecasts}
    if versions != {model_version}:
        raise RuntimeError(f"forecast model identity mismatch (expected={model_version}, found={sorted(versions)})")
    return {"run_id": run.get("runId"), "generated_at": run.get("generatedAt"),
            "age_seconds": round(age, 3), "provider": run.get("provider"),
            "fallback_used": run.get("fallbackUsed"), "sources": sorted({f.get("source") for f in forecasts}),
            "model_versions": sorted(versions), "forecast_count": len(forecasts)}


def _link_id(a, b):
    return "-".join(sorted((a, b)))


def shortest_path(topology, start: str, destination: str, excluded_links=()):
    adjacency = {}
    for link in topology["links"]:
        adjacency.setdefault(link["a"], []).append((link["b"], link["id"]))
        adjacency.setdefault(link["b"], []).append((link["a"], link["id"]))
    next_hop = {destination: destination}
    queue = deque([destination])
    excluded = set(excluded_links)
    while queue:
        current = queue.popleft()
        for neighbor, link_id in sorted(adjacency.get(current, []), key=lambda item: item[0]):
            if link_id not in excluded and neighbor not in next_hop:
                next_hop[neighbor] = current
                queue.append(neighbor)
    if start not in next_hop:
        return []
    path = [start]
    while path[-1] != destination:
        path.append(next_hop[path[-1]])
    return path


def _port_towards(topology, switch, neighbor):
    for link in topology["links"]:
        if link["a"] == switch and link["b"] == neighbor:
            return link["aPort"]
        if link["b"] == switch and link["a"] == neighbor:
            return link["bPort"]
    raise RuntimeError(f"topology has no link between {switch} and {neighbor}")


def build_twin_preflight(topology, pilot, twin_min_demand_mbps=1.0, max_flow_rate_mbps=20.0):
    groups = {g["name"]: g for g in topology["groups"]}
    hosts = {h["name"]: h for h in topology["hosts"]}
    servers = [hosts[name] for name in groups["SERVERS"]["hosts"]]
    traffic_class = groups[pilot["traffic_class_id"]]
    target_link = pilot["target_link_id"]
    baseline_path = shortest_path(topology, servers[0]["switchName"], traffic_class["accessSwitch"])
    alternate_path = shortest_path(topology, servers[0]["switchName"], traffic_class["accessSwitch"],
                                   {target_link})
    baseline_links = {_link_id(a, b) for a, b in zip(baseline_path, baseline_path[1:])}
    if target_link not in baseline_links:
        raise RuntimeError(f"configured workload baseline path does not traverse target {target_link}")
    if not alternate_path or target_link in {
            _link_id(a, b) for a, b in zip(alternate_path, alternate_path[1:])}:
        raise RuntimeError(f"no alternative route avoids target {target_link}")

    flows = []
    for switch in topology["switches"]:
        flows.append({"id": f"edge-goto-{switch['name']}", "switchName": switch["name"],
                      "table": 0, "priority": 1, "match": {}, "gotoTable": 1})
    for host in topology["hosts"]:
        # Match the backend's destination-rooted BFS baseline forwarding table.
        next_hop = {host["switchName"]: host["switchName"]}
        queue = deque([host["switchName"]])
        adjacency = {}
        for link in topology["links"]:
            adjacency.setdefault(link["a"], []).append((link["b"], link["id"]))
            adjacency.setdefault(link["b"], []).append((link["a"], link["id"]))
        while queue:
            current = queue.popleft()
            for neighbor, _ in sorted(adjacency.get(current, []), key=lambda item: item[0]):
                if neighbor not in next_hop:
                    next_hop[neighbor] = current
                    queue.append(neighbor)
        for switch in topology["switches"]:
            name = switch["name"]
            if name not in next_hop:
                continue
            output = host["port"] if name == host["switchName"] else _port_towards(
                topology, name, next_hop[name])
            flows.append({"id": f"edge-base-{name}-{host['name']}", "switchName": name,
                          "table": 1, "priority": 100,
                          "match": {"ethType": 2048, "ipv4Dst": f"{host['ip']}/32"},
                          "outputPort": output})

    reroute = []
    class_net = next(g for g in topology["groups"] if g["name"] == pilot["traffic_class_id"])
    server_group = groups["SERVERS"]
    reroute_match = {"ethType": 2048, "ipv4Src": server_group["subnet"],
                     "ipv4Dst": class_net["subnet"]}
    for i, switch in enumerate(alternate_path[:-1]):
        reroute.append({"id": f"edge-preflight-{switch}", "switchName": switch,
                        "table": 0, "priority": 200, "match": reroute_match,
                        "outputPort": _port_towards(topology, switch, alternate_path[i + 1])})

    demand = float(pilot["demand_mbps"])
    other_demands = {g["name"]: twin_min_demand_mbps for g in topology["groups"] if not g["server"]}
    other_demands[pilot["traffic_class_id"]] = demand
    traffic = []
    server_index = 0
    for group in topology["groups"]:
        if group["server"]:
            continue
        destination_hosts = [hosts[name] for name in group["hosts"]]
        per_flow = round(max(0.1, min(max_flow_rate_mbps,
                                      other_demands[group["name"]] / len(destination_hosts))), 2)
        for host in destination_hosts:
            traffic.append({"tag": group["name"], "src": servers[server_index % len(servers)]["name"],
                            "dst": host["name"], "rateMbps": per_flow})
            server_index += 1
    probes = [{"tag": group["name"], "src": servers[0]["name"], "dst": hosts[group["hosts"][0]]["name"]}
              for group in topology["groups"] if not group["server"] and group["hosts"]]
    evidence = {"target_link_id": target_link, "traffic_class_id": pilot["traffic_class_id"],
                "baseline_path": baseline_path, "reroute_path": alternate_path,
                "demand_mbps": demand, "traffic_flow_count": len(traffic),
                "target_class_flow_count": len(class_net["hosts"]),
                "traffic_offered_mbps": round(sum(f["rateMbps"] for f in traffic), 2),
                "candidate_type": "REROUTE", "candidate_policy_eligible_by_topology": True}
    return {"baseline_flows": flows, "candidate_flows": reroute, "traffic": traffic,
            "probes": probes, "evidence": evidence}


def validate_topology_action_eligibility(topology, pilot, actions):
    profile = build_twin_preflight(topology, pilot)
    group = next((g for g in topology["groups"] if g["name"] == pilot["traffic_class_id"]), None)
    if group is None or group["server"]:
        raise RuntimeError("configured traffic class must be a client group")
    eligible = []
    for action in actions:
        if action == "REROUTE":
            eligible.append(action)
        elif action == "RATE_LIMIT" and group["priority"].upper() != "HIGH":
            eligible.append(action)
        else:
            raise RuntimeError(f"{action} is not eligible for traffic class {group['name']} "
                               f"with priority {group['priority']}")
    profile["traffic_class_priority"] = group["priority"]
    profile["eligible_actions"] = eligible
    return profile


def grid_actions(config):
    return config.get("grid", {}).get("actions", [config["pilot"].get("action_type", "REROUTE")])


def _twin_kpis(result, target_link_id):
    flows = result.get("flows") or []
    offered = sum(float(f.get("offeredMbps") or 0) for f in flows)
    delivered = sum(float(f["deliveredMbps"]) if f.get("deliveredMbps") is not None
                    else (float(f["offeredMbps"]) * (1 - float(f["lossPct"]) / 100)
                          if f.get("lossPct") is not None else 0.0) for f in flows)
    loss_sum = sum(float(f["offeredMbps"]) * float(f["lossPct"])
                   for f in flows if f.get("lossPct") is not None)
    loss_weight = sum(float(f["offeredMbps"]) for f in flows if f.get("lossPct") is not None)
    probes = [float(p["avgRttMs"]) for p in (result.get("probes") or [])
              if p.get("avgRttMs") is not None]
    links = result.get("linkUtilization") or {}
    return {"target_link_utilization": links.get(target_link_id),
            "max_link_utilization": result.get("maxLinkUtilization"),
            "protected_latency_ms": sum(probes) / len(probes) if probes else None,
            "protected_loss_pct": loss_sum / loss_weight if loss_weight else None,
            "protected_delivered_mbps": delivered, "protected_offered_mbps": offered,
            "warnings": result.get("warnings") or []}


def twin_raw_improvement(baseline, candidate, improvement_weights):
    def relative(before, after):
        if before is None or after is None or before < 1e-9:
            return 0.0
        return max(-1.0, min(1.0, (before - after) / before))

    def loss_gain(before, after):
        if before is None or after is None or (before < 0.5 and after < 0.5):
            return 0.0
        return max(-1.0, min(1.0, (before - after) / max(before, 1.0)))

    weights = improvement_weights
    weight_sum = sum(float(weights[k]) for k in ("target-link-util", "max-link-util", "latency", "loss"))
    if weight_sum <= 0:
        raise RuntimeError("KPI improvement weights have no positive sum")
    raw = (float(weights["target-link-util"]) * relative(
               baseline["target_link_utilization"], candidate["target_link_utilization"])
           + float(weights["max-link-util"]) * relative(
               baseline["max_link_utilization"], candidate["max_link_utilization"])
           + float(weights["latency"]) * relative(
               baseline["protected_latency_ms"], candidate["protected_latency_ms"])
           + float(weights["loss"]) * loss_gain(
               baseline["protected_loss_pct"], candidate["protected_loss_pct"])) / weight_sum
    return round(raw, 4)


def _agent_call(base, token, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-Edge-Token": token, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base.rstrip("/") + path, data=data, method="POST" if data else "GET",
                                     headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read()) if response.status != 204 else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"twin-agent {path}: HTTP {exc.code}: {detail}") from exc


def _topology_signature(topology):
    return {
        "switches": sorted((s["name"], s["dpid"], s["role"]) for s in topology["switches"]),
        "links": sorted((l["id"], l["a"], l["aPort"], l["b"], l["bPort"], l["capacityMbps"])
                        for l in topology["links"]),
        "hosts": sorted((h["name"], h["ip"], h["group"], h["switchName"], h["port"])
                        for h in topology["hosts"]),
        "groups": sorted((g["name"], g["subnet"], g["accessSwitch"], g["priority"],
                          g["server"], tuple(g["hosts"])) for g in topology["groups"]),
    }


def _record_check(report, name, operation):
    try:
        evidence = operation()
        report["checks"].append({"name": name, "status": "PASS", "evidence": evidence})
        return evidence
    except Exception as exc:
        report["checks"].append({"name": name, "status": "FAIL", "reason": f"{type(exc).__name__}: {exc}"})
        return None


def target_link_forecast(forecast_run, target_link_id):
    forecasts = [forecast for forecast in forecast_run.get("forecasts", [])
                 if forecast.get("linkId") == target_link_id]
    target = max(forecasts, key=lambda forecast: forecast["predictedUtilization"], default=None)
    if target is None:
        raise RuntimeError(f"fresh ML forecast does not include target link {target_link_id}")
    return target


def run_read_only_preflight(api, config, username, password):
    pilot = config["pilot"]
    requirements = config["preflight"]
    report = {"experiment": config["experiment"], "experiment_id": config["experiment_id"],
              "phase": config["phase"], "preflight_started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
              "live_traffic_started": False, "production_policy_changed": False, "checks": []}

    mode = _record_check(report, "ADMIN authentication and experiment mode",
                         lambda: api.call("GET", "/api/experiments/status"))
    if mode and mode.get("role") != "ADMIN":
        report["checks"][-1] = {"name": "ADMIN authentication and experiment mode", "status": "FAIL",
                               "reason": f"authenticated role is {mode.get('role')}, expected ADMIN"}
        mode = None
    if mode and mode.get("experimentMode") is not True:
        report["checks"][-1] = {"name": "ADMIN authentication and experiment mode", "status": "FAIL",
                               "reason": "backend experiment mode is disabled"}
        mode = None

    policy = _record_check(report, "unchanged manual recommendation policy",
                           lambda: api.call("GET", "/api/policy"))
    if policy:
        expected = requirements["policy"]
        differences = {key: {"expected": value, "actual": policy.get(key)}
                       for key, value in expected.items() if policy.get(key) != value}
        if differences:
            report["checks"][-1] = {"name": "unchanged manual recommendation policy", "status": "FAIL",
                                   "reason": f"policy differs from registered values: {differences}",
                                   "evidence": policy}
            policy = None

    ml_status = _record_check(report, "ML service health and trained-model identity",
                              lambda: validate_ml_predictor(api.call("GET", "/api/ml/status")))
    topology_response = _record_check(report, "baseline topology loaded",
                                      lambda: api.call("GET", "/api/topology"))
    topology = None
    if topology_response:
        if topology_response.get("loaded") and topology_response.get("topology"):
            topology = topology_response["topology"]
            report["checks"][-1]["evidence"] = {
                "loaded": True, "switch_count": len(topology["switches"]),
                "link_count": len(topology["links"]), "group_count": len(topology["groups"]),
                "target_link_id": pilot["target_link_id"]}
        else:
            report["checks"][-1] = {"name": "baseline topology loaded", "status": "FAIL",
                                    "reason": topology_response.get("error") or "topology is not loaded"}

    network = _record_check(report, "ODL, live network, and twin health", lambda: health(api))
    if network:
        controller = network.get("controller", {})
        agent = network.get("agent", {})
        if (controller.get("reachable") is not True or int(controller.get("connectedSwitches", 0)) < 1
                or agent.get("status") != "UP" or not agent.get("live") or not agent.get("twin")):
            report["checks"][-1] = {"name": "ODL, live network, and twin health", "status": "FAIL",
                                    "reason": f"network/controller health is incomplete: {controller}, {agent}"}
            network = None
        else:
            report["checks"][-1]["evidence"] = {"odl_reachable": True,
                                                "connected_switches": controller["connectedSwitches"],
                                                "agent_status": agent["status"], "live_up": agent["live"],
                                                "twin_up": agent["twin"]}

    telemetry = _record_check(report, "fresh ODL baseline telemetry", lambda: api.call("GET", "/api/telemetry/latest"))
    if telemetry and (telemetry.get("source") != "ODL" or telemetry.get("stale") is not False):
        report["checks"][-1] = {"name": "fresh ODL baseline telemetry", "status": "FAIL",
                                "reason": f"telemetry source/staleness invalid: {telemetry.get('source')}, "
                                          f"stale={telemetry.get('stale')}"}
        telemetry = None
    elif telemetry:
        report["checks"][-1]["evidence"] = {"source": telemetry.get("source"),
                                            "polled_at": telemetry.get("polledAt"),
                                            "stale": telemetry.get("stale")}

    active = _record_check(report, "no active enforcement or live workload",
                           lambda: {"enforcements": active_enforcements(api),
                                    "live_traffic": (network or {}).get("liveTraffic")})
    active_clear = False
    if active:
        active_actions = active["enforcements"]
        live = active["live_traffic"] or {}
        active_clear = not active_actions and not live.get("running") and int(live.get("streams", 0)) == 0
        if not active_clear:
            report["checks"][-1] = {"name": "no active enforcement or live workload", "status": "FAIL",
                                    "reason": "active enforcement or live workload exists",
                                    "evidence": {"enforcements": active_actions, "live_traffic": live}}

    agent_url = os.getenv("EDGE_AGENT_URL", "http://localhost:8000")
    agent_token = os.getenv("EDGE_AGENT_TOKEN")
    agent_health = None
    agent_topology = None
    if not agent_token:
        report["checks"].append({"name": "twin-agent credentials and topology match",
                                 "status": "FAIL", "reason": "EDGE_AGENT_TOKEN is not configured"})
    else:
        agent_health = _record_check(
            report, "twin-agent credentials and topology match",
            lambda: _agent_call(agent_url, agent_token, "/health"))
        if agent_health:
            try:
                agent_topology = _agent_call(agent_url, agent_token, "/topology")
                if not topology or _topology_signature(topology) != _topology_signature(agent_topology):
                    raise RuntimeError("backend topology differs from twin-agent topology")
                report["checks"][-1]["evidence"] = {
                    "agent_version": agent_health.get("agentVersion"), "twin": agent_health.get("twin"),
                    "topology_matches": True}
            except Exception as exc:
                report["checks"][-1] = {"name": "twin-agent credentials and topology match", "status": "FAIL",
                                        "reason": f"{type(exc).__name__}: {exc}"}
                agent_health = None

    route_evidence = None
    action_eligibility = None
    twin_request = None
    if topology:
        route_evidence = _record_check(
            report, "selected topology link has an alternate workload route",
            lambda: build_twin_preflight(topology, pilot)["evidence"])
        action_eligibility = _record_check(report, "traffic class is eligible for registered actions",
                                           lambda: validate_topology_action_eligibility(
                                               topology, pilot, grid_actions(config)))
        if route_evidence:
            twin_request = build_twin_preflight(topology, pilot)

    def latest_ml_evidence():
        run = api.call("GET", "/api/predictions/latest")
        identity = validate_ml_forecast(run, requirements["expected_model_version"],
                                        int(requirements["max_prediction_age_sec"]))
        return {"run": run, "identity": identity}
    latest_result = _record_check(report, "fresh ML prediction-source identity", latest_ml_evidence)
    latest_run = latest_result["run"] if latest_result else None
    latest = latest_result["identity"] if latest_result else None

    if latest and latest_run:
        _record_check(
            report, "fresh ML forecast covers selected link",
            lambda: target_link_forecast(latest_run, pilot["target_link_id"]))
    else:
        report["checks"].append({"name": "fresh ML forecast covers selected link", "status": "FAIL",
                                 "reason": "fresh ML forecast was not verified"})

    candidate_ready = (mode is not None and policy is not None and ml_status is not None
                       and topology is not None and network is not None and telemetry is not None
                       and active is not None and active_clear and action_eligibility is not None and not any(
                           c["name"] == "twin-agent credentials and topology match" and c["status"] == "FAIL"
                           for c in report["checks"]) and twin_request is not None)
    if candidate_ready:
        try:
            config_doc = yaml.safe_load((ROOT / "backend" / "src" / "main" / "resources"
                                         / "application.yml").read_text(encoding="utf-8"))
            weights = config_doc["edge"]["improvement"]
            if weights != requirements["improvement_weights"]:
                raise RuntimeError(f"configured KPI improvement weights changed: {weights}")
            baseline_request = {"flows": twin_request["baseline_flows"], "meters": [],
                                "traffic": twin_request["traffic"], "probes": twin_request["probes"],
                                "durationSec": 8, "protocol": "UDP"}
            candidate_request = {**baseline_request,
                                 "flows": twin_request["baseline_flows"] + twin_request["candidate_flows"]}
            baseline_result = _agent_call(agent_url, agent_token, "/twin/simulate", baseline_request)
            candidate_result = _agent_call(agent_url, agent_token, "/twin/simulate", candidate_request)
            baseline_kpis = _twin_kpis(baseline_result, pilot["target_link_id"])
            candidate_kpis = _twin_kpis(candidate_result, pilot["target_link_id"])
            raw_improvement = twin_raw_improvement(baseline_kpis, candidate_kpis, weights)
            demands = {g["name"]: float(config_doc["edge"]["twin"]["min-class-demand-mbps"])
                       for g in topology["groups"] if not g["server"]}
            demands[pilot["traffic_class_id"]] = float(pilot["demand_mbps"])
            reroutes = sorted(demands, key=lambda group: (-demands[group], group))
            limits = sorted((group for group in demands
                             if next(g for g in topology["groups"] if g["name"] == group)["priority"].upper()
                             != "HIGH" and demands[group] > 0),
                            key=lambda group: (-demands[group], group))
            ordered_candidates = []
            for index in range(max(len(reroutes), len(limits))):
                if index < len(reroutes):
                    ordered_candidates.append(("REROUTE", reroutes[index]))
                if index < len(limits):
                    ordered_candidates.append(("RATE_LIMIT", limits[index]))
            rank = ordered_candidates.index(("REROUTE", pilot["traffic_class_id"])) + 1
            candidate_count = len(ordered_candidates)
            selectable = raw_improvement > float(policy["minImprovement"])
            details = {**twin_request["evidence"], "candidate_rank": rank,
                       "candidate_count_before_policy_cap": candidate_count,
                       "candidate_count_after_policy_cap": min(candidate_count, int(policy["maxCandidates"])),
                       "policy_max_candidates": policy["maxCandidates"],
                       "min_improvement": policy["minImprovement"],
                       "raw_improvement": raw_improvement, "candidate_status":
                           "SELECTABLE" if selectable else "NO_GAIN",
                       "baseline_twin_kpis": baseline_kpis, "candidate_twin_kpis": candidate_kpis,
                       "baseline_warnings": baseline_result.get("warnings", []),
                       "candidate_warnings": candidate_result.get("warnings", [])}
            passed = (rank <= int(policy["maxCandidates"]) and selectable)
            report["checks"].append({"name": "candidate generation and unchanged-policy twin gate",
                                     "status": "PASS" if passed else "FAIL", "evidence": details,
                                     **({} if passed else {"reason": "candidate is not selectable under "
                                       "the registered minImprovement/maxCandidates policy"})})
        except Exception as exc:
            report["checks"].append({"name": "candidate generation and unchanged-policy twin gate",
                                     "status": "FAIL", "reason": f"{type(exc).__name__}: {exc}"})
    else:
        report["checks"].append({"name": "candidate generation and unchanged-policy twin gate",
                                 "status": "FAIL", "reason": "required service/topology preconditions failed"})

    report["go_no_go"] = "GO" if all(c["status"] == "PASS" for c in report["checks"]) else "NO_GO"
    report["preflight_finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    report["execution_authorized"] = False
    report["checks_summary"] = {status: sum(c["status"] == status for c in report["checks"])
                                for status in ("PASS", "FAIL")}
    return report


def active_enforcements(api: Api):
    rows = api.call("GET", "/api/enforcements")
    return [e for e in rows if e.get("status") in ACTIVE]


def check_baseline(api: Api):
    active = active_enforcements(api)
    if active:
        raise RuntimeError("baseline is not clean; active enforcements exist: "
                           + ", ".join(str(e.get("id")) for e in active))


def validate_attempt_prerequisites(api, config):
    preflight = config["preflight"]
    pilot = config["pilot"]
    mode = api.call("GET", "/api/experiments/status")
    if mode.get("role") != "ADMIN" or mode.get("experimentMode") is not True:
        raise RuntimeError("not run: ADMIN authorization and backend experiment mode are required")
    validate_ml_predictor(api.call("GET", "/api/ml/status"))
    forecast_run = api.call("GET", "/api/predictions/latest")
    validate_ml_forecast(forecast_run, preflight["expected_model_version"],
                         int(preflight["max_prediction_age_sec"]))
    policy = api.call("GET", "/api/policy")
    if any(policy.get(key) != value for key, value in preflight["policy"].items()):
        raise RuntimeError("not run: recommendation policy changed from the registered values")
    target_link_forecast(forecast_run, pilot["target_link_id"])
    network = health(api)
    if network.get("controller", {}).get("reachable") is not True:
        raise RuntimeError("not run: ODL is unreachable")
    telemetry = api.call("GET", "/api/telemetry/latest")
    if telemetry.get("source") != "ODL" or telemetry.get("stale") is not False:
        raise RuntimeError("not run: ODL baseline telemetry is stale or unavailable")
    check_baseline(api)
    live = network.get("liveTraffic") or {}
    if live.get("running") or int(live.get("streams", 0)) > 0:
        raise RuntimeError("not run: an unrelated live workload is active")
    topology = api.call("GET", "/api/topology")
    if not topology.get("loaded") or not topology.get("topology"):
        raise RuntimeError("not run: baseline topology is not loaded")
    spec = validate_topology_action_eligibility(topology["topology"], pilot, config["grid"]["actions"])
    return {"ml_model_version": preflight["expected_model_version"],
            "target_link_id": pilot["target_link_id"],
            "reroute_path": spec["evidence"]["reroute_path"],
            "traffic_class_priority": spec["traffic_class_priority"],
            "eligible_actions": spec["eligible_actions"],
            "policy": policy}


def fresh_recommendation(api: Api, prior_ids: set[int], prediction_run_id: str,
                         timeout_sec: int, poll_sec: int, run_record=None):
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        for item in api.call("GET", "/api/recommendations"):
            if int(item["id"]) in prior_ids:
                continue
            full = api.call("GET", f"/api/recommendations/{item['id']}")
            rec = full.get("recommendation", {})
            if rec.get("predictionRunId") != prediction_run_id:
                continue
            if run_record is not None:
                run_record["recommendation_id"] = int(rec["id"])
                run_record["recommendation_status"] = rec.get("status")
                run_record["target_link_id"] = rec.get("targetLinkId")
                run_record["prediction_source"] = rec.get("predictionSource")
                run_record["predicted_utilization"] = rec.get("predictedUtilization")
                run_record["prediction_confidence"] = rec.get("confidence")
                run_record["candidate_rejections"] = [
                    {"candidate_id": c.get("id"), "action_type": c.get("actionType"),
                     "traffic_class": c.get("trafficClass"), "status": c.get("status"),
                     "raw_improvement": c.get("rawImprovement"), "score": c.get("score"),
                     "note": c.get("note")}
                    for c in full.get("candidates", [])]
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


def complete_cooldown(run, cooldown_sec):
    time.sleep(int(cooldown_sec))
    run["cooldown_sec_applied"] = int(cooldown_sec)


def revert_if_active(api: Api, enforcement_id: int, reason: str):
    state = api.call("GET", f"/api/enforcements/{enforcement_id}")
    if state.get("status") in ACTIVE:
        return api.call("POST", f"/api/enforcements/{enforcement_id}/revert", {"reason": reason})
    return state


def fetch_experiment_samples(api: Api, experiment_id: str):
    text = api.call("GET", "/api/experiments/twin-vs-live.csv")
    return [row for row in csv.DictReader(text.splitlines()) if row.get("experiment_id") == experiment_id]


def summarize_pairs(paired, kpi_name: str, mape_thresholds=None):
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
    thresholds = mape_thresholds or {
        name: fields[2] for name, fields in KPI_FIELDS.items() if name != "loss_pct"
    }
    threshold = thresholds.get(kpi_name)
    mape = ([] if kpi_name == "loss_pct" or threshold is None else
            [abs(row["predicted_delta"] - row["measured_delta"]) / abs(row["measured_delta"]) * 100
             for row in paired if abs(row["measured_delta"]) > float(threshold)])
    small_delta_n = (sum(abs(row["measured_delta"]) <= float(threshold) for row in paired)
                     if kpi_name != "loss_pct" and threshold is not None else 0)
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
        key = (row.get("experiment_id"), str(row.get("enforcement_id")))
        by_experiment.setdefault(key, []).append(row)
    paired_by_kpi = {name: [] for name in KPI_FIELDS}
    details = []
    for run in records:
        if run.get("status") != "complete":
            continue
        run_samples = by_experiment.get((run["experiment_id"], str(run["enforcement_id"])), [])
        baseline = next((s for s in run_samples if s.get("sample_phase") == "baseline_live"), None)
        post = [s for s in run_samples if s.get("sample_phase") == "post_enforcement_live"]
        if baseline is None or not post:
            run["sample_validity"] = "invalid: missing baseline or post-enforcement samples"
            continue
        record = {"run_index": run["run_index"], "experiment_id": run["experiment_id"],
                  "enforcement_id": run["enforcement_id"], "source": "simulation",
                  "protocol": run.get("protocol", "UDP"), "action_type": run.get("action_type", "REROUTE"),
                  "traffic_class_id": run.get("traffic_class_id"), "demand_mbps": run.get("demand_mbps"),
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
                    "protocol": run.get("protocol", "UDP"), "action_type": run.get("action_type", "REROUTE"),
                    "traffic_class_id": run.get("traffic_class_id"), "demand_mbps": run.get("demand_mbps"),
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


def live_measured_improvement(samples, weights):
    baseline = next((sample for sample in samples if sample.get("sample_phase") == "baseline_live"), None)
    post = [sample for sample in samples if sample.get("sample_phase") == "post_enforcement_live"]
    if baseline is None or not post:
        return None

    def mean(field):
        baseline_value = parse_number(baseline.get(field))
        post_values = [parse_number(sample.get(field)) for sample in post]
        post_values = [value for value in post_values if value is not None]
        if baseline_value is None or not post_values:
            return None, None
        return baseline_value, sum(post_values) / len(post_values)

    before_target, after_target = mean("live_target_link_util")
    before_max, after_max = mean("live_max_link_util")
    before_latency, after_latency = mean("live_avg_latency_ms")
    before_loss, after_loss = mean("live_loss_pct")
    required = (before_target, after_target, before_max, after_max, before_latency, after_latency,
                before_loss, after_loss)
    if any(value is None for value in required):
        return None
    before = {"target_link_utilization": before_target, "max_link_utilization": before_max,
              "protected_latency_ms": before_latency, "protected_loss_pct": before_loss}
    after = {"target_link_utilization": after_target, "max_link_utilization": after_max,
             "protected_latency_ms": after_latency, "protected_loss_pct": after_loss}
    return twin_raw_improvement(before, after, weights)


def record_run(api, config, run_index, repetition, raw_dir):
    pilot = config["pilot"]
    protocol = pilot.get("protocol", "UDP").upper()
    action_type = pilot.get("action_type", "REROUTE").upper()
    parallel_streams = int(pilot.get("parallel_streams", 4 if protocol == "TCP" else 1))
    window_size = pilot.get("window_size", "256K")
    experiment_id = str(uuid.uuid4())
    run = {"source": "simulation", "pilot_id": config.get("experiment_id"),
           "attempt_id": str(uuid.uuid4()), "run_index": run_index, "repetition": repetition,
           "experiment_id": experiment_id, "protocol": protocol, "action_type": action_type,
           "traffic_class_id": pilot["traffic_class_id"], "demand_mbps": float(pilot["demand_mbps"]),
           "parallel_streams": parallel_streams, "window_size": window_size,
           "status": "running", "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
           "evaluation_run_id": None, "evaluation_state": "not_started",
           "enforcement_id": None, "recommendation_id": None, "candidate_id": None}
    checkpoint_path = raw_dir / "runs.json"
    save_run_checkpoint(checkpoint_path, run)
    started_traffic = False
    try:
        run["pre_traffic_gates"] = validate_attempt_prerequisites(api, config)
        prior_ids = {int(r["id"]) for r in api.call("GET", "/api/recommendations")}
        traffic_status = api.call("POST", "/api/scenarios/live-traffic", {
            "demands": {pilot["traffic_class_id"]: float(pilot["demand_mbps"])},
            "durationSec": int(pilot["workload_duration_sec"]), "protocol": protocol,
            "experimentMode": "RQ2_TWIN_FIDELITY", "experimentId": experiment_id,
            "parallelStreams": parallel_streams, "windowSize": window_size,
        })
        started_traffic = True
        run["workload_status"] = traffic_status
        offered_for_class = (traffic_status.get("offeredByClass") or {}).get(pilot["traffic_class_id"])
        if (traffic_status.get("protocol") != protocol
                or int(traffic_status.get("streams", 0)) < 1
                or offered_for_class is None
                or abs(float(offered_for_class) - float(pilot["demand_mbps"])) > 0.05
                or (protocol == "TCP" and (
                    int(traffic_status.get("parallelStreams", 0)) != parallel_streams
                    or traffic_status.get("windowSize") != window_size))
                or traffic_status.get("experimentId") != experiment_id):
            raise RuntimeError(f"generated {protocol} workload did not match registered profile: {traffic_status}")
        time.sleep(int(pilot["workload_startup_sec"]))
        evaluation = api.call("POST", "/api/recommendations/evaluate", {
            "protocol": protocol, "experimentMode": "RQ2_TWIN_FIDELITY",
            "parallelStreams": parallel_streams, "windowSize": window_size,
            "demands": {pilot["traffic_class_id"]: float(pilot["demand_mbps"])},
        })
        run["evaluation_run_id"] = evaluation["runId"]
        run["prediction_run_id"] = evaluation["runId"]
        run["evaluation_provider"] = evaluation.get("provider")
        run["evaluation_state"] = "started"
        save_run_checkpoint(checkpoint_path, run)
        if evaluation.get("provider") != "ML":
            raise RuntimeError(f"evaluation did not use required ML provider: {evaluation.get('provider')}")
        recommendation = fresh_recommendation(api, prior_ids, evaluation["runId"],
                                              int(pilot["recommendation_timeout_sec"]),
                                              int(pilot["poll_interval_sec"]), run)
        run["evaluation_state"] = "recommendation_received"
        rec = recommendation["recommendation"]
        run["recommendation_id"] = int(rec["id"])
        save_run_checkpoint(checkpoint_path, run)
        if rec.get("targetLinkId") != pilot["target_link_id"]:
            raise RuntimeError(f"forecast target {rec.get('targetLinkId')} does not match registered "
                               f"REROUTE target {pilot['target_link_id']}")
        eligible = [c for c in recommendation.get("candidates", [])
                    if c.get("status") == "SELECTABLE" and c.get("actionType") == action_type
                    and c.get("trafficClass") == pilot["traffic_class_id"]]
        candidate = min(eligible, key=lambda c: c.get("rankNo", float("inf"))) if eligible else None
        if candidate is None:
            raise RuntimeError(f"recommendation has no twin-selectable {action_type} candidate for "
                               f"{pilot['traffic_class_id']}")
        run["candidate_id"] = int(candidate["id"])
        run["candidate_raw_improvement"] = candidate.get("rawImprovement")
        run["candidate_status"] = candidate.get("status")
        run["baseline_twin_kpi"] = json.loads(rec["baselineKpiJson"]) if rec.get("baselineKpiJson") else None
        run["candidate_twin_kpi"] = json.loads(candidate["twinKpiJson"]) if candidate.get("twinKpiJson") else None
        save_run_checkpoint(checkpoint_path, run)
        if not run["baseline_twin_kpi"] or not run["candidate_twin_kpi"]:
            raise RuntimeError("recommendation did not preserve both baseline and candidate twin KPIs")
        if rec.get("status") != "PENDING_APPROVAL":
            raise RuntimeError(f"expected existing manual approval state; got {rec.get('status')}")
        selectable_for_class = [item for item in recommendation.get("candidates", [])
                                if item.get("status") == "SELECTABLE"
                                and item.get("trafficClass") == pilot["traffic_class_id"]
                                and item.get("rawImprovement") is not None]
        ranking_config = config.get("grid", {}).get("ranking_test", {})
        ranking_enabled = ranking_config.get("enabled", False)
        if ranking_enabled and len(selectable_for_class) >= int(
                ranking_config.get("minimum_selectable_candidates", 2)):
            trial_candidates = [candidate] + [item for item in selectable_for_class
                                              if item["id"] != candidate["id"]]
            run["ranking_status"] = "running"
        else:
            trial_candidates = [candidate]
            run["ranking_status"] = "not_available" if ranking_enabled else "not_requested"
        run["ranking_trials"] = []
        run["enforcement_ids"] = []
        primary_samples_valid = False
        for trial_index, trial_candidate in enumerate(trial_candidates):
            trial_record = {"candidate_id": int(trial_candidate["id"]),
                            "action_type": trial_candidate["actionType"],
                            "traffic_class_id": trial_candidate["trafficClass"],
                            "predicted_improvement": trial_candidate.get("rawImprovement"),
                            "status": "running"}
            run["ranking_trials"].append(trial_record)
            try:
                if trial_index > 0:
                    api.call("POST", f"/api/experiments/recommendations/{rec['id']}/rearm")
                approved = api.call("POST", f"/api/recommendations/{rec['id']}/approve", {
                    "candidateId": int(trial_candidate["id"]),
                    "comment": f"RQ2 Phase {config['phase']} candidate trial {experiment_id}"})
                enforcement_id = approved.get("enforcementId")
                if enforcement_id is None:
                    raise RuntimeError("ordinary approval endpoint returned no enforcement id")
                enforcement_id = int(enforcement_id)
                run["enforcement_ids"].append(enforcement_id)
                if trial_index == 0:
                    run["enforcement_id"] = enforcement_id
                save_run_checkpoint(checkpoint_path, run)
                state = wait_monitor(api, enforcement_id, int(pilot["monitoring_window_sec"]),
                                     int(pilot["poll_interval_sec"]))
                trial_record["enforcement_id"] = enforcement_id
                trial_record["enforcement_final_status"] = state.get("status")
                if state.get("status") == "ROLLED_BACK":
                    raise RuntimeError("automatic rollback occurred before the registered monitoring window ended")
                final = revert_if_active(api, enforcement_id,
                                         "RQ2 candidate trial complete; restore baseline routing")
                trial_record["revert_status"] = final.get("status")
                if final.get("status") != "REVERTED":
                    raise RuntimeError(f"manual revert did not restore baseline; status={final.get('status')}")
                health(api)
                check_baseline(api)
                trial_samples = [sample for sample in fetch_experiment_samples(api, experiment_id)
                                 if str(sample.get("enforcement_id")) == str(enforcement_id)]
                baseline_count = sum(sample.get("sample_phase") == "baseline_live" for sample in trial_samples)
                post_count = sum(sample.get("sample_phase") == "post_enforcement_live"
                                 for sample in trial_samples)
                trial_record["baseline_sample_count"] = baseline_count
                trial_record["post_sample_count"] = post_count
                if baseline_count != 1 or post_count < 1:
                    raise RuntimeError("candidate trial is missing its baseline or post-enforcement samples")
                measured = live_measured_improvement(
                    trial_samples, config.get("preflight", {}).get("improvement_weights", {}))
                trial_record["measured_improvement"] = measured
                trial_record["status"] = "complete" if measured is not None else "invalid"
                if trial_candidate["id"] == candidate["id"]:
                    run["baseline_sample_count"] = baseline_count
                    run["post_sample_count"] = post_count
                    run["revert_status"] = final.get("status")
                    primary_samples_valid = True
                sample_file = raw_dir / f"samples_{run_index:02d}_candidate_{trial_candidate['id']}.csv"
                with sample_file.open("w", newline="", encoding="utf-8") as stream:
                    writer = csv.DictWriter(stream, fieldnames=list(trial_samples[0]))
                    writer.writeheader()
                    writer.writerows(trial_samples)
            except Exception as exc:
                trial_record["status"] = "failed"
                trial_record["failure_reason"] = f"{type(exc).__name__}: {exc}"
                if trial_index == 0:
                    raise
                run["ranking_status"] = "partial"
                break
        if not primary_samples_valid:
            raise RuntimeError("primary grid candidate did not produce a valid live KPI pair")
        if run["ranking_status"] == "running":
            run["ranking_status"] = ("complete" if all(item.get("status") == "complete"
                                                        for item in run["ranking_trials"])
                                     else "partial")
        api.call("POST", "/api/scenarios/live-traffic/stop")
        started_traffic = False
        complete_cooldown(run, pilot["cooldown_sec"])
        health(api)
        check_baseline(api)
        samples = fetch_experiment_samples(api, experiment_id)
        with (raw_dir / f"samples_{run_index:02d}.csv").open("w", newline="", encoding="utf-8") as stream:
            if samples:
                writer = csv.DictWriter(stream, fieldnames=list(samples[0].keys()))
                writer.writeheader(); writer.writerows(samples)
        run["status"] = "complete"
    except BaseException as exc:
        run["status"] = "aborted" if isinstance(exc, KeyboardInterrupt) else "failed"
        run["failure_reason"] = f"{type(exc).__name__}: {exc}"
    finally:
        enforcement_ids = run.get("enforcement_ids", [run.get("enforcement_id")])
        for eid in enforcement_ids:
            if eid is None:
                continue
            try:
                cleanup = revert_if_active(api, int(eid), "RQ2 pilot cleanup")
                run.setdefault("cleanup_enforcement_statuses", {})[str(eid)] = cleanup.get("status")
            except Exception as exc:
                run["cleanup_failure"] = (run.get("cleanup_failure", "") + f" revert {eid}: {exc}").strip()
        if started_traffic:
            try:
                api.call("POST", "/api/scenarios/live-traffic/stop")
                run["traffic_stopped_in_cleanup"] = True
            except Exception as exc:
                run["cleanup_failure"] = (run.get("cleanup_failure", "") + f" stop traffic: {exc}").strip()
        if run.get("status") != "complete":
            complete_cooldown(run, pilot["cooldown_sec"])
        try:
            health(api); check_baseline(api)
            run["cleanup_health"] = "healthy_baseline"
        except Exception as exc:
            run["cleanup_health"] = "failed"
            run["cleanup_failure"] = (run.get("cleanup_failure", "") + f" final health/baseline: {exc}").strip()
        if run.get("cleanup_failure"):
            run["status"] = "failed"
            run["failure_reason"] = (run.get("failure_reason", "") + " cleanup failed: "
                                     + run["cleanup_failure"]).strip()
    run["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    append_jsonl(raw_dir / "runs.jsonl", run)
    save_run_checkpoint(checkpoint_path, run)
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


def grid_summary_outputs(config, records, samples, raw_dir, timestamp, summary_root=None):
    paired_by_kpi, paired_records = build_paired_runs(records, samples)
    grid = config["grid"]
    mape_thresholds = config["analysis"]["mape_min_abs_actual_delta"]
    required_n = int(grid["repetitions_per_cell"])
    conditions = [(protocol, action, float(demand))
                  for protocol in grid["protocols"]
                  for action in grid["actions"]
                  for demand in grid["demand_levels_mbps"]]
    rows = []
    for protocol, action, demand in conditions:
        for kpi in KPI_FIELDS:
            pairs = [pair for pair in paired_by_kpi[kpi]
                     if pair["protocol"] == protocol and pair["action_type"] == action
                     and float(pair["demand_mbps"]) == demand]
            stats = summarize_pairs(pairs, kpi, mape_thresholds)
            status = "not run" if stats["n"] == 0 else (
                "complete" if stats["n"] >= required_n else "partial")
            rows.append({"source": "simulation", "n": stats["n"], "status": status,
                         "protocol": protocol, "action_type": action, "demand_mbps": demand,
                         "kpi": kpi, "unit": KPI_FIELDS[kpi][3], "required_n": required_n,
                         "mean_absolute_error": stats["mae"],
                         "mae_ci95_low": stats["mae_ci95"][0], "mae_ci95_high": stats["mae_ci95"][1],
                         "rmse": stats["rmse"], "rmse_ci95_low": stats["rmse_ci95"][0],
                         "rmse_ci95_high": stats["rmse_ci95"][1], "signed_bias": stats["signed_bias"],
                         "bias_ci95_low": stats["bias_ci95"][0], "bias_ci95_high": stats["bias_ci95"][1],
                         "mape_percent": stats["mape_percent"], "mape_n": stats["mape_n"],
                         "mape_zero_or_small_delta_n": stats["mape_zero_or_small_delta_n"],
                         "mape_not_applicable_n": stats["mape_not_applicable_n"]})

    ranking_trials = [trial for run in records if run.get("ranking_status") in {"complete", "partial"}
                      for trial in run.get("ranking_trials", [])
                      if trial.get("status") == "complete"
                      and trial.get("predicted_improvement") is not None
                      and trial.get("measured_improvement") is not None]
    predicted = [float(trial["predicted_improvement"]) for trial in ranking_trials]
    measured = [float(trial["measured_improvement"]) for trial in ranking_trials]
    if len(ranking_trials) >= 2 and len(set(predicted)) > 1 and len(set(measured)) > 1:
        correlation = spearman_correlation(predicted, measured)
        ranking_status = "complete"
        rho, p_value = correlation["rho"], correlation["p_value"]
    else:
        ranking_status = "not run"
        rho = p_value = None
    ranking_row = {"source": "simulation", "n": len(ranking_trials), "status": ranking_status,
                   "metric": "spearman_twin_vs_live_candidate_improvement",
                   "rho": rho, "p_value": p_value}

    summary_root = summary_root or ROOT / "results" / "summary"
    summary_root.mkdir(parents=True, exist_ok=True)
    summary_csv = summary_root / f"rq2_twin_fidelity_grid_{timestamp}.csv"
    summary_json = summary_root / f"rq2_twin_fidelity_grid_{timestamp}.json"
    ranking_csv = summary_root / f"rq2_twin_fidelity_grid_ranking_{timestamp}.csv"
    for path in (summary_csv, summary_json, ranking_csv):
        if path.exists():
            raise FileExistsError(f"refusing to overwrite existing result: {path}")
    with summary_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with ranking_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(ranking_row))
        writer.writeheader()
        writer.writerow(ranking_row)
    cells_complete = all(row["status"] == "complete" for row in rows)
    ranking_complete = ranking_status == "complete"
    metadata = {"experiment": config["experiment"], "experiment_id": config["experiment_id"],
                "phase": config["phase"], "source": "simulation",
                "status": "complete" if cells_complete and ranking_complete else "partial",
                "valid_unit": "one aggregated repetition per protocol/action/demand cell",
                "post_samples_aggregated": "mean of available 15-second samples within enforcement window",
                "runs_attempted": len(records),
                "runs_complete": sum(run.get("status") == "complete" for run in records),
                "runs_failed_or_aborted": [run for run in records if run.get("status") != "complete"],
                "paired_repetition_details": paired_records,
                "grid_summary": rows, "ranking_trials": ranking_trials,
                "ranking_summary": ranking_row,
                "outputs": {"raw_directory": str(raw_dir), "summary_csv": str(summary_csv),
                            "summary_json": str(summary_json), "ranking_csv": str(ranking_csv)}}
    write_json(summary_json, metadata)
    return summary_csv, summary_json, ranking_csv, cells_complete and ranking_complete


def grid_condition_order(grid, max_attempts, seed):
    conditions = []
    rng = random.Random(seed)
    cells = [{"protocol": protocol, "action_type": action, "demand_mbps": float(demand)}
             for protocol in grid["protocols"] for action in grid["actions"]
             for demand in grid["demand_levels_mbps"]]
    for attempt in range(1, max_attempts + 1):
        round_conditions = [dict(cell, repetition=attempt) for cell in cells]
        rng.shuffle(round_conditions)
        conditions.extend(round_conditions)
    return conditions


def run_grid(args, config_path, config):
    grid = config["grid"]
    repetitions = int(grid["repetitions_per_cell"] if args.repetitions_per_cell is None
                      else args.repetitions_per_cell)
    max_attempts = int(grid.get("max_attempts_per_cell", repetitions))
    if repetitions < 1:
        print("not run: repetitions per grid cell must be positive")
        return 1
    if max_attempts < repetitions:
        print("not run: maximum attempts per cell cannot be below the valid repetition target")
        return 1
    if (set(grid["protocols"]) != {"UDP", "TCP"}
            or set(grid["actions"]) != {"REROUTE", "RATE_LIMIT"}
            or len(grid["demand_levels_mbps"]) != 3):
        print("not run: grid must register UDP/TCP, REROUTE/RATE_LIMIT, and three demand levels")
        return 1
    if any(float(level) <= 0 for level in grid["demand_levels_mbps"]):
        print("not run: registered demand levels must be positive")
        return 1
    pilot = config["pilot"]
    tcp = grid["tcp"]
    try:
        username, password, credential_source = admin_credentials()
    except RuntimeError as exc:
        username = password = None
        credential_source = "unavailable"
        credential_error = str(exc)
    else:
        credential_error = None

    if args.preflight_only:
        if not username or not password:
            print(f"not run: {credential_error}")
            return 1
        api = Api(args.api, username, password)
        report = run_read_only_preflight(api, config, username, password)
        timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        report_path = ROOT / "results" / "preflight" / f"{config['experiment_id']}_{timestamp}.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        if report_path.exists():
            print(f"not run: refusing to overwrite preflight report {report_path}")
            return 1
        report["config_sha256"] = sha256_file(config_path)
        write_json(report_path, report)
        print(f"Preflight: {report.get('go_no_go', 'NO_GO')}")
        print(f"Report: {report_path}")
        return 0 if report.get("go_no_go") == "GO" else 2

    timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw_dir = ROOT / "results" / "raw" / config["experiment"] / timestamp
    raw_dir.mkdir(parents=True, exist_ok=False)
    (raw_dir / "config.yaml").write_text(config_path.read_text(encoding="utf-8"), encoding="utf-8")
    conditions = grid_condition_order(grid, max_attempts, int(config["seed"]))
    if not grid.get("randomize_condition_order", True):
        conditions.sort(key=lambda c: (c["repetition"], c["protocol"], c["action_type"],
                                       c["demand_mbps"]))
    metadata = {"experiment": config["experiment"], "experiment_id": config["experiment_id"],
                "phase": config["phase"], "source": "simulation", "status": "not_run",
                "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "git_commit": git_commit(), "config_sha256": sha256_file(config_path),
                "python": platform.python_version(), "platform": platform.platform(),
                "cpu": platform.processor(), "cpu_count": os.cpu_count(), "ram_bytes": ram_bytes(),
                "library_versions": library_versions(), "parameters": config,
                "planned_cells": len(grid["protocols"]) * len(grid["actions"]) * len(grid["demand_levels_mbps"]),
                "planned_repetitions_per_cell": repetitions,
                "maximum_attempts_per_cell": max_attempts,
                "planned_valid_repetitions": len(grid["protocols"]) * len(grid["actions"])
                    * len(grid["demand_levels_mbps"]) * repetitions,
                "planned_attempts": len(conditions),
                "environment": {"admin_credentials_present": bool(username and password),
                                "admin_credential_source": credential_source,
                                "experiment_mode_required": True}}
    write_json(raw_dir / "metadata.json", metadata)
    write_json(raw_dir / "randomization.json", {
        "seed": int(config["seed"]), "order": conditions,
        "tcp_parallel_streams_per_flow": int(tcp["parallel_streams_per_flow"]),
        "tcp_window_size": tcp["window_size"]})
    records = []
    api = None
    try:
        if not username or not password:
            raise RuntimeError(f"not run: {credential_error}")
        if importlib.util.find_spec("matplotlib") is None:
            raise RuntimeError("not run: matplotlib is required by the existing RQ2 runner")
        api = Api(args.api, username, password)
        mode = api.call("GET", "/api/experiments/status")
        if mode.get("role") != "ADMIN" or mode.get("experimentMode") is not True:
            raise RuntimeError("not run: backend experiment mode and ADMIN authorization are required")
        policy = api.call("GET", "/api/policy")
        if (policy.get("approvalMode") != "MANUAL"
                or int(policy.get("monitorWindowSec", -1)) != int(pilot["monitoring_window_sec"])):
            raise RuntimeError("not run: registered manual approval and monitoring window are required")
        health_state = health(api)
        check_baseline(api)
        preflight = run_read_only_preflight(api, config, username, password)
        write_json(raw_dir / "preflight.json", preflight)
        if preflight.get("go_no_go") != "GO":
            raise RuntimeError("not run: read-only ML, topology, target, twin and safety preflight returned NO_GO")
        topology_view = api.call("GET", "/api/topology")
        topology = topology_view.get("topology") or {}
        metadata.update({"status": "running", "preflight": preflight,
                         "topology_sha256": sha256_bytes(json.dumps(topology, sort_keys=True).encode()),
                         "traffic_profile_sha256": sha256_bytes(json.dumps({
                             "traffic_class": pilot["traffic_class_id"],
                             "demand_levels_mbps": grid["demand_levels_mbps"],
                             "protocols": grid["protocols"], "tcp": tcp}, sort_keys=True).encode()),
                         "agent_version": health_state.get("agent", {}).get("agentVersion"),
                         "controller_version": "unavailable through current controller status endpoint",
                         "clock_offset_ms": api.clock_offset_ms})
        write_json(raw_dir / "metadata.json", metadata)
        valid_per_cell = {}
        for run_index, condition in enumerate(conditions, start=1):
            cell_key = (condition["protocol"], condition["action_type"], condition["demand_mbps"])
            if valid_per_cell.get(cell_key, 0) >= repetitions:
                continue
            trial_config = copy.deepcopy(config)
            trial_config["pilot"].update({
                "protocol": condition["protocol"], "action_type": condition["action_type"],
                "demand_mbps": condition["demand_mbps"],
                "parallel_streams": int(tcp["parallel_streams_per_flow"])
                    if condition["protocol"] == "TCP" else 1,
                "window_size": tcp["window_size"],
            })
            print("RQ2 grid {}/{}: {} {} {} Mbps repetition {}".format(
                run_index, len(conditions), condition["protocol"], condition["action_type"],
                condition["demand_mbps"], condition["repetition"]), flush=True)
            run = record_run(api, trial_config, run_index, condition["repetition"], raw_dir)
            run["grid_attempt"] = condition["repetition"]
            if run.get("status") == "complete":
                valid_per_cell[cell_key] = valid_per_cell.get(cell_key, 0) + 1
                run["valid_repetition"] = valid_per_cell[cell_key]
            records.append(run)
            write_json(raw_dir / "runs.json", records)
            if run.get("cleanup_failure"):
                raise RuntimeError(f"run cleanup failed; aborting grid: {run['cleanup_failure']}")

        experiment_ids = {run["experiment_id"] for run in records if run.get("enforcement_id")}
        export = api.call("GET", "/api/experiments/twin-vs-live.csv")
        reader = csv.DictReader(export.splitlines())
        rows = [row for row in reader if row.get("experiment_id") in experiment_ids]
        with (raw_dir / "twin-vs-live.csv").open("w", newline="", encoding="utf-8") as stream:
            fields = reader.fieldnames or ["source", "n", "experiment_id", "enforcement_id"]
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        summary_csv, summary_json, ranking_csv, complete = grid_summary_outputs(
            config, records, rows, raw_dir, timestamp)
        metadata["status"] = "complete" if complete else "partial"
        metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        metadata["outputs"] = {"summary_csv": str(summary_csv), "summary_json": str(summary_json),
                               "ranking_csv": str(ranking_csv), "raw_live_csv": str(raw_dir / "twin-vs-live.csv")}
        write_json(raw_dir / "metadata.json", metadata)
        if not complete:
            print("not run: one or more cells lack 30 valid repetitions or ranking data is insufficient")
            return 1
        print(summary_csv)
        return 0
    except BaseException as exc:
        metadata["status"] = "aborted" if isinstance(exc, KeyboardInterrupt) else "not_run"
        metadata["failure_reason"] = f"{type(exc).__name__}: {exc}"
        metadata["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        if api is not None:
            try:
                for run in records:
                    for enforcement_id in run.get("enforcement_ids", [run.get("enforcement_id")]):
                        if enforcement_id:
                            revert_if_active(api, int(enforcement_id), "RQ2 grid final cleanup")
                api.call("POST", "/api/scenarios/live-traffic/stop")
                health(api)
                check_baseline(api)
                metadata["final_cleanup"] = "healthy_baseline"
            except Exception as cleanup_exc:
                metadata["final_cleanup"] = f"failed: {cleanup_exc}"
        write_json(raw_dir / "metadata.json", metadata)
        append_jsonl(raw_dir / "failures.jsonl", {"at_utc": metadata["finished_utc"],
                                                   "status": metadata["status"],
                                                   "reason": metadata["failure_reason"]})
        print(f"not run: {metadata['failure_reason']}")
        return 130 if isinstance(exc, KeyboardInterrupt) else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="experiments/config/rq2_twin_fidelity.yaml")
    parser.add_argument("--api", default=os.getenv("EDGE_SDN_API", "http://localhost:8080"))
    parser.add_argument("--repetitions", type=int, default=None,
                        help="pilot is five attempts; after pilot validation, target 10-15 valid repetitions")
    parser.add_argument("--repetitions-per-cell", type=int, default=None,
                        help="RQ2 grid shakedown override; confirmatory runs require the registered 30 per cell")
    parser.add_argument("--pilot-validation", help="completed five-run pilot summary JSON required for 10-15 valid repetitions")
    parser.add_argument("--preflight-only", action="store_true",
                        help="run service/topology/prediction/twin gates without generating live traffic")
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if config.get("phase") == "2B":
        if args.repetitions is not None:
            print("not run: use --repetitions-per-cell with an RQ2 Phase 2B config")
            return 1
        return run_grid(args, config_path, config)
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
        if config.get("preflight"):
            api = Api(args.api, username, password)
            try:
                report = run_read_only_preflight(api, config, username, password)
            except Exception as preflight_exc:
                report = {"experiment": config["experiment"], "experiment_id": config.get("experiment_id"),
                          "phase": config["phase"], "go_no_go": "NO_GO",
                          "live_traffic_started": False, "production_policy_changed": False,
                          "execution_authorized": False,
                          "checks": [{"name": "read-only preflight", "status": "FAIL",
                                      "reason": f"{type(preflight_exc).__name__}: {preflight_exc}"}],
                          "preflight_finished_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
            report_path = ROOT / "results" / "preflight" / f"{config['experiment_id']}.json"
            if report_path.exists():
                print(f"preflight report already exists; refusing to overwrite: {report_path}")
                return 1
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report["config_sha256"] = sha256_file(config_path)
            report["config_path"] = str(config_path.relative_to(ROOT))
            write_json(report_path, report)
            print(f"Preflight: {report['go_no_go']}")
            print(f"Report: {report_path}")
            for check in report.get("checks", []):
                print(f"{check['status']}: {check['name']}"
                      + (f" — {check['reason']}" if check.get("reason") else ""))
            return 0 if report["go_no_go"] == "GO" else 2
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
    metadata = {"experiment": config["experiment"], "experiment_id": config.get("experiment_id"),
                "phase": config["phase"], "status": "not_run",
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
