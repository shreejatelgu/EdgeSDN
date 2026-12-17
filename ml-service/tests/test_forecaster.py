import numpy as np
import torch

from app.data_gen import LinkSeries, simulate
from app.features import Event, EventFilter, HORIZONS, MAX_H, WINDOW
from app.model import _events
from app.net import Net
from app.schemas import EventInfo, PredictionInput
from app.train import (PURGE_MINUTES, WindowDataset, chronological_endpoint_ranges,
                      early_warning_stats, set_seed)


def ramp_series(n=1200):
    util = np.arange(n, dtype=np.float32) / n
    return [LinkSeries("ramp", 0, util, frozenset())]


def test_window_targets_align_to_endpoint_plus_horizon():
    ds = WindowDataset(ramp_series(), [], EventFilter(), 0, 1, 1, 0.8,
                       endpoint_range=(WINDOW - 1, 500))
    seq, _, target = ds[10]
    endpoint = ds.idx[10][1]
    assert seq.shape[0] == WINDOW
    assert seq[-1, 0].item() == np.float32(endpoint / 1200)
    np.testing.assert_allclose(target.numpy(), [(endpoint + h) / 1200 for h in HORIZONS])


def test_scheduled_event_ablation_masks_future_but_preserves_history():
    series = [LinkSeries("event-link", 0, np.full(1200, 0.4, np.float32), frozenset())]
    event = Event("EXAM", 100, 180, 0.8)
    full = WindowDataset(series, [event], EventFilter(), 0, 1, 1, 0.8,
                         endpoint_range=(WINDOW - 1, 300))
    hidden = WindowDataset(series, [event], EventFilter(scheduled_types=[]), 0, 1, 1, 0.8,
                           endpoint_range=(WINDOW - 1, 300))
    endpoint = 120
    row = full.idx.index((0, endpoint))
    seq_full, stat_full, _ = full[row]
    seq_hidden, stat_hidden, _ = hidden[row]
    assert seq_full.shape == seq_hidden.shape
    torch.testing.assert_close(seq_full, seq_hidden)
    assert torch.any(seq_full[:, -4:] > 0)
    assert torch.any(stat_full > 0)
    assert torch.count_nonzero(stat_hidden) == 0


def test_chronological_partitions_have_purged_history_and_targets():
    n = 20_000
    ranges = chronological_endpoint_ranges(n)
    tr_last_target = ranges["train"][1] - 1 + MAX_H
    va_first_history = ranges["validation"][0] - WINDOW + 1
    va_last_target = ranges["validation"][1] - 1 + MAX_H
    te_first_history = ranges["test"][0] - WINDOW + 1
    assert va_first_history - tr_last_target > PURGE_MINUTES
    assert te_first_history - va_last_target > PURGE_MINUTES
    assert ranges["train"][1] <= int(n * 0.70)
    assert va_last_target < int(n * 0.85)


def test_split_rejects_short_series():
    try:
        chronological_endpoint_ranges(300)
    except ValueError as exc:
        assert "too short" in str(exc)
    else:
        raise AssertionError("short series must not silently produce empty splits")


def test_fixed_seed_simulation_is_deterministic():
    a, events_a = simulate(n_links=5, days=2, seed=41)
    b, events_b = simulate(n_links=5, days=2, seed=41)
    assert [(e.type, e.start_min, e.end_min, e.intensity) for e in events_a] == [
        (e.type, e.start_min, e.end_min, e.intensity) for e in events_b
    ]
    for left, right in zip(a, b):
        np.testing.assert_array_equal(left.util, right.util)


def test_fixed_seed_model_initialization_is_deterministic():
    set_seed(29)
    first = Net(hidden=8).state_dict()
    set_seed(29)
    second = Net(hidden=8).state_dict()
    assert first.keys() == second.keys()
    for key in first:
        torch.testing.assert_close(first[key], second[key], rtol=0, atol=0)


def test_zeroed_network_head_reproduces_persistence_and_quantiles_do_not_cross():
    torch.manual_seed(4)
    model = Net(hidden=8).eval()
    seq = torch.zeros(2, WINDOW, 5 + 4)
    seq[:, -1, 0] = torch.tensor([0.23, 0.71])
    stat = torch.zeros(2, 4 + len(HORIZONS))
    with torch.no_grad():
        for parameter in model.parameters():
            parameter.zero_()
        pred = model(seq, stat)
    expected = seq[:, -1, 0].view(-1, 1, 1).expand(-1, len(HORIZONS), 3)
    torch.testing.assert_close(pred, expected, rtol=0, atol=0)
    with torch.no_grad():
        for parameter in model.parameters():
            parameter.normal_()
        pred = model(seq, stat)
    assert torch.all(pred[..., 0] <= pred[..., 1])
    assert torch.all(pred[..., 1] <= pred[..., 2])


def test_persistence_mae_matches_hand_computed_example():
    last = np.array([0.2, 0.8], dtype=np.float32)
    y = np.array([[0.3, 0.4, 0.5], [0.7, 0.6, 0.5]], dtype=np.float32)
    expected = (0.1 + 0.2 + 0.3 + 0.1 + 0.2 + 0.3) / 6
    assert np.abs(last[:, None] - y).mean() == np.float32(expected)


def test_episode_early_warning_and_lead_time_match_hand_computed_example():
    util = np.full(400, 0.4, np.float32)
    util[200:210] = 0.9
    series = [LinkSeries("episode", 0, util, frozenset())]
    ds = WindowDataset(series, [], EventFilter(), 0, 1, 1, 0.8,
                       endpoint_range=(100, 250))
    pred = np.full((len(ds), len(HORIZONS), 3), 0.4, np.float32)
    row = ds.idx.index((0, 140))
    pred[row, 2, :] = 0.9
    result = early_warning_stats(series, ds, pred, 0.8)
    assert result["episodes"] == 1
    assert result["warned_episodes"] == 1
    assert result["warning_recall"] == 1.0
    assert result["mean_lead_minutes"] == 60
    assert result["false_alarms_per_link_day"] == 0.0


def test_event_unaware_request_suppresses_event_inputs_only():
    event = EventInfo(name="Exam", type="EXAM", startTime="2025-01-01T10:00:00Z",
                      durationMinutes=60, expectedIntensity=0.8)
    enabled = PredictionInput(generatedAt="2025-01-01T09:00:00Z", horizonsMinutes=[15],
                              congestionThreshold=0.8, links=[], events=[event])
    disabled = enabled.model_copy(update={"includeEventInputs": False})

    assert len(_events(enabled)) == 1
    assert _events(disabled) == []
