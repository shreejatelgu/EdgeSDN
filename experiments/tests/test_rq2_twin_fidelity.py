import datetime as dt

from experiments.rq2_twin_fidelity import (
    build_paired_runs,
    build_twin_preflight,
    fresh_recommendation,
    shortest_path,
    summarize_pairs,
    validate_ml_forecast,
    validate_ml_predictor,
)
import pytest


def test_pairing_aggregates_samples_within_repetition():
    run = {"status": "complete", "run_index": 1, "experiment_id": "exp-1", "enforcement_id": 9}
    samples = [
        {"experiment_id": "exp-1", "sample_phase": "baseline_live", "live_target_link_util": "0.50",
         "live_avg_latency_ms": "20", "live_loss_pct": "1",
         "baseline_twin_target_link_util": "0.40", "baseline_twin_latency_ms": "10",
         "baseline_twin_loss_pct": "0", "twin_target_link_util": "0.30",
         "twin_latency_ms": "8", "twin_loss_pct": "0"},
        {"experiment_id": "exp-1", "sample_phase": "post_enforcement_live", "t_offset_sec": "15",
         "live_target_link_util": "0.40", "live_avg_latency_ms": "18", "live_loss_pct": "0.5",
         "twin_target_link_util": "0.30", "twin_latency_ms": "8", "twin_loss_pct": "0"},
        {"experiment_id": "exp-1", "sample_phase": "post_enforcement_live", "t_offset_sec": "30",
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
        {"experiment_id": "exp-2", "sample_phase": "post_enforcement_live", "t_offset_sec": "15"}
    ])

    assert all(not rows for rows in paired.values())
    assert run["sample_validity"].startswith("invalid:")
    assert details == []


def test_packet_loss_uses_percentage_points_and_omits_mape():
    result = summarize_pairs([{"predicted_delta": -1.0, "measured_delta": -0.5}], "loss_pct")

    assert result["mae"] == 0.5
    assert result["mape_percent"] is None
    assert result["mape_not_applicable_n"] == 1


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
