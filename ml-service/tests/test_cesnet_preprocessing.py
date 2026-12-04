import numpy as np
import pandas as pd
import pytest
import torch

from cesnet_preprocessing import contiguous_windows, normalize_frame, split_series
from cesnet_train import DeltaLSTM, _seed


def ramp(n=30):
    times = pd.date_range("2025-01-01", periods=n, freq="10min", tz="UTC")
    return pd.DataFrame({"ts_id": "series-a", "id_time": times,
                         "n_bytes": np.arange(n, dtype=float),
                         "n_packets": np.arange(n, dtype=float) * 2,
                         "n_flows": np.arange(n, dtype=float) * 3})


def test_horizon_alignment_uses_exact_future_timestamp():
    rows = contiguous_windows(ramp(), ["n_bytes", "n_packets", "n_flows"], "n_bytes", 6, 3)
    first = rows[0]
    assert first[3].shape == (6, 3)
    assert first[1] == pd.Timestamp("2025-01-01 00:50", tz="UTC")
    assert first[2] == pd.Timestamp("2025-01-01 01:20", tz="UTC")
    assert first[4] == 8


def test_gap_drops_any_window_crossing_it():
    frame = ramp()
    frame.loc[12:, "id_time"] = frame.loc[12:, "id_time"] + pd.Timedelta(10, unit="min")
    rows = contiguous_windows(frame, ["n_bytes", "n_packets", "n_flows"], "n_bytes", 6, 1)
    assert all(not (r[1] < pd.Timestamp("2025-01-01 02:00", tz="UTC") < r[2]) for r in rows)
    assert len(rows) < 20


def test_chronological_splits_are_disjoint_and_ordered():
    parts = split_series(ramp(), .7, .15)
    train_end, val_start = parts["train"].id_time.max(), parts["validation"].id_time.min()
    val_end, test_start = parts["validation"].id_time.max(), parts["test"].id_time.min()
    assert train_end < val_start and val_end < test_start


def test_purge_gap_is_applied_to_each_boundary():
    parts = split_series(ramp(200), .7, .15, purge_steps=12)
    assert len(parts["train"]) == 128
    assert len(parts["validation"]) == 6
    assert len(parts["test"]) == 18


def test_fixed_seed_reproduces_initial_model_weights():
    _seed(81); first=DeltaLSTM(3, hidden=8)
    _seed(81); second=DeltaLSTM(3, hidden=8)
    assert all(torch.equal(first.state_dict()[k],second.state_dict()[k]) for k in first.state_dict())


def test_zeroed_delta_head_is_persistence_exactly():
    torch.manual_seed(123)
    model = DeltaLSTM(3, hidden=8, target_mean=2.4, target_std=.7)
    for parameter in model.parameters(): parameter.data.zero_()
    x = torch.randn(5, 6, 3)
    x[:, -1, 0] = torch.tensor([-.3, 0., .5, 1., 1.5])
    expected = x[:, -1, 0] * .7 + 2.4
    assert torch.equal(model(x), expected)


def test_reject_duplicate_keys_and_bad_time():
    frame = ramp()
    with pytest.raises(ValueError, match="Duplicate"):
        normalize_frame(pd.concat([frame, frame.iloc[[0]]], ignore_index=True))
    frame["id_time"] = frame.id_time.astype("object")
    frame.loc[0, "id_time"] = "not-a-time"
    with pytest.raises(ValueError, match="cannot be parsed"):
        normalize_frame(frame)
