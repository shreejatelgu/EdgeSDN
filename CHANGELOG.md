# Changelog

All notable implementation and research-infrastructure changes to EDGE-SDN.
Behavioural changes are listed separately from docs/tests. Status tags:
[VERIFIED] unit-tested here, [UNVERIFIED: needs VM] written but not run on Mininet/ODL, [NOT RUN] no experiment executed.

## Unreleased

### Bug fixes
- Mapped RQ3 metric sample fields to the snake_case columns created by the PostgreSQL migration.

### Behavioural changes (all OFF by default; require EXPERIMENT_MODE=true + ADMIN + audit event)
- Phase 3: six `controlMode` values (NO_ACTION, REACTIVE_THRESHOLD, EDGE_NO_TWIN_GATE,
  EDGE_EVENT_UNAWARE, EDGE_MANUAL, EDGE_AUTO). REACTIVE_THRESHOLD reroutes after N consecutive
  samples above theta; EDGE_NO_TWIN_GATE marks candidates unsimulated and uses a static heuristic.
  [UNVERIFIED: needs VM]
- Phase 3: 1 s metrics recorder (per-link utilisation, protected-traffic RTT p50/p95/p99, loss,
  throughput, event markers) with CSV export; live probe response now includes raw RTT samples.
  [UNVERIFIED: needs VM]
- Production behaviour with EXPERIMENT_MODE unset: unchanged. [VERIFIED by guard tests]

### Tests and tooling
- Shared `ExperimentModeGuard` JUnit tests: default off, authorization, audit event. [VERIFIED]
- `experiments/lib/stats.py`: t intervals, Wilcoxon + Holm, Spearman, k-condition Friedman with
  post-hoc, paired effect sizes, Wilson intervals; pytest against reference values. [VERIFIED]
- Phase 3: append-only RQ3 runner and paired episode-level Friedman/Wilcoxon analysis. [NOT RUN]

### Documentation
- `docs/GAP_REPORT.md`: audit of repository vs phases 0-8.
- `experiments/PLAN.md`: pairing definition, six-mode Friedman design, seed CI degrees of freedom,
  pilot/full sizes, wall-clock budgets, event-disable definitions.

### Known issues
- RQ3 migration and code are unit-tested, but deployment schema application is pending the documented Flyway migration step.
- No RQ3 experiment has been run; RQ3 result rows and summaries are not available.