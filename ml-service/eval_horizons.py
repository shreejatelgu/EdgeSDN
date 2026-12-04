"""Compatibility entry point for the auditable, multi-seed Phase 0 evaluation.

The previous version overwrote models/horizon_metrics.json and mixed a legacy
checkpoint with inconsistent sample sets. New evaluations use immutable raw
directories and metadata under results/.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from experiments.run_forecaster import main


if __name__ == "__main__":
    raise SystemExit(main())
