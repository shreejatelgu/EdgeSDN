# RQ2 Phase 2A Pilot Diagnosis

**Scope:** Read-only diagnosis of the five attempts recorded in
[`runs.json`](../results/raw/rq2_twin_fidelity/20261204T110704Z/runs.json).
No live experiment was started, no policy was changed, and the original run
records were left untouched.

## Finding

**Primary classification: Topology or capacity constraint.**

For the four attempts with linked recommendation records (IDs 66–69), the
backend forecasted congestion on access links `a2-d1`, `a5-d3`, or `a4-d2`.
These links are single-homed access uplinks in the defined topology. The
candidate generator can create a REROUTE only when it finds a path avoiding
the target link; it found none. It generated only same-path RATE_LIMIT
candidates for LAB or LIBRARY in four recommendations, and no candidate for
ADMIN in the fifth. The twin showed no qualifying improvement for the four
RATE_LIMIT candidates, so the existing `minImprovement=0.05` gate correctly
left them `NO_GAIN`. No candidate reached manual approval.

The configured UDP workload was EXAM_HALL, not the forecasted LAB, LIBRARY, or
ADMIN targets. The topology documentation identifies `c1-d4` as the shared
baseline bottleneck and `c2` as its alternate route; the recorded predictions
did not target that reroutable link. EXAM_HALL's baseline route is
`a6-d4-c1-d1-a1`, so it does not traverse the predicted access links. This is
a pilot targeting/configuration mismatch, not evidence that production
thresholds should be lowered.

Predictions were fresh, but not from the intended ML provider: the backend
audit records repeated ML connection failures and RULE_BASED fallbacks. This
is a contributing validity concern, not the direct reason those four
recommendations were rejected. The first attempt timed out waiting for a
matching `PENDING_APPROVAL`; its raw record does not preserve the evaluation
run ID, so a nearby recommendation cannot be conclusively attributed to it.

## Evidence and per-attempt outcomes

All times below are UTC. The backend recommendation and audit records were
read using GET endpoints; records were not modified.

| Attempt / repetition | Workload and measured demand | Prediction | Candidate and twin result | Final status and restoration |
|---|---|---|---|---|
| 1 / 3 — `3abca9c2-5ec6-49e2-bde4-87b6349850f2` | Configured UDP, EXAM_HALL, 25 Mbps total, 900 s; audit says 4 flows. EXAM_HALL group telemetry: mean 75.0 Mbps (19 samples; 0.574–95.345). `a2-d1` telemetry: mean 95.12% (max 119.05%). These counters are not experiment-tagged. | No evaluation run ID or recommendation ID persisted in the raw record. Nearby record 65 was generated 11:09:24.077 for `a2-d1`, 30 min, 131.69% predicted, confidence 58.64%, but its link to this attempt is unverified. | Nearby record 65 had 1 candidate: RATE_LIMIT LAB, no REROUTE; raw improvement −0.0962, `NO_GAIN`. Twin target-link utilization 14.46% → 16.47%; busiest-link utilization 100.19% → 100.03%; latency 14.66 → 19.01 ms; loss 88.33% → 88.36%. Do not attribute this candidate to attempt 1 without the missing run ID. | Raw result: `TimeoutError: no PENDING_APPROVAL recommendation appeared before timeout`. Traffic was stopped; cleanup health was `healthy_baseline`. No enforcement was recorded. |
| 2 / 5 — `28cc3cd1-cac3-4772-a94c-4bfa9ff3fe79` | Same configured workload. EXAM_HALL telemetry: mean 81.457 Mbps (4 samples; 71.272–95.353). `a2-d1`: mean 94.41% (max 119.19%). | Rec 66, 11:10:18.525; `a2-d1`, 30 min, 133.19% (87.64–150%), risk 1.000, confidence 54.45%, RULE_BASED. | 1 RATE_LIMIT LAB candidate; no REROUTE. Raw improvement −0.1057, score 0.0981, `NO_GAIN`. Twin target 15.05% → 15.95%; max 99.92% → 99.97%; latency 15.77 → 21.59 ms. | `NO_ACTION_RECOMMENDED`; traffic stopped; `healthy_baseline`; no enforcement. |
| 3 / 2 — `19752781-1c2e-497c-be58-106176da6ba4` | Same configured workload. EXAM_HALL telemetry: mean 74.374 Mbps (3 samples; 56.799–94.895). `a5-d3`: mean 93.18% (max 119.23%). | Rec 67, 11:10:58.797; `a5-d3`, 30 min, 132.13% (84.44–150%), risk 1.000, confidence 52.32%, RULE_BASED. | 1 RATE_LIMIT LIBRARY candidate; no REROUTE. Raw improvement −0.1119, score 0.0949, `NO_GAIN`. Twin target 14.87% → 16.49%; max 100.18% → 99.92%; latency 12.30 → 14.27 ms. | `NO_ACTION_RECOMMENDED`; traffic stopped; `healthy_baseline`; no enforcement. |
| 4 / 1 — `14838afe-3b2f-4dfc-9442-2227206b2066` | Same configured workload. EXAM_HALL telemetry: mean 75.386 Mbps (4 samples; 71.305–87.546). `a5-d3`: mean 94.29% (max 118.82%). | Rec 68, 11:11:38.173; `a5-d3`, 30 min, 126.78% (77.43–150%), risk 1.000, confidence 50.66%, RULE_BASED. | 1 RATE_LIMIT LIBRARY candidate; no REROUTE. Raw improvement −0.0411, score 0.0915, `NO_GAIN`. Twin target 14.87% → 14.47%; max 99.94% → 99.93%; latency 15.01 → 16.71 ms. | `NO_ACTION_RECOMMENDED`; traffic stopped; `healthy_baseline`; no enforcement. |
| 5 / 4 — `d7a826da-21d0-44f6-9c3e-57efeb778d12` | Same configured workload. EXAM_HALL telemetry: 89.247 Mbps (one sample). `a4-d2`: 103.80% (one sample). | Rec 69, 11:12:18.445; `a4-d2`, 30 min, 128.80% (77.82–150%), risk 1.000, confidence 49.01%, RULE_BASED. | 0 candidates. ADMIN is HIGH priority (not eligible for RATE_LIMIT), and `a4-d2` has no alternate path; no REROUTE was generated. No twin candidate result exists. | `NO_ACTION_RECOMMENDED`; traffic stopped; `healthy_baseline`; no enforcement. |

The group rates above are delivered host-port telemetry from the backend, not
tagged measurements of the experiment's UDP streams. They substantially
exceed the configured 25 Mbps workload, so the available records do not
establish that this traffic was isolated from other/background traffic. The
controller audit confirms four UDP flows were started with the EXAM_HALL
25 Mbps demand and that each was stopped. Historical per-flow offered and
delivered rates were not retained; the current agent status is stopped with
zero streams and cannot reconstruct those rates.

### First-attempt timeout

The first raw run spans 11:07:04.891–11:10:12.724 and reports only
`TimeoutError: no PENDING_APPROVAL recommendation appeared before timeout`.
Unlike the other four raw records, it has no recommendation or prediction run
ID. The backend audit has nearby recommendation records (64 and 65), but the
raw run does not establish that either has the `predictionRunId` returned by
this attempt's evaluation. The runner filters by that exact ID and waits for
`PENDING_APPROVAL`; consequently the timeout is not evidence of an approval
failure. Rec 65 is `NO_ACTION_RECOMMENDED`, but attributing it to attempt 1
would be speculative. Preserve this attempt as **unmatched timeout**, not as a
valid KPI repetition.

## Decision gates checked

- **Forecast trigger:** Current policy uses congestion utilization 0.80 and
  congestion risk 0.50. The four linked forecasts were above both, so
  congestion detection did trigger.
- **Prediction freshness/provider:** Forecast timestamps above are within
  milliseconds of their recommendation creation times; they were not stale.
  Audit records repeatedly say `Provider ML failed` with
  `ML service unreachable (predict)` for `localhost:8001`, then
  `RULE_BASED` fallback. Treat the fallback as a pilot validity issue.
- **Candidate generation / topology:** `a2-d1`, `a5-d3`, and `a4-d2` are
  access uplinks to individual groups. They do not have an alternate path
  around the access link. The topology instead describes the shared
  `c1-d4` link as the loaded baseline path and `c2` as the alternate.
- **Minimum improvement:** Policy `minImprovement` is 0.05. Four simulated
  candidates had raw improvements −0.0962, −0.1057, −0.1119, and −0.0411.
  All correctly failed the strict `rawImprovement > minImprovement` gate.
- **Candidate score:** Scores (0.1078, 0.0981, 0.0949, 0.0915) rank candidates;
  they are not the manual-approval eligibility gate. The auto-approval score
  and confidence thresholds apply only in AUTO mode.
- **Twin:** Simulations completed for the four RATE_LIMIT candidates. They
  did not relieve the forecast target/bottleneck enough and generally
  worsened latency. No REROUTE twin result exists because no REROUTE candidate
  was generated. Rec 69 had no candidate to simulate.
- **Approval:** Policy was MANUAL with `minImprovement=0.05`, maximum three
  candidates, utilization threshold 0.80, and risk threshold 0.50. No record
  reached `PENDING_APPROVAL`; no approval request failed.
- **Cleanup:** All five raw records say traffic was stopped in cleanup and
  cleanup health was `healthy_baseline`. None records an enforcement ID.

The raw experiment metadata also reports a later summary-generation error,
`KeyError: 'mape_not_applicable_n'`. It occurred after the five attempts and
does not explain their recommendation outcomes.

## Revised pilot proposal — requires explicit approval

Do not rerun until this proposal is approved. Keep the existing
recommendation policy unchanged; in particular, do not lower `minImprovement`
or other decision thresholds.

1. Keep the workload at UDP / EXAM_HALL / 25 Mbps / 900 s; do not increase
   offered load to force a candidate. Confirm the generated profile is four
   flows totaling 25 Mbps.
2. Before starting traffic, require the agent to report no active workload and
   establish a clean, stable live-telemetry baseline. Do not proceed when
   measured group traffic is unexplained or materially exceeds the configured
   workload.
3. Restore and verify ML service reachability from the backend. For this
   research pilot only, abort before starting traffic if the evaluation uses
   RULE_BASED fallback; do not change production fallback behavior.
4. Add a **runner-only eligibility gate** for a forecast target of `c1-d4`
   (or another topology-reviewed link with a verified alternate path) and a
   selectable REROUTE for the configured workload class. If the natural
   forecast targets a single-homed access link, record a skipped/non-valid
   attempt and stop traffic; do not force or rewrite the forecast.
5. Improve per-attempt evidence capture before any rerun: persist the
   evaluation `runId` immediately; persist recommendation ID/status/candidate
   rejection details for terminal outcomes; record the agent's returned
   offered/delivered rates and per-flow results; and tag telemetry by
   experiment ID. This will distinguish a genuine no-action from an
   unmatched timeout and separate the pilot stream from background traffic.
6. Preserve manual approval and existing cleanup behavior. Count a KPI
   repetition only after a selectable REROUTE is manually approved, live
   baseline/post measurements are captured, and restoration succeeds.

The target-link and selectable-REROUTE requirements above are proposed
experiment-runner guards, not current YAML settings or production policy
changes. They must be implemented and reviewed before a follow-up pilot. The
four `NO_ACTION_RECOMMENDED` results remain valid operational observations,
but none is a successful twin-versus-live KPI repetition; the timeout remains
unmatched and is also not a valid repetition.

## Evidence sources

- Raw pilot artifacts: [`config.yaml`](../results/raw/rq2_twin_fidelity/20261204T110704Z/config.yaml),
  [`metadata.json`](../results/raw/rq2_twin_fidelity/20261204T110704Z/metadata.json),
  [`runs.json`](../results/raw/rq2_twin_fidelity/20261204T110704Z/runs.json),
  [`runs.jsonl`](../results/raw/rq2_twin_fidelity/20261204T110704Z/runs.jsonl),
  [`failures.jsonl`](../results/raw/rq2_twin_fidelity/20261204T110704Z/failures.jsonl),
  and [`twin-vs-live.csv`](../results/raw/rq2_twin_fidelity/20261204T110704Z/twin-vs-live.csv).
- Persisted backend recommendation records 65–69 and audit events for
  recommendation creation, twin simulations, no-action outcomes, prediction
  fallback, workload start/stop, plus historical link/group telemetry.
- Implementation evidence: [`CandidateGenerator.java`](../backend/src/main/java/com/edgesdn/recommendation/CandidateGenerator.java),
  [`RecommendationPipeline.java`](../backend/src/main/java/com/edgesdn/recommendation/RecommendationPipeline.java),
  [`PolicyConfig.java`](../backend/src/main/java/com/edgesdn/policy/PolicyConfig.java),
  [`topology.py`](../twin-agent/agent/topology.py),
  [`TrafficProfileBuilder.java`](../backend/src/main/java/com/edgesdn/twin/TrafficProfileBuilder.java),
  and [`rq2_twin_fidelity.py`](../experiments/rq2_twin_fidelity.py).
