from experiments.rq2_twin_fidelity import build_paired_runs, summarize_pairs, validate_ml_predictor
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
