# EDGE-SDN Research Experiment Plan

This plan is written before launching new research experiments. No result in this plan is a measured finding. Existing files under `results/` are legacy artifacts and must be checked for provenance before use.

## Research questions and hypotheses

| Question | Hypothesis to evaluate | Primary comparison |
|---|---|---|
| RQ1: scheduled events | Scheduled-event features may improve forecasts and early warnings on event-affected links. | Identical model, seeds, data and temporal splits with scheduled inputs enabled vs masked; compare with persistence. |
| RQ2: twin fidelity | Twin KPI predictions may differ from live post-enforcement outcomes, with error depending on action, load and topology. | Paired twin/live utilization, latency and loss at prespecified post-action windows. |
| RQ3: closed-loop impact | Automated closed-loop control may reduce congestion duration, loss and latency compared with no-action and fixed-policy baselines. | Randomized/counterbalanced repeated episodes, with identical offered-load traces and washout/reset. |
| RQ4: safeguards | Twin gating and automatic rollback may prevent harmful actions, with measurable false blocks and detection delay. | Fault-free and controlled fault episodes, comparing gate/rollback enabled vs disabled in isolated experiment mode. |
| RQ5: explanations | Single and dual explanations may improve operator decision accuracy and time. | Counterbalanced human study: no explanation, prediction explanation, prediction plus decision explanation. |

These are hypotheses, not expected outcomes. Null, negative and failed results will be retained.

## Data and split policy

- Use real telemetry and event records when available. Synthetic or Mininet-derived data must be labeled `simulation`; feature ablations are `ablation`; directly observed real-world measurements are `measured`.
- For RQ1, split chronologically within each link. Keep train, validation and test contiguous and disjoint. Purge at least `WINDOW + MAX_H` minutes between partitions (60-minute history plus 60-minute maximum target horizon); verify target timestamps and history intervals do not cross partition boundaries. Fit any learned preprocessing using train only.
- Hyperparameters, early stopping and checkpoint selection use validation only. Test is evaluated once per registered configuration. Keep link-held-out generalization as a separately labeled secondary analysis.
- Use configured fixed seeds and five independent training seeds for the Phase 0 forecaster comparison. Preserve each seed's raw outputs, including failure/abort records.
- For network studies, use paired offered-load traces and randomized/counterbalanced condition order. Record topology, traffic generator, capacities, controller state, clock synchronization and reset/washout protocol.
- For the operator study, preregister scenarios and scoring rubric, counterbalance conditions, recruit/sample-size justification, and record consent and anonymized response/time data. Do not infer an operator benefit from system-only benchmarks.

## Metrics

- RQ1: per-horizon MAE and pinball loss; paired difference against persistence; quantile interval coverage and width; event-window early-warning recall, precision, lead time and false alarms per day.
- RQ2: paired absolute error and signed bias for utilization, latency and loss at fixed post-action windows; calibration and error by action and load stratum.
- RQ3: congestion minutes per episode, packet loss, median and tail latency, throughput, action count and recovery time.
- RQ4: harmful-change prevention rate, false block rate, rollback sensitivity/specificity, detection and rollback delay, residual harm before rollback.
- RQ5: decision correctness against prespecified ground truth, decision time, confidence and workload rating.
- Sensitivity: vary one registered factor at a time (forecast horizon, offered load, topology, event intensity, thresholds, monitoring interval, rollback limits); preserve all configurations.
- Overhead: CPU, memory, network bytes, inference/twin wall time and control-plane latency, with hardware/software metadata and baseline measurements.

## Sample sizes and analysis

- Forecaster: five fixed seeds; report each run and mean, standard deviation, and 95% t interval over seeds. Observations within one time series are dependent, so paired inference must use episode/link blocks rather than treating minute rows as independent.
- RQ2/RQ3/RQ4: determine episode count from pilot variance and a prespecified minimum practically relevant paired effect, with power target 0.80 and two-sided familywise alpha 0.05. Pilot observations are not confirmatory; document the calculation in each config before confirmatory runs.
- RQ5: determine participant count with a repeated-measures power analysis based on pilot variance, target power 0.80 and alpha 0.05; include scenario and participant effects in the analysis.
- Report mean, standard deviation and 95% t confidence interval; paired Wilcoxon signed-rank tests with Holm correction for planned pairwise comparisons; Spearman correlation where association is a question; Friedman test for three related conditions; and paired effect sizes with definitions. Report sample counts and missingness.
- A study without an available dataset, approved config, required infrastructure or valid run must produce `not run` and a non-zero status in any table generator. Never substitute seeded simulation for measured results without explicit labeling.

## Reproducibility and safety

- Each experiment has a YAML config in `experiments/config/` containing parameters, seed(s), split, sample-size target, and analysis plan.
- Raw, append-only outputs go under `results/raw/<experiment>/<UTC-timestamp>/`; summaries go under `results/summary/`. Every run records `metadata.json` with git commit, dependency/tool versions, host CPU/RAM and all parameters. Failed and aborted attempts are recorded too.
- Each result row includes `source` (`measured`, `ablation`, or `simulation`) and `n`.
- New control modes, faults and force-apply behavior remain off by default; require `EXPERIMENT_MODE=true`, ADMIN authorization and an audit event naming the mode. Production defaults must not change.
- Do not run live-network interventions or operator studies until their infrastructure/protocol/configuration and required authorization are in place. No fabricated or hand-filled result rows.

## Phase 0 forecaster audit protocol

- First establish data/checkpoint provenance and reproduce the reported 53,097-row evaluation if its original input files are present. Do not treat the existing `results/` JSON/CSV files as a verified experiment without metadata.
- Audit timestamp conversion, event visibility, window endpoint semantics, targets at +15/+30/+60, and output bounds against synthetic hand-computed examples.
- Compare the configured quantile pinball objective and a persistence-centered delta head; verify all-zero model outputs equal persistence exactly. Check event-stratum sampler weights and ensure only train labels influence sampling.
- Use chronological train/validation/test splits with explicit 120-minute minimum purge between target and following history, in addition to any link-held-out analysis. Use validation-only early stopping and report training curves.
- Run five preregistered seeds only after the audit/tests and config exist; aggregate seed-level metrics with mean ± standard deviation and t intervals. If source data/dependencies are unavailable, record the run as not run, with the reason, instead of generating substitute results.

## CESNET-TimeSeries24 forecast integration

The first external-data run uses the released TS-Zoo 2.2.0 loader and its
CESNET-TimeSeries24 institution source at the native 10-minute cadence. This
released loader does not expose TimeSeries26; TimeSeries24 and TimeSeries26
results must never be conflated. The target is bytes per interval (`n_bytes`),
not link utilization. Forecast only 10/30/60 minute horizons; 15 minutes is not
representable on this grid.

Use 32 institution series selected by seed 20261204, a per-series chronological
70/15/15 split, and a 12-observation purge on each split edge (six history plus
six maximum horizon steps). Keep missing counters and non-10-minute timestamp
gaps; omit any window that touches them. Fit log1p feature scaling on training
windows only. Compare persistence with a delta LSTM using the same windows,
five registered seeds, and validation-only early stopping. Primary metrics are
MAE, RMSE, and sMAPE in bytes. Report per-seed mean, standard deviation, and
95% t interval; paired Wilcoxon by institution ID with Holm correction across
horizons. The per-institution unit avoids treating adjacent time windows as
independent replicates. This is a forecast benchmark and does not answer SDN
control outcomes (RQ2–RQ5).

The source and export are checksum-recorded under the unique timestamped raw
folder. Failed and aborted training attempts stay in place and are excluded
from summaries. Run configuration: `experiments/config/cesnet_timeseries24.yaml`.

## RQ1 Phase 1 forecast comparison

Before running this comparison, register `experiments/config/rq1_forecast.yaml`.
The available `ml-service/data/util.csv` and `events.csv` are generated campus
simulation inputs; all event-on rows are labeled `simulation` and inference or
training ablations are labeled `ablation`. This does not constitute measured
network evidence. Use five seeds `[7,17,27,37,47]`, the exact
`chronological_endpoint_ranges` split shared with `eval_horizons.py`, its 60
minute history, 120 minute purge, fixed test endpoints and 5-minute test stride.
Train the events-on and all-event-types-excluded models under identical
parameters/seeds; validation alone selects checkpoints. Test windows are used
only for final evaluation.

Evaluate persistence, configurable EWMA, previous-day seasonal naive, events-on
LSTM, all-scheduled-events suppressed at inference, a separately trained
no-events LSTM, and four one-type-at-a-time inference suppressions. Apply the
same test endpoint/target pairs to each model. Report MAE/RMSE and 95% t
intervals over the five seed-level metrics. For paired Wilcoxon, average each
model's absolute error across seeds for each unique test window first, then
compare those window-level errors with persistence; report window count and
note temporal dependence. Add threshold-0.80 precision/recall/F1, false alert
windows per link-day, and lead time from the first eligible forecast alarm to
each observed upward threshold crossing. Quantile interval coverage/width are
not applicable to point-only baselines. Save event-window, time-of-day and
link-level MAE diagnostics plus prediction-vs-target plots. If any condition
or seed is missing, the summary generator must say `not run`, exit nonzero, and
leave `results/summary/rq1_forecast.csv` absent.

## RQ2 Phase 2A: UDP reroute pilot

This phase measures the existing UDP/REROUTE path only. TCP and RATE_LIMIT are
out of scope until this pilot is implemented and validated. First run five
pilot attempts in the isolated Mininet/Open vSwitch testbed, with fixed seed
`20261204`, a randomized order of repetitions, and the registered workload in
`experiments/config/rq2_twin_fidelity.yaml`. Use the ordinary ADMIN approval
endpoint for the twin-selectable REROUTE candidate. The server must have
`EDGE_EXPERIMENT_MODE=true`, MANUAL approval mode, and a matching 180-second
monitor window. Check there is no active enforcement before each attempt.

For every attempt, preserve the recommendation's twin baseline and candidate
KPI snapshots, the pre-action live sample, 15-second post-action samples, the
enforcement and experiment IDs, workload and traffic class, timestamps, revert
status, health checks, and any failure reason. Always stop traffic and attempt
revert in cleanup paths. A failed attempt remains in raw data; it is not
silently replaced. Keep one statistical observation per repetition: average
post-window live values within a run, subtract that run's baseline, and compare
with the twin-predicted change. Report utilization MAE/RMSE/bias in utilization
fraction, latency errors in end-to-end ping RTT milliseconds, and loss errors
in percentage points. Use repetition-level 95% t intervals; do not count the
15-second samples as independent repetitions. MAPE is omitted when the actual
change is close to zero and never used for packet loss; record the omitted
denominator count.

Only after the five-run workflow and data validation succeed may the same runner
be configured for 10–15 valid UDP/REROUTE repetitions. The runner does not alter
approval policy, bypass the twin gate, or start an unregistered grid. Results
are labeled `simulation`, because Mininet is an emulated network. This phase is
`not run` until the ADMIN experiment-mode preflight succeeds.

## RQ2 Phase 2B: protocol/action/load grid

Phase 2B extends Phase 2A without changing or replacing its preregistered UDP
reroute pilot. It is not run by this implementation task. The grid has 12 cells:
UDP/TCP × REROUTE/RATE_LIMIT × 10/20/25 Mbps, with 30 valid repetitions per
cell (360 valid repetitions total), allowing up to 60 attempts per cell; failed
attempts are logged and do not count toward the valid-repetition target. Use
the same `LAB` workload class for both
actions because it is non-HIGH priority (and therefore RATE_LIMIT-eligible)
while still having the topology-reviewed alternate route required for
REROUTE. Each repetition runs the naturally generated recommendation; do not
force a forecast or relax the twin gate. A cell attempt without a fresh eligible
candidate is logged as failed/skipped and does not count toward its target.

Randomize all condition/repetition order with the registered seed. Use four
iperf2 TCP streams per flow and a 256K TCP window; keep UDP as the existing
iperf2 datagram workload. Configure each offered-demand level in the traffic
profile and record the actual offered/delivered goodput. The configured
workload duration is 900 seconds to support consecutive candidate-ranking
replays, with a 180-second monitoring window and 30-second cooldown. For every
valid run, approve through the ordinary ADMIN approval endpoint, monitor for
the registered window, capture the complete 15-second live KPI series, revert,
stop traffic, cool down, and verify healthy baseline routing. Any failed
approval, rollback, cleanup, health check, or missing baseline/post sample is
preserved in raw output and excluded from valid-repetition counts.
Failed-attempt cleanup also applies the registered cooldown before the final
health/baseline check, so a failed run cannot immediately contaminate the next
attempt.
Read-only preflight verifies a fresh ML forecast covers the target link but
does not require pre-load congestion. Recommendations are generated only after
the registered workload starts and must pass the unchanged natural forecast
and twin gates; no forecast is overridden or forced.

For each protocol/action/load cell, calculate repetition-level utilization,
latency and loss MAE, RMSE, signed bias, and 95% t intervals; calculate MAPE
only where the measured change exceeds its registered KPI-specific minimum
(never for packet loss). Report `source: simulation` and the number of valid
repetitions `n` for every result row. Do not treat 15-second samples as
independent repetitions. Emit `not run` and a non-zero status when a requested
condition has no valid data; do not create a success-shaped empty summary.

As a separate, nested ranking analysis, retain recommendations with at least
two twin-selectable candidates. Under the same workload, apply each candidate
in turn through ordinary approval, revert between candidates, and restore the
same clean baseline. Compare each candidate's twin raw improvement with its
live measured improvement using the registered KPI weights; report Spearman
rho, p-value and candidate-trial `n`. A candidate replay is an explicit
experiment-only ADMIN operation, separately audited and unavailable when
`EDGE_EXPERIMENT_MODE` is off. Ranking observations are not independent grid
repetitions and must not inflate per-cell `n`.

The grid has no results until run in an authorized isolated Mininet/OVS
environment. Never generate estimates or simulated substitutes for missing
cells. Record failed/aborted attempts and system metadata in each unique
timestamped raw directory; write summaries only from collected observations.
