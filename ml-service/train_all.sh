#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"
PYTHON="${EDGE_ML_PYTHON:-python3}"
if [[ -z "${EDGE_ML_PYTHON:-}" && -x "$SCRIPT_DIR/.venv/bin/python" ]]; then
  PYTHON="$SCRIPT_DIR/.venv/bin/python"
fi
exec "$PYTHON" -m experiments.run_forecaster --config experiments/config/rq1_forecast.yaml
