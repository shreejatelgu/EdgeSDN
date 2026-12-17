import datetime as dt
import importlib.util
import re
from pathlib import Path

from experiments.rq2_twin_fidelity import (
    build_paired_runs,
    grid_summary_outputs,
    build_twin_preflight,
    complete_cooldown,
    fresh_recommendation,
    grid_condition_order,
    live_measured_improvement,
    shortest_path,
    summarize_pairs,
    target_link_forecast,
    validate_topology_action_eligibility,
    validate_ml_forecast,
    validate_ml_predictor,
)
import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
GRID_CONFIG = ROOT / "experiments" / "config" / "rq2_twin_fidelity_grid.yaml"


def load_grid_config():
    return yaml.safe_load(GRID_CONFIG.read_text(encoding="utf-8"))


def test_pairing_aggregates_samples_within_repetition():
    run = {"status": "complete", "run_index": 1, "experiment_id": "exp-1", "enforcement_id": 9}
    samples = [
        {"experiment_id": "exp-1", "enforcement_id": "9", "sample_phase": "baseline_live",
         "live_target_link_util": "0.50",
         "live_avg_latency_ms": "20", "live_loss_pct": "1",
         "baseline_twin_target_link_util": "0.40", "baseline_twin_latency_ms": "10",
         "baseline_twin_loss_pct": "0", "twin_target_link_util": "0.30",
         "twin_latency_ms": "8", "twin_loss_pct": "0"},
        {"experiment_id": "exp-1", "enforcement_id": "9",
         "sample_phase": "post_enforcement_live", "t_offset_sec": "15",
         "live_target_link_util": "0.40", "live_avg_latency_ms": "18", "live_loss_pct": "0.5",
         "twin_target_link_util": "0.30", "twin_latency_ms": "8", "twin_loss_pct": "0"},
        {"experiment_id": "exp-1", "enforcement_id": "9",
         "sample_phase": "post_enforcement_live", "t_offset_sec": "30",
         "live_target_link_util": "0.30", "live_avg_latency_ms": "16", "live_loss_pct": "0.5",
         "twin_target_link_util": "0.30", "twin_latency_ms": "8", "twin_loss_pct": "0"},
    ]

    paired, details = build_paired_runs([run], samples)

    assert len(paired["target_link_util"]) == 1
    assert paired["target_link_util"][0]["measured_delta"] == pytest.approx(-0.15)
    assert paired["target_link_util"][0]["predicted_delta"] == pytest.approx(-0.1)
    assert paired["avg_latency_ms"][0]["measured_delta"] == pytest.approx(-3)
    assert paired["loss_pct"][0]["measured_delta"] == pytest.approx(-0.5)
    assert details[0]["target_link_util"]["n_post_samples"] == 2


def test_missing_baseline_is_retained_as_invalid_not_paired():
    run = {"status": "complete", "run_index": 1, "experiment_id": "exp-2", "enforcement_id": 10}
    paired, details = build_paired_runs([run], [
        {"experiment_id": "exp-2", "enforcement_id": "10",
         "sample_phase": "post_enforcement_live", "t_offset_sec": "15"}
    ])

    assert all(not rows for rows in paired.values())
    assert run["sample_validity"].startswith("invalid:")
    assert details == []


def test_packet_loss_uses_percentage_points_and_omits_mape():
    result = summarize_pairs([{"predicted_delta": -1.0, "measured_delta": -0.5}], "loss_pct",
                             {"loss_pct": 0.01})

    assert result["mae"] == 0.5
    assert result["mape_percent"] is None
    assert result["mape_not_applicable_n"] == 1


def test_mape_requires_actual_delta_to_strictly_exceed_registered_threshold():
    thresholds = load_grid_config()["analysis"]["mape_min_abs_actual_delta"]
    pairs = [
        {"predicted_delta": 0.02, "measured_delta": 0.01},
        {"predicted_delta": 0.03, "measured_delta": 0.02},
    ]

    result = summarize_pairs(pairs, "target_link_util", thresholds)

    assert result["mape_n"] == 1
    assert result["mape_zero_or_small_delta_n"] == 1
    assert result["mape_percent"] == pytest.approx(50)


def test_no_valid_pairs_has_complete_not_run_summary_shape():
    result = summarize_pairs([], "target_link_util")

    assert result["n"] == 0
    assert result["mae"] is None
    assert result["mape_not_applicable_n"] == 0


def test_runner_requires_reachable_trained_ml_predictor():
    info = validate_ml_predictor({"activeProvider": "ML", "reachable": True,
                                  "modelInfo": {"isTrainedModel": True,
                                                "modelVersion": "lstm-test", "type": "LstmForecaster"}})
    assert info["model_version"] == "lstm-test"

    with pytest.raises(RuntimeError, match="reachable trained ML predictor"):
        validate_ml_predictor({"activeProvider": "RULE_BASED", "reachable": False,
                               "modelInfo": {"isTrainedModel": False}})


def test_preflight_routes_around_target_and_builds_configured_workload():
    topology = {
        "switches": [{"name": name, "dpid": i, "role": "CORE" if name in {"c1", "c2"} else "ACCESS"}
                     for i, name in enumerate(("a1", "a6", "c1", "c2", "d1", "d4"), 1)],
        "links": [
            {"id": "a1-d1", "a": "a1", "aPort": 1, "b": "d1", "bPort": 1, "capacityMbps": 20},
            {"id": "c1-d1", "a": "c1", "aPort": 1, "b": "d1", "bPort": 2, "capacityMbps": 30},
            {"id": "c2-d1", "a": "c2", "aPort": 1, "b": "d1", "bPort": 3, "capacityMbps": 30},
            {"id": "c1-d4", "a": "c1", "aPort": 2, "b": "d4", "bPort": 1, "capacityMbps": 30},
            {"id": "c2-d4", "a": "c2", "aPort": 2, "b": "d4", "bPort": 2, "capacityMbps": 30},
            {"id": "a6-d4", "a": "a6", "aPort": 1, "b": "d4", "bPort": 3, "capacityMbps": 50},
        ],
        "hosts": [
            {"name": f"h1n{i}", "ip": f"10.0.1.{i}", "group": "EXAM_HALL",
             "switchName": "a1", "port": i + 1} for i in range(1, 5)
        ] + [
            {"name": "h10n1", "ip": "10.0.10.1", "group": "SERVERS", "switchName": "a6", "port": 2},
            {"name": "h10n2", "ip": "10.0.10.2", "group": "SERVERS", "switchName": "a6", "port": 3},
        ],
        "groups": [
            {"name": "EXAM_HALL", "subnet": "10.0.1.0/24", "accessSwitch": "a1",
             "priority": "HIGH", "server": False, "hosts": [f"h1n{i}" for i in range(1, 5)]},
            {"name": "SERVERS", "subnet": "10.0.10.0/24", "accessSwitch": "a6",
             "priority": "HIGH", "server": True, "hosts": ["h10n1", "h10n2"]},
        ],
    }
    assert shortest_path(topology, "a6", "a1") == ["a6", "d4", "c1", "d1", "a1"]
    pilot = {"target_link_id": "c1-d4", "traffic_class_id": "EXAM_HALL", "demand_mbps": 25}

    profile = build_twin_preflight(topology, pilot)

    assert profile["evidence"]["reroute_path"] == ["a6", "d4", "c2", "d1", "a1"]
    assert profile["evidence"]["target_class_flow_count"] == 4
    assert sum(flow["rateMbps"] for flow in profile["traffic"] if flow["tag"] == "EXAM_HALL") == 25
    assert all(flow["priority"] == 200 for flow in profile["candidate_flows"])


def test_registered_lab_is_eligible_for_both_actions_in_actual_topology_and_policy():
    topology_path = ROOT / "twin-agent" / "agent" / "topology.py"
    spec = importlib.util.spec_from_file_location("edge_sdn_actual_topology", topology_path)
    topology_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(topology_module)
    topology = topology_module.compute_spec()
    config = load_grid_config()

    eligibility = validate_topology_action_eligibility(topology, config["pilot"],
                                                       config["grid"]["actions"])

    assert eligibility["traffic_class_priority"] == "MEDIUM"
    assert eligibility["eligible_actions"] == ["REROUTE", "RATE_LIMIT"]
    assert eligibility["evidence"]["baseline_path"] == ["a6", "d4", "c1", "d1", "a2"]
    assert eligibility["evidence"]["reroute_path"] == ["a6", "d4", "c2", "d1", "a2"]

    policy_source = (ROOT / "backend" / "src" / "main" / "java" / "com" / "edgesdn"
                     / "policy" / "PolicyConfig.java").read_text(encoding="utf-8")
    policy = config["preflight"]["policy"]
    expected_java_fields = {
        "approvalMode": r"ApprovalMode\.MANUAL",
        "minImprovement": r"0\.05",
        "rateLimitFraction": r"0\.60",
        "maxCandidates": r"3",
        "congestionUtilThreshold": r"0\.80",
        "congestionRiskThreshold": r"0\.50",
        "monitorWindowSec": r"180",
    }
    for field, literal in expected_java_fields.items():
        match = re.search(rf"\b{field}\s*=\s*({literal})\s*;", policy_source)
        assert match, f"{field} in the registered YAML must match PolicyConfig.java"
        yaml_value = policy[field]
        if field == "approvalMode":
            assert str(yaml_value).upper() == match.group(1).split(".")[-1]
        else:
            assert float(yaml_value) == pytest.approx(float(match.group(1)))


def test_grid_yaml_matches_registered_repetition_workload_and_separate_ranking():
    config = load_grid_config()

    assert config["grid"]["repetitions_per_cell"] == 30
    assert config["grid"]["max_attempts_per_cell"] == 60
    assert len(config["grid"]["protocols"]) * len(config["grid"]["actions"]) \
        * len(config["grid"]["demand_levels_mbps"]) == 12
    assert config["pilot"]["workload_duration_sec"] == 900
    assert config["pilot"]["monitoring_window_sec"] == 180
    assert config["pilot"]["live_sample_interval_sec"] == 15
    assert config["pilot"]["cooldown_sec"] == 30
    assert config["grid"]["ranking_test"]["statistical_unit"] == "candidate_trial"
    assert config["grid"]["ranking_test"]["counts_toward_grid_repetitions"] is False
    assert config["analysis"]["mape_min_abs_actual_delta"] == {
        "target_link_util": 0.01, "avg_latency_ms": 1.0,
    }
    assert config["analysis"]["mape_not_applicable"] == ["loss_pct"]
    assert config["analysis"]["mape_inclusion_rule"] == \
        "abs_actual_delta_strictly_greater_than_threshold"


def test_candidate_ranking_trials_do_not_inflate_grid_repetition_count(tmp_path):
    config = load_grid_config()
    run = {
        "status": "complete", "run_index": 1, "experiment_id": "grid-1",
        "enforcement_id": 11, "protocol": "UDP", "action_type": "REROUTE",
        "demand_mbps": 10.0, "ranking_status": "complete",
        "ranking_trials": [
            {"status": "complete", "predicted_improvement": 0.1, "measured_improvement": 0.2},
            {"status": "complete", "predicted_improvement": 0.3, "measured_improvement": 0.4},
        ],
    }
    base = {
        "experiment_id": "grid-1", "enforcement_id": "11",
        "live_target_link_util": "0.5", "live_avg_latency_ms": "20", "live_loss_pct": "2",
        "baseline_twin_target_link_util": "0.4", "baseline_twin_latency_ms": "10",
        "baseline_twin_loss_pct": "1", "twin_target_link_util": "0.3",
        "twin_latency_ms": "8", "twin_loss_pct": "0.5",
    }
    samples = [
        dict(base, sample_phase="baseline_live"),
        dict(base, sample_phase="post_enforcement_live", t_offset_sec="15",
             live_target_link_util="0.4", live_avg_latency_ms="18", live_loss_pct="1.5"),
    ]

    _, summary_json, _, _ = grid_summary_outputs(
        config, [run], samples, tmp_path / "raw", "test", summary_root=tmp_path / "summary")

    summary = __import__("json").loads(summary_json.read_text(encoding="utf-8"))
    cell = next(row for row in summary["grid_summary"]
                if row["protocol"] == "UDP" and row["action_type"] == "REROUTE"
                and row["demand_mbps"] == 10.0 and row["kpi"] == "target_link_util")
    assert cell["n"] == 1
    assert summary["ranking_summary"]["n"] == 2


def test_failed_attempt_cooldown_is_applied_offline(monkeypatch):
    slept = []
    monkeypatch.setattr("experiments.rq2_twin_fidelity.time.sleep", slept.append)
    run = {"status": "failed"}

    complete_cooldown(run, 30)

    assert slept == [30]
    assert run["cooldown_sec_applied"] == 30


def test_ml_forecast_must_be_fresh_and_identify_expected_model():
    now = dt.datetime.now(dt.timezone.utc)
    forecast = {"runId": "run-1", "generatedAt": now.isoformat(), "provider": "ML", "fallbackUsed": False,
                "forecasts": [{"source": "ML/SHAP", "modelVersion": "lstm-test"}]}

    identity = validate_ml_forecast(forecast, "lstm-test", 180, now)

    assert identity["run_id"] == "run-1"
    assert identity["sources"] == ["ML/SHAP"]
    stale = dict(forecast, generatedAt=(now - dt.timedelta(minutes=5)).isoformat())
    with pytest.raises(RuntimeError, match="stale"):
        validate_ml_forecast(stale, "lstm-test", 180, now)
    fallback = dict(forecast, provider="RULE_BASED")
    with pytest.raises(RuntimeError, match="not an ML forecast"):
        validate_ml_forecast(fallback, "lstm-test", 180, now)


def test_target_preflight_requires_forecast_coverage_not_preload_congestion():
    forecast = {"forecasts": [
        {"linkId": "c1-d4", "predictedUtilization": 0.2},
        {"linkId": "c2-d4", "predictedUtilization": 0.8},
    ]}

    assert target_link_forecast(forecast, "c1-d4")["predictedUtilization"] == 0.2
    with pytest.raises(RuntimeError, match="does not include target link"):
        target_link_forecast(forecast, "c1-d1")


def test_terminal_recommendation_is_recorded_before_runner_raises():
    class FakeApi:
        def call(self, method, path):
            if path == "/api/recommendations":
                return [{"id": 7}]
            if path == "/api/recommendations/7":
                return {"recommendation": {"id": 7, "predictionRunId": "run-7",
                                           "status": "NO_ACTION_RECOMMENDED", "targetLinkId": "a2-d1",
                                           "predictionSource": "ML/SHAP", "predictedUtilization": 0.9,
                                           "confidence": 0.8},
                        "candidates": [{"id": 8, "actionType": "RATE_LIMIT", "trafficClass": "LAB",
                                        "status": "NO_GAIN", "rawImprovement": -0.1}]}
            raise AssertionError(path)

    record = {}
    with pytest.raises(RuntimeError, match="NO_ACTION_RECOMMENDED"):
        fresh_recommendation(FakeApi(), set(), "run-7", 1, 0, record)

    assert record["recommendation_id"] == 7
    assert record["recommendation_status"] == "NO_ACTION_RECOMMENDED"
    assert record["candidate_rejections"][0]["status"] == "NO_GAIN"


def test_candidate_replay_samples_are_paired_by_enforcement_id():
    run = {"status": "complete", "run_index": 1, "experiment_id": "exp-3", "enforcement_id": 11}
    samples = [
        {"experiment_id": "exp-3", "enforcement_id": "11", "sample_phase": "baseline_live",
         "live_target_link_util": "0.8", "live_avg_latency_ms": "20", "live_loss_pct": "1",
         "baseline_twin_target_link_util": "0.6", "baseline_twin_latency_ms": "10",
         "baseline_twin_loss_pct": "0", "twin_target_link_util": "0.5",
         "twin_latency_ms": "8", "twin_loss_pct": "0"},
        {"experiment_id": "exp-3", "enforcement_id": "11",
         "sample_phase": "post_enforcement_live", "live_target_link_util": "0.7",
         "live_avg_latency_ms": "18", "live_loss_pct": "0.5",
         "twin_target_link_util": "0.5", "twin_latency_ms": "8", "twin_loss_pct": "0"},
        {"experiment_id": "exp-3", "enforcement_id": "12", "sample_phase": "baseline_live",
         "live_target_link_util": "0.1"},
        {"experiment_id": "exp-3", "enforcement_id": "12",
         "sample_phase": "post_enforcement_live", "live_target_link_util": "0.0"},
    ]

    paired, _ = build_paired_runs([run], samples)

    assert paired["target_link_util"][0]["baseline_live"] == pytest.approx(0.8)
    assert paired["target_link_util"][0]["measured_delta"] == pytest.approx(-0.1)


def test_live_measured_improvement_uses_registered_weighted_kpis():
    samples = [
        {"sample_phase": "baseline_live", "live_target_link_util": "0.8",
         "live_max_link_util": "0.9", "live_avg_latency_ms": "30", "live_loss_pct": "10"},
        {"sample_phase": "post_enforcement_live", "live_target_link_util": "0.4",
         "live_max_link_util": "0.45", "live_avg_latency_ms": "15", "live_loss_pct": "5"},
    ]

    improvement = live_measured_improvement(samples, {
        "target-link-util": 0.35, "max-link-util": 0.25, "latency": 0.25, "loss": 0.15,
    })

    assert improvement == pytest.approx(0.5)


def test_unrun_grid_summary_is_explicit_and_incomplete(tmp_path):
    config = load_grid_config()
    config["experiment_id"] = "rq2-grid-test"

    summary_csv, summary_json, ranking_csv, complete = grid_summary_outputs(
        config, [], [], tmp_path / "raw", "test", summary_root=tmp_path / "summary")

    assert not complete
    data = __import__("json").loads(summary_json.read_text(encoding="utf-8"))
    assert data["status"] == "partial"
    assert all(row["status"] == "not run" and row["n"] == 0 for row in data["grid_summary"])
    assert data["ranking_summary"]["status"] == "not run"
    assert summary_csv.exists() and ranking_csv.exists()


def test_grid_attempts_are_seeded_and_cover_each_cell_once_per_round():
    grid = {
        "protocols": ["UDP", "TCP"],
        "actions": ["REROUTE", "RATE_LIMIT"],
        "demand_levels_mbps": [10, 20, 25],
    }

    first = grid_condition_order(grid, max_attempts=3, seed=19)
    repeat = grid_condition_order(grid, max_attempts=3, seed=19)

    assert first == repeat
    assert len(first) == 36
    for attempt in range(1, 4):
        round_conditions = [row for row in first if row["repetition"] == attempt]
        assert len(round_conditions) == 12
        assert len({(row["protocol"], row["action_type"], row["demand_mbps"])
                    for row in round_conditions}) == 12
