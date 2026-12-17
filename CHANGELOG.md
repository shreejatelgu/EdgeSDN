# Changelog

All notable implementation and research-infrastructure changes to EDGE-SDN are documented in this file.

## Unreleased

- Added `docs/GAP_REPORT.md` auditing repository state against phases 0-8, with missing spec/input files called out explicitly.
- Expanded `experiments/PLAN.md` with RQ pairing, RQ3 six-condition Friedman/post-hoc design, seed t-CI degrees of freedom, pilot/full-run sizes, wall-clock budgets and event-disable definitions.
- Completed experiment statistical helpers for t intervals, Wilcoxon/Holm analysis, Spearman correlation, k-condition Friedman/post-hoc comparisons, paired effect sizes and Wilson intervals.
- Added JUnit coverage for the shared experiment guard and its default/off-by-default, authorization and audit behavior.
