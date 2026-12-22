# CellLineage

**Lint your cell tracks before analysis.**

CellLineage is a local, offline quality gate for cell-tracking output. After a
tracker (for example TrackMate, a Cellpose-based pipeline, or a SAM2-based
pipeline) exports a trajectory table, CellLineage audits that table — before
it enters migration, cell-cycle, division-lineage, or phenotype analysis —
for deterministic structural problems (duplicate detections, broken parent
references, parent/child time-order violations, lineage cycles, explicit
division-count errors), for motion anomalies under stated assumptions, and
for pairwise ID-swap *candidates*. Every finding carries a minimal evidence
witness: the rule, the track IDs, the frame range, the input source rows,
the observed values, and the threshold or comparison it was judged against.
Results export as a reproducible `celllineage.report/1` JSON report, an
issues CSV, and a standalone HTML report.

It is not a tracker, not a lineage editor, and not a general
lineage-analysis library. It does not segment images, re-run tracking,
repair tracks, or draw biological conclusions. Your input file is never
modified.

## Install

Requires Python 3.12 (the package pins `>=3.12,<3.13`).

With [uv](https://docs.astral.sh/uv/) (uses the locked versions in
`uv.lock`):

```bash
uv sync
uv run celllineage --help
```

With pip, into your own environment:

```bash
pip install -e .
celllineage --help
```

There is no GPU, account, API key, or paid service involved. Everything
runs on local CPU.

## Quick start (synthetic demo)

Generate the deterministic synthetic fixtures and a small demo table that
contains a hard error, a soft warning, and an `UNDETERMINED` case, then
audit it:

```bash
uv run celllineage synthetic --seed 20261129 --fixtures 500 --output build/synthetic
uv run celllineage audit build/synthetic/demo.csv --output build/audit
uv run celllineage validate-report build/audit/report.json
```

All demo and fixture data is synthetic. No real microscopy data ships with
this repository, and none is needed to try it. (The `audit` step above
exits 1 on purpose: the demo contains a hard `ERROR`, which is exactly
what the exit code is for.)

## CLI

Three commands (plus `version` / `--version`):

```bash
# 1. Audit a trajectory CSV; writes report.json, issues.csv, report.html
celllineage audit tracks.csv --output out/
celllineage audit spots.csv --map trackmate --output out/
celllineage audit tracks.csv --map my_mapping.json --max-gap-frames 2 \
    --coordinate-unit um --frame-interval 30 --output out/

# 2. Generate synthetic fixtures, manifest, and demo.csv
celllineage synthetic --seed 20261129 --fixtures 500 --output build/synthetic

# 3. Validate a report against the celllineage.report/1 schema
celllineage validate-report out/report.json
```

Exit codes are CI-friendly: `audit` exits 0 when no `ERROR` issue is found
(`WARN`/`UNDETERMINED` alone still exit 0), 1 when at least one `ERROR` is
found, and 2 on input/usage errors. `validate-report` exits 0 when valid,
1 when invalid (every problem is printed), 2 when the file is missing or
not JSON. Useful `audit` options: `--strict-continuity` (gap findings
become `ERROR`), `--allow-external-parents`, `--absolute-speed-limit X`
(your own limit in coordinate-unit per frame; exceeding it is `WARN`,
never `ERROR`; there is no default limit), `--no-swap`, and
`--formats json,csv,html`.

## Local UI

```bash
uv run streamlit run src/celllineage/ui/app.py \
    --server.address 127.0.0.1 --server.headless true
```

Then open the printed local address in your browser. The UI covers import
and column mapping, audit configuration, a summary overview, the lineage
graph with abnormal edges, a track inspector (including same- vs
swapped-assignment costs for swap candidates), issue evidence, and
JSON/CSV/HTML export. It also loads the fixed synthetic demo (one hard
error, one swap candidate, one `UNDETERMINED` case, one clean division) so
the three outcome kinds are visible without any data of your own. The
server binds to `127.0.0.1` only and usage stats are disabled in
`.streamlit/config.toml`; uploads are capped at 50 MB, matching the CSV
input limit.

## Input format and column mapping

One UTF-8 CSV per audit (comma- or tab-delimited, at most 50 MiB). If your
export already uses the canonical column names, no mapping is needed:

```csv
sequence_id,frame,track_id,x,y,parent_track_id,event,area,mean_intensity
SYN-001,0,10,10.0,5.0,,,25.0,0.80
SYN-001,1,10,11.0,5.2,,,26.0,0.82
SYN-001,2,10,12.0,5.5,,division_complete,48.0,0.81
SYN-001,3,11,11.1,6.0,10,,24.0,0.78
SYN-001,3,12,13.0,5.8,10,,23.0,0.79
```

Required fields are `frame` (non-negative integer), `track_id`, `x`, and
`y` (finite numbers). Optional: `sequence_id` (single-sequence exports
without it are assigned `default`), `z`, `timestamp`, `parent_track_id`,
`event` (for example `division_complete` / `division_partial`),
`confidence`, `area`, `mean_intensity`, and `source_node_id`. A missing
parent is never guessed from spatial proximity.

If your columns have other names, map them with a JSON file passed to
`--map`, mapping each canonical field to your column name:

```json
{"frame": "Frame", "track_id": "Track", "x": "X", "y": "Y",
 "parent_track_id": "Parent"}
```

A built-in TrackMate preset (`--map trackmate`, also in
`presets/trackmate_csv.json`) maps the TrackMate spots-in-tracks export
(`FRAME`, `TRACK_ID`, `POSITION_X/Y/Z`, `POSITION_T`, `QUALITY`,
`MEAN_INTENSITY_CH1`, `ID`). That export carries no parent or event
column, so parent/division rules report nothing for it rather than
inventing parents. Row-level data problems (empty track ID, illegal frame,
non-finite coordinates) become `VALIDATION.*` issues citing the source row
instead of aborting the audit. The full contract is in
[docs/INPUT_SCHEMA.md](docs/INPUT_SCHEMA.md).

## Report schema

`report.json` follows schema `celllineage.report/1`:

| Field | Contents |
|---|---|
| `schema` | Always `celllineage.report/1` |
| `project_version`, `input_sha256`, `config_sha256` | Provenance and reproducibility anchors (`input_sha256` hashes the normalized input; the CLI also records the raw file hash as `run_metadata.input_file_sha256`) |
| `summary` | `sequences`, `detections`, `tracklets`, `lineage_components`, `error_count`, `warning_count`, `undetermined_count` |
| `issues[]` | `issue_id`, `rule_id`, `severity`, `sequence_id`, `track_ids`, `frame_range`, `evidence` (source rows, observed values, thresholds), `explanation`, `limitations` |
| `graph` | Tracklet node references and parent-child edges (the raw input table is not embedded) |
| `run_metadata` | Ruleset version and run environment; generation time lives here and is excluded from the stable result hash |

The same input and configuration produce the same issue ordering and the
same canonical report hash. `issues.csv` is the flat issue list for
spreadsheets and pipelines; `report.html` is a standalone page with
embedded CSS and no external references, safe to archive or share offline.

## Rules at a glance

Full definitions, thresholds, and calibration notes:
[docs/RULE_CATALOG.md](docs/RULE_CATALOG.md).

| Rule group | Default severity | What it checks |
|---|---|---|
| `VALIDATION.*` | `ERROR` | Missing track ID, illegal frame, non-finite coordinates, invalid optional values, duplicate node keys (per source row) |
| `STRUCT.DUPLICATE_NODE` / `STRUCT.DUPLICATE_TRACK_FRAME` | `ERROR` | Same `(sequence_id, frame, track_id)` more than once |
| `STRUCT.INCONSISTENT_PARENT` / `STRUCT.MULTIPLE_PARENTS` | `ERROR` | One tracklet declaring several parents; fusion is reported as `UNSUPPORTED_FUSION`, never silently dropped |
| `STRUCT.PARENT_NOT_FOUND` | `ERROR` (`INFO` if you allow external parents) | Declared parent absent from the table |
| `STRUCT.PARENT_TIME_ORDER` | `ERROR` | Parent does not end strictly before the child starts |
| `STRUCT.LINEAGE_CYCLE` | `ERROR` | Directed cycle in the parent-child graph |
| `STRUCT.DIVISION_COUNT` | `ERROR` | Only an explicit `division_complete` requires exactly two children; `division_partial` allows one or two; undeclared divisions are not hard errors |
| `TIME.GAP_EXCEEDED` | `WARN` (`ERROR` in strict mode) | More missing frames than `--max-gap-frames` allows (default 2). Gaps can be genuine — entering/leaving the field, occlusion, dropped frames — so they are not hard errors by default |
| `TIME.TIMESTAMP_REVERSAL` | `ERROR` (`WARN` on a repeat) | Within one tracklet, `timestamp` must strictly increase with `frame`; a decrease is an error, an equal timestamp across frames a warning (coarse clock resolution). Rows without timestamps are skipped, never imputed |
| `MOTION.OUTLIER` | `WARN` / `UNASSESSED` | Speed/acceleration robust (median/MAD) outliers within a tracklet, with materiality gates. No default absolute speed threshold |
| `MOTION.PAIRWISE_ID_SWAP_CANDIDATE` | `WARN` / `UNDETERMINED` | Swapped-assignment constant-velocity residual far below the recorded assignment. A candidate for human review, never proof of an identity exchange |

## Synthetic benchmark results — read the boundary first

> **Boundary (PROJECT_BOOK §12.3):** the numbers below cover only this
> project's own synthetic fault model — generated fixtures with injected
> faults of known kinds. They are **not** accuracy on real microscopy
> data, they do not show that all real ID switches are identifiable, and
> the unobservable-swap family is precisely the part that must abstain.
> No real-data accuracy or commercial value is claimed anywhere in this
> repository.

Measured by the independent week-1 gate (`evidence/week1-metrics.json`,
seed 20261129, 500 fixtures, dev/holdout split by fixture ID, thresholds
calibrated on dev only):

| Metric (holdout unless noted) | Result |
|---|---|
| Observable injected anomalies, macro-F1 (4 classes) | 1.0000 (duplicate 15, observable swap 17, parent/division 19, time gap 16; precision/recall 1.0000 each) |
| Clean-fixture false-positive rate | 0.0000 (0/26 holdout, 0/140 overall) |
| Unobservable-swap abstention (`UNDETERMINED`) | 100% (7/7 holdout, 50/50 overall) |
| Hard structural invariants, exact oracle match | 500/500 fixtures |
| Determinism (same input/config, same report hash) | 24/24 sampled fixtures |

These are regression gates for the synthetic fault model, nothing more.
What they do establish: the rules detect the injected fault families they
were designed for, stay silent on the clean negative families (fast
migration, normal division, allowed gaps, entering/leaving), and abstain
where identity is not observable from coordinates.

## Honest boundaries

- **Synthetic-only validation.** Every fixture, benchmark, and metric here
  is generated synthetic data. Nothing in this repository measures
  performance on real microscopy data.
- **`UNDETERMINED` and `UNASSESSED` are abstentions, not passes.**
  `UNDETERMINED` means coordinate evidence cannot decide identity at a
  close encounter, an ambiguous residual improvement, a meet/approach
  (within one mean step) where history is insufficient to predict, or a
  declared division/fusion context (siblings, parent-child coexistence,
  fusion co-parents) that meets/approaches or improves at all below the
  warning gates; `UNASSESSED` means a motion rule could not be evaluated
  (for example a tracklet too short for robust statistics). Neither means
  "checked and fine", and neither is counted as a detection.
- **A swap candidate is not proof of an identity exchange.** A
  `MOTION.PAIRWISE_ID_SWAP_CANDIDATE` warning says only that the swapped
  assignment fits constant-velocity motion better than the recorded one.
  When two similar cells swap identities in a way that leaves coordinates
  and motion smooth, coordinates and IDs alone cannot distinguish a real
  crossing from an ID swap — where such a case presents as a close
  encounter, an ambiguous improvement, an insufficient-history approach,
  or a division/fusion-context encounter, it is reported `UNDETERMINED`.
  A pair that never meets or approaches and shows no swap improvement
  (for example two distant parallel tracks with insufficient history)
  produces no swap issue at all: there is no identity candidate to
  abstain on, and that silence is not a claim that a signature-free
  exchange did not happen.
- **Motion findings are warnings.** Speed/acceleration outliers are
  relative to the tracklet's own median/MAD unless you configure an
  absolute limit with units. A genuine rapid movement, a segmentation
  jump, and an identity error can produce the same signature.
- **Coordinates only.** Appearance, masks, and ground truth are not used;
  `area`/`mean_intensity`/`confidence` are carried as evidence, not as
  identity features. See [docs/LIMITATIONS.md](docs/LIMITATIONS.md) for
  the full list, including format scope (CSV only), threshold calibration
  range, and pairwise-check performance limits.

## Privacy

Local and offline by design:

- Input files are read from your disk, processed in the local process,
  and never uploaded or modified. Reports contain minimal evidence rows,
  not a copy of your table.
- No telemetry, no account, no analytics, no LLM or API calls, no remote
  fonts or CDN assets. The HTML export is standalone with embedded CSS.
- The Streamlit UI binds to `127.0.0.1` with usage stats disabled
  (`.streamlit/config.toml`).
- First-party source is scanned by `tests/privacy/test_offline_privacy.py`:
  no network-client imports or calls, no external `http(s)` resource
  references, and no environment-variable reads (so no environment secret
  can be picked up at runtime). Note the dependency tree includes
  network-capable transitive libraries of Streamlit (for example
  `requests`); CellLineage code never imports them. They are inventoried
  in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## How this differs from Pycellin, TrackMate, and traccuracy

Pycellin is a graph-based lineage-*analysis* framework (morphology, motion,
time, and topology properties over TrackMate XML / GEFF / CTC / trackpy
inputs); TrackMate is a tracker with TrackScheme lineage display,
split/merge/gap-closing, and manual track editing; traccuracy computes
ground-truth benchmark metrics (TRA/LNK-style) when a reference annotation
exists. CellLineage does none of those jobs: it is a post-hoc linter for
the exported table, applying deterministic quality rules with minimal
evidence witnesses and reproducible machine-readable reports, without
requiring ground truth and without re-tracking or editing anything. The
detailed boundary, including GEFF, is in
[docs/COMPETITOR_BOUNDARY.md](docs/COMPETITOR_BOUNDARY.md). No code from
those projects is used or copied; Pycellin is not a runtime dependency.

## Development

```bash
uv sync
uv run ruff check .
uv run mypy src
uv run pytest -q
```

Requires Python 3.12. `evidence/environment.txt` records the machine this
was first built and measured on; `evidence/week1-metrics.json` holds the
synthetic gate results quoted above.

## License

MIT. See [LICENSE](LICENSE). Third-party dependencies, their locked
versions, licenses as read from the installed package metadata, and what
each is used for: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
