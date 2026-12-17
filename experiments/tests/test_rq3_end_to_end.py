from experiments.rq3_end_to_end import episode_metrics


def test_episode_metrics_aggregate_links_by_second_and_count_actions():
    rows = [
        {"sampled_at": "2025-01-01T00:00:00Z", "link_id": "a", "utilization": "0.9",
         "loss_pct": "2", "latency_p95_ms": "20", "throughput_mbps": "10", "event_marker": ""},
        {"sampled_at": "2025-01-01T00:00:00Z", "link_id": "b", "utilization": "0.4",
         "loss_pct": "2", "latency_p95_ms": "20", "throughput_mbps": "10", "event_marker": ""},
        {"sampled_at": "2025-01-01T00:00:01Z", "link_id": "a", "utilization": "0.5",
         "loss_pct": "0", "latency_p95_ms": "10", "throughput_mbps": "12", "event_marker": ""},
        {"sampled_at": "2025-01-01T00:00:00Z", "link_id": "", "event_marker": "mitigation_applied"},
    ]

    metrics = episode_metrics(rows, 0.8)

    assert metrics["congestion_minutes"] == 1 / 60
    assert metrics["mean_loss_pct"] == 1
    assert metrics["p95_latency_ms"] == 15
    assert metrics["throughput_mbps"] == 11
    assert metrics["action_count"] == 1
    assert metrics["time_to_mitigate_seconds"] == 0
    assert metrics["recovery_seconds"] == 1
    assert not metrics["recovery_censored"]


def test_episode_metrics_marks_unmitigated_congestion_as_censored():
    rows = [
        {"sampled_at": "2025-01-01T00:00:00Z", "link_id": "a", "utilization": "0.9"},
        {"sampled_at": "2025-01-01T00:00:10Z", "link_id": "a", "utilization": "0.9"},
        {"sampled_at": "2025-01-01T00:00:00Z", "link_id": "", "event_marker": "congestion_start"},
    ]

    metrics = episode_metrics(rows, 0.8)

    assert metrics["time_to_mitigate_seconds"] == 10
    assert metrics["mitigation_censored"]
    assert metrics["recovery_seconds"] == 10
    assert metrics["recovery_censored"]
