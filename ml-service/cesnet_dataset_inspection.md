# CESNET TimeSeries integration and inspection

## Dataset and measurement

The first integration run targets **CESNET-TimeSeries24**, the version
supported by the pinned CESNET TS-Zoo 2.2.0 release, using institution traffic
series at their native 10-minute cadence. It documents 283 institutions and
548 subnets. A newer TimeSeries26 dataset is documented upstream, but is not
exposed by the pinned 2.2.0 package; do not silently substitute or label the
TimeSeries24 run as TimeSeries26. TimeSeries26 can be added once a released,
pinned compatible loader is available. Both datasets provide traffic counters,
including `n_bytes`, `n_packets`, and `n_flows`. `n_bytes` is the byte volume
observed during an interval; it is **not link utilization**. The experiment
therefore predicts `log1p(n_bytes per 10-minute interval)` and reports it as a
traffic-volume forecast. It makes no claim that this is EDGE-SDN link
utilization.

The TimeSeries24 institutions archive is about 479.4 MB compressed on the main
Zenodo record (the TS-Zoo HDF5 loader reports an 811 MB HDF5 source file at
download time). The TimeSeries26 institutions archive is about 1.6 GB
compressed / 4.3 GB extracted; the full IP archives are much larger. Both
dataset records are licensed CC BY 4.0. Cite the data paper and dataset record
when publishing:

- CESNET-TimeSeries26: <https://zenodo.org/records/21945629> (DOI
  `10.5281/zenodo.21945629`)
- CESNET-TimeSeries24: <https://zenodo.org/records/13382427>
- TS-Zoo API and loaders: <https://github.com/CESNET/cesnet-tszoo>
- TimeSeries26 documentation: <https://cesnet.github.io/cesnet-tszoo/cesnet_timeseries26/>
- TS-Zoo loading-data guide: <https://cesnet.github.io/cesnet-tszoo/loading_data/>

## Local data inspection status

The upstream documentation and schema have been inspected. The official
TimeSeries24 institution HDF5 was downloaded through TS-Zoo 2.2.0. The selected
32-series export has 1,289,536 rows, timestamps from `2023-10-09 00:03:49 UTC`
through `2024-07-14 21:50:52 UTC`, zero duplicate series/timestamp pairs, and
146,939 missing values (11.4%) in each of `n_bytes`, `n_packets`, and
`n_flows`. Per-series row counts are 40,298. The observed time deltas are mostly
10 minutes, with 160 non-10-minute intervals across the selected series; the
pipeline therefore skips windows spanning those gaps or containing missing
metrics. The export schema is `ts_id`, `id_time` (UTC), `n_bytes`, `n_packets`,
and `n_flows`, all numeric counters exported as float64. The exact source and
export SHA-256 values, code commit, host information, and parameters are in the
run `metadata.json`. Data and exports belong under
`ml-service/data/external/cesnet/`, which is ignored by Git. Do not commit the
archive or generated exports.

For provenance, this run uses **CESNET-TimeSeries24 v1**, Zenodo record
[13382427](https://zenodo.org/records/13382427) (DOI
`10.5281/zenodo.13382427`) with CESNET TS-Zoo 2.2.0. The selected
`id_institution` values, in numeric order, are: `8, 9, 20, 24, 41, 64, 69,
73, 80, 89, 105, 110, 114, 129, 136, 148, 154, 157, 159, 170, 181, 200, 201,
202, 215, 220, 233, 234, 253, 257, 267, 279`. TS-Zoo selected the 32 IDs with
seed `20261204`; the complete machine-readable record, including HDF5 and CSV
checksums, is in each run's `provenance.json`.

The source uses an integer `id_time` mapped to UTC timestamps by TS-Zoo's time
mapping. The TimeSeries24 TS-Zoo 2.2.0 DataFrame `datetime` mode raised a
length mismatch for the multi-series result; the acquisition code uses the
native `id_time` mode and performs the documented lookup through the timestamp
table. Exports supplied to this pipeline must use `ts_id`, UTC `id_time`, and
raw metrics. The pipeline rejects duplicate `(ts_id, id_time)` rows and
unparseable timestamps. It does not assume integer identifiers form a complete
time grid. It preserves missing intervals as gaps and excludes any training or
evaluation window whose timestamps are not exactly 10 minutes apart.

## Experiment protocol

- Use the institution source, 10-minute aggregation, and a fixed sample selected
  with seed `20261204`; save that selected list with the run.
- Use chronological per-series 70/15/15 train/validation/test splits. Scaling
  is fitted on training windows only. Input windows and future labels stay in
  their partition; no window crosses a split boundary.
- Forecast horizons are 10, 30, and 60 minutes (1, 3, and 6 native steps).
  A 15-minute horizon is not representable on the native grid and will not be
  interpolated or mislabeled.
- Compare the zero-change persistence anchor with a delta LSTM on identical
  timestamp windows. The model predicts a change from the last log-byte value;
  zeroed output weights reproduce persistence exactly.
- Five fixed seeds are configured. Early stopping selects the checkpoint using
  validation MAE. The test split is used only once for final metrics.
- Results must be described as measured forecasts over the selected CESNET
  institution series, not as an SDN control experiment or utilization result.

## Results status

### Measured TimeSeries24 results

The registered five-seed run completed. The values below are test-set MAE in
decimal MB (`1 MB = 1,000,000 bytes`) averaged over the five seeds; brackets are
95% t intervals across seed-level metrics. `n` is the total number of valid test
forecast rows over those five runs. Pairwise tests average errors within each
institution and use the 29 institutions with valid paired windows.

| Horizon | LSTM MAE, mean ± SD [95% CI] | Persistence MAE | n | Holm-adjusted Wilcoxon p | Source |
|---:|---:|---:|---:|---:|---|
| 10 min | 51.21 ± 0.32 [50.82, 51.60] MB | 71.38 MB | 80,900 | 1.12e-8 | measured |
| 30 min | 60.54 ± 0.16 [60.35, 60.74] MB | 79.16 MB | 80,855 | 1.12e-8 | measured |
| 60 min | 59.73 ± 0.17 [59.52, 59.93] MB | 82.94 MB | 80,805 | 1.12e-8 | measured |

On this fixed 32-institution subset and split, the delta LSTM had lower byte
MAE than persistence at all three tested horizons. This is a result about
CESNET institution byte volume, not EDGE-SDN utilization or closed-loop
outcomes. The paired unit was institution ID (`n=29` pairs); the signed mean
paired MAE differences were -18.90, -17.56, and -21.83 MB for 10, 30, and 60
minutes, respectively. Persistence is deterministic on the fixed test data, so
its zero across-seed standard deviation and degenerate t interval describe only
seed variation, not population uncertainty. Raw predictions, per-seed metrics,
metadata, checksums, and corrected paired tests are under
`results/raw/cesnet_timeseries24/20261204T072350Z/`; the versioned aggregate is
in `results/summary/`.

Earlier acquisition, training, and aggregation attempts are retained as failed,
aborted, or superseded timestamped artifacts. They are excluded from the table.
