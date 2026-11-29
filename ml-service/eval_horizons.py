
import json
import numpy as np
import torch

from app.data_gen import load_csv
from app.features import EventFilter, HORIZONS
from app.net import Net
from app.train import WindowDataset, predict

# Reproduce the original training configuration
SEED = 7
THRESHOLD = 0.80
TZ_OFFSET = 330

torch.manual_seed(SEED)
rng = np.random.default_rng(SEED)

# Load the same CSV inputs
series, events = load_csv(
    "data/util.csv",
    "data/events.csv",
    TZ_OFFSET
)

# Load the existing trained checkpoint
checkpoint = torch.load(
    "models/lstm.pt",
    map_location="cpu",
    weights_only=False
)

print("Checkpoint version:", checkpoint.get("version"))

# Restore the model's saved event filter and architecture
flt = EventFilter(**checkpoint["filter"])
model = Net(checkpoint["cfg"]["hidden"])
model.load_state_dict(checkpoint["state"])
model.eval()

# Reproduce the original unseen-link selection
perm = rng.permutation(len(series))
n_test = max(1, int(0.2 * len(series)))

unseen_ids = {
    series[i].link_id for i in perm[:n_test]
}

# Recreate the original chronological test dataset
ds_te = WindowDataset(
    series,
    events,
    flt,
    0.85,
    1.00,
    5,
    THRESHOLD
)

print("Test observations:", len(ds_te))
print("Unseen links:", sorted(unseen_ids))

# Run evaluation
P, Y, L = predict(model, ds_te)

results = {}

print("\nHORIZON-WISE FORECAST RESULTS")
print("-" * 72)
print(f"{'Horizon':<15}{'LSTM MAE':<15}{'Persistence MAE':<20}{'Improvement':<15}")

for k, horizon in enumerate(HORIZONS):

    lstm_mae = float(
        np.abs(P[:, k, 1] - Y[:, k]).mean()
    )

    persistence_mae = float(
        np.abs(L - Y[:, k]).mean()
    )

    improvement = (
        (persistence_mae - lstm_mae)
        / persistence_mae
    ) * 100

    results[f"{horizon}_minutes"] = {
        "n": len(Y),
        "lstm_mae": lstm_mae,
        "persistence_mae": persistence_mae,
        "error_reduction_percent": float(improvement)
    }

    print(
        f"{horizon} min"
        f"{lstm_mae:<15.5f}"
        f"{persistence_mae:<20.5f}"
        f"{improvement:.2f}%"
    )

# Verify that the horizon-wise results agree with
# the existing aggregate evaluation report.
overall_lstm = float(np.abs(P[:, :, 1] - Y).mean())
overall_persistence = float(np.abs(L[:, None] - Y).mean())

print("\nREPRODUCTION CHECK")
print("Recomputed overall LSTM MAE:", overall_lstm)
print("Recomputed overall persistence MAE:", overall_persistence)

with open("models/report.json") as f:
    old_report = json.load(f)

expected_lstm = old_report["slices"]["overall"]["mae"]
expected_persistence = old_report["slices"]["overall"]["persistence_mae"]

print("Saved overall LSTM MAE:", expected_lstm)
print("Saved persistence MAE:", expected_persistence)

results["reproduction_check"] = {
    "recomputed_lstm_mae": overall_lstm,
    "saved_lstm_mae": expected_lstm,
    "recomputed_persistence_mae": overall_persistence,
    "saved_persistence_mae": expected_persistence
}

with open("models/horizon_metrics.json", "w") as f:
    json.dump(results, f, indent=2)

print("\nResults saved to models/horizon_metrics.json")
