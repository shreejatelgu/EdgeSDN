# Forecaster audit

## Scope and status

This audit covers the checked-in EDGE-SDN data loader, window builder, model head, trainer, and existing ML result files. It does not treat the legacy result files as a new experiment: they have no run metadata tying their data, checkpoint and code revision together. The new experiment plan is in [`experiments/PLAN.md`](../experiments/PLAN.md), and the preregistered Phase 0 configuration is [`experiments/config/rq1_forecaster.yaml`](../experiments/config/rq1_forecaster.yaml).

No claim of general improvement is made here. The configured five-seed Phase 0 run has completed on the existing **simulated** CSV inputs using the new split and output layout. It is a limited-budget baseline audit, not the scheduled-event ablation or a measured campus result.

## Findings

| Audit area | Finding |
|---|---|
| Target alignment | `WindowDataset` treats `i` as the final observed minute. Its 60-row input ends at `i`; labels are `u[i+15]`, `u[i+30]`, and `u[i+60]`. This convention is now covered by a synthetic ramp test. |
| Scaling / denormalisation | Utilization is consumed as a fraction by `load_csv` and the simulator; there is no fitted scaler or inverse transform. The LSTM predicts a delta added to the last fraction. The model head previously had no `[0,1]` bound although utilization labels do; the head now bounds all three quantiles while preserving their order. |
| Leakage | The former fractional boundaries left a purge of about `0.02*n - 119` minutes between training targets and validation histories, which can be negative on short series and was not checked. A shared explicit endpoint splitter now purges the full history plus maximum horizon (120 minutes) and fails on series too short to form all partitions. Test remains the latest interval; model selection and early stopping remain validation-only. |
| Link split | Training and validation use the training-link subset; test includes both held-out links and the latest interval of training links. These should be reported separately (seen-link temporal generalization and unseen-link generalization), as the trainer currently does. |
| Window stride | The trainer uses stride 2 for training and 5 for validation/test. Overlapping training windows are expected, but rows are not independent experimental units. Seed-level or episode/link-blocked inference is required. |
| Horizon indexing | Future-event inputs are assembled from the next 60 minutes, with per-horizon maxima over the first 15/30/60 minutes. The supervised targets use the same +15/+30/+60 minute offsets. |
| Loss and sampler | Training uses equal-weight pinball loss over three quantiles and three horizons. A replacement sampler weights event/time/congestion strata by count to the configured `balance` power (default 0.5), capped at 20× the median weight. The congestion stratum uses the +60-minute training label; it is built only from the training dataset and is not available to validation/test sampling. These choices need a registered sensitivity sweep, not test-set tuning. |
| Early stopping / seeds | Early stopping monitors validation pinball loss with patience 5; the CLI seed controls NumPy and PyTorch, but no five-seed summary harness has been executed. |
| Persistence sanity | The output head is delta-centered on the final observed value. With all network parameters zeroed, it returns persistence exactly; this property is now covered by a unit test. |
| Quantile order / range | Nonnegative ReLU spreads prevent crossing; the final layer initializes spread biases positive so training starts with gradient through the spreads. The output is bounded to `[0,1]`; zeroing the parameters collapses all quantiles exactly to persistence. Tests cover these invariants. |

## Phase 0 run (simulation)

Run: `20261204T055326Z`, five seeds `[7, 17, 27, 37, 47]`; 52,701 test windows per seed, chronological per-link split with the 120-minute purge; maximum 10 epochs and 5,000 sampled train windows per epoch, validation patience 3. These are simulated telemetry rows, so the source label is `simulation`. The interval below describes variation across five training seeds, not independent campuses or independent minute observations.

| Source | n (seeds; test observations per seed) | Horizon | LSTM MAE (mean ± SD) | Persistence MAE (mean ± SD) | Paired Wilcoxon p (Holm) |
|---|---:|---:|---:|---:|---:|
| simulation | 5; 52,701 | 15 min | 0.017512 ± 0.000273 | 0.017129 ± 0.000000 | 0.0625 (0.1875) |
| simulation | 5; 52,701 | 30 min | 0.026481 ± 0.000197 | 0.026512 ± 0.000000 | 0.6250 (0.6250) |
| simulation | 5; 52,701 | 60 min | 0.042411 ± 0.000749 | 0.043892 ± 0.000000 | 0.0625 (0.1875) |

The LSTM was slightly worse at 15 minutes and slightly lower in MAE at 30 and 60 minutes on this run. None of the paired comparisons is significant after Holm correction. This does not establish an event-feature benefit: the scheduled-event ablation and early-warning analysis remain unrun. Full seed-level outputs and metadata are in [`results/raw/rq1_forecaster_phase0/20261204T055326Z/`](../results/raw/rq1_forecaster_phase0/20261204T055326Z/); the aggregate is in [`results/summary/rq1_forecaster_phase0_20261204T061039Z.json`](../results/summary/rq1_forecaster_phase0_20261204T061039Z.json), with analysis metadata alongside it. The earlier interrupted attempt is recorded as aborted in [`results/raw/rq1_forecaster_phase0/20261204T054657Z/run.json`](../results/raw/rq1_forecaster_phase0/20261204T054657Z/run.json).

## Existing result provenance issue

The existing `ml-service/models/horizon_metrics.json` contains two incompatible evaluations. Its horizon rows report `n=53097` and the previously cited MAEs (0.022440/0.036573/0.061463 versus persistence 0.017078/0.026465/0.043892). Its own `reproduction_check` reports overall LSTM MAE 0.040159 and persistence MAE 0.029145, while `ml-service/models/report.json` reports `n=6523`, LSTM MAE 0.032977 and persistence MAE 0.042443. Those values cannot all describe the same predictions and sample set. The legacy evaluator also overwrote a shared `models/horizon_metrics.json` without recording inputs, commit, or environment. Treat these files as unverified legacy artifacts; do not merge them into new summaries or describe the model as beating persistence based on this discrepancy.

## Remaining work before a Phase 0 result

1. Run the added pytest suite in an environment with the ML test dependencies installed.
2. Confirm the provenance and exact intended role of the existing CSV inputs; they are simulator-generated in this repository, so any evaluation on them is `simulation`, not `measured`.
3. Run the registered event-input ablation and compute early-warning lead time before answering RQ1.
4. Perform the sampler-balance and epoch-budget sensitivity runs in separate configs; do not tune against test outcomes.
5. Report all future comparisons with no test-driven tuning.
