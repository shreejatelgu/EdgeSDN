# RQ2 Phase 2A pilot validation

## Status

The five registered UDP/REROUTE pilot attempts ran on 2026-12-04, but **zero
valid repetitions completed**. Every attempt ended before enforcement because
the recommendation engine returned `NO_ACTION_RECOMMENDED` (the first attempt
timed out waiting for an approvable recommendation). No paired baseline and
post-enforcement KPI samples were collected, so no twin-versus-live accuracy
claim or summary table is available. The run is retained at
`results/raw/rq2_twin_fidelity/20261204T110704Z/` with all five failure records.

ADMIN authentication and experiment mode were verified successfully. The CSV
export returned HTTP 200 with the expected schema and one existing row, but
that row is explicitly `missing_live_sample`; it is not a measured observation.
The pilot preflight also passed: ODL was reachable with 12 switches, the twin
agent reported live and twin UP, the loaded topology contained `EXAM_HALL`,
approval mode was MANUAL with a 180-second monitoring window, and no active
enforcement was present.

Matplotlib 3.11.2 and the declared experiment requirements are installed in
the isolated WSL environment `/tmp/edge-sdn-rq2-venv`; `experiments/requirements.txt`
records the dependency. The runner checks for Matplotlib before starting any
live workload.

The two earlier timestamped preflight records are retained at
`results/raw/rq2_twin_fidelity/20261204T094130Z/` and
`results/raw/rq2_twin_fidelity/20261204T094323Z/`. Both say `not_run`, record
the missing credentials, and contain the registered config and host metadata.
They are environment checks, not experiment repetitions. No 360-run grid was
started. The later pilot used the running backend's environment credentials;
the password was not added to the repository or runner.

## Inspection findings

- `LiveKpiCollector` obtains per-link utilization from live telemetry and
  latency/loss from live ping probes. Before this change, enforcement retained
  only the baseline and latest KPI JSON.
- `RecommendationCandidate.twinKpiJson` contains simulated target/max link
  utilization and protected latency, loss, and delivered Mbps. The recommendation
  baseline KPI JSON provides the matching twin baseline.
- The twin agent's current traffic implementation runs iperf2 UDP. Its live
  traffic status parses the client output for delivered Mbps and records offered
  Mbps. It has no TCP workload implementation or TCP parser.
- `results/rq2_reroute_udp_evaluation.json` contains an HTTP 401 response, not
  experiment data. The dated 2026-11-29 recommendation/evaluation artifacts
  contain twin predictions or forecasts but no paired post-enforcement live KPI
  time series. The pending-recommendations file is empty.

## Implemented Phase 2A path

- `live_kpi_sample` persists the enforcement ID, experiment ID, explicit sample
  phase, elapsed offset, UTC timestamp, target/max link utilization, probe RTT
  and loss, workload protocol, offered Mbps, and measured UDP delivered Mbps.
  Baseline and post-enforcement samples are distinguished by phase, not inferred
  from a possibly nonzero baseline offset. The table is indexed by enforcement
  and elapsed offset.
- The ADMIN-only `/api/experiments/twin-vs-live.csv` endpoint is available only
  when `EDGE_EXPERIMENT_MODE=true`. Its guard writes an audit event naming the
  mode. Each exported row represents one live sample; twin values are repeated
  on those sample rows, avoiding a many-to-many join. Missing KPI values export
  as `NA`.
- The runner uses the standard ADMIN approval endpoint and a twin-selectable
  REROUTE. It checks ADMIN/experiment mode, MANUAL approval, topology, network
  health, and a clean enforcement baseline. It has timeout, cleanup/revert,
  traffic stop, and final network-health checks. No force-apply path is used.
- The initial registered attempt count is five with randomized order and seed
  `20261204`. Only after the pilot is validated should the runner be invoked for
  10–15 valid repetitions. TCP and RATE_LIMIT remain out of scope.
- The extended-run option requires a pilot summary JSON with five complete
  repetitions and paired values for all three KPIs. Further runs use timestamped
  summary names if the initial summary names already exist, preserving earlier
  outputs.
- Statistical units are repetitions: post-action sample values are averaged
  within a repetition, then differenced against its baseline. Utilization is a
  fraction of link capacity on the recommendation's target link; latency and
  loss are mean end-to-end ping RTT milliseconds and packet-loss percentage
  points. Packet-loss comparisons use absolute percentage-point errors; MAPE is
  not reported for loss and is suppressed for near-zero utilization/latency
  deltas. These WSL Mininet outcomes are simulation results, not physical
  production-network measurements.

## Validation

- Python syntax compilation passed for the RQ2 runner and shared stats module.
- `python -m pytest experiments/tests ml-service/tests twin-agent/tests -q`:
  **27 passed**. This includes RQ2 repetition aggregation and missing-baseline
  handling tests, existing forecaster tests, and twin-agent tests.
- Backend Java tests were not runnable in this workspace: Maven and both Maven
  wrapper scripts are absent on Windows. In WSL Ubuntu, `mvn test` compiled 93
  Java source files and finished `BUILD SUCCESS`; the project has no Java test
  sources, so this was a compile/package lifecycle check rather than an
  integration-test pass.
- ADMIN preflight passed with role `ADMIN` and `experimentMode=true`. Export
  returned HTTP 200, all 30 expected columns, and one pre-existing row marked
  `missing_live_sample`.
- All five attempts were recorded. Attempt 1 timed out waiting for a pending
  approval; attempts 2–5 received `NO_ACTION_RECOMMENDED`. All five ended with
  `cleanup_health=healthy_baseline`; there were no enforcement IDs, so no
  rollback was needed. Final checks confirmed traffic stopped, zero active
  enforcements, controller reachable, and 12 switches connected.
- No run produced baseline/post-enforcement live KPI pairs. The runner withheld
  RQ2 summary output; a missing-field bug in that no-valid-data path was fixed
  after the run so future no-pair runs report an explicit `not run` reason.

## Existing artifacts and next step

No files under `results/summary/rq2_twin_fidelity*` were created. Do not run
extended repetitions or Phase 2B: the pilot gate did not pass. Diagnose why
this workload produces no approvable REROUTE candidate and register a revised
pilot configuration before requesting another live run.
