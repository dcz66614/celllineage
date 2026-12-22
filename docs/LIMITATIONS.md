# Limitations

Known limits of CellLineage as built, stated plainly so findings are not
over-read. Spec anchors: PROJECT_BOOK §3.2 (non-goals), §9.3–§9.4
(motion/swap definitions), §11 (privacy), §12.3 (metric boundary),
§14 (risks). Rule-level detail is in `RULE_CATALOG.md`; input scope is in
`INPUT_SCHEMA.md`.

## Validation is synthetic-only

- Every fixture, benchmark, and metric in this repository is generated
  synthetic data with injected faults of known kinds (500 fixed-seed
  fixtures, seed 20261129). No real microscopy data was used in
  development or validation, and no accuracy on real data is measured or
  claimed (PROJECT_BOOK §12.3).
- The synthetic fault families are the ones the rules were designed for:
  duplicate IDs, wrong parent/division declarations, time gaps, and
  *observable* pairwise ID swaps, plus clean negatives (fast migration,
  normal division, allowed gaps, entering/leaving the field). Real tracker
  failure modes outside these families — merged/split segmentations,
  systematic drift, annotation-convention differences — are not covered
  by the benchmark and may pass silently or be flagged for the wrong
  reason.

## Identity: what coordinates cannot decide

- **Unobservable swaps abstain where they present a candidate.** If two
  similar cells exchange identities in a way that leaves coordinates and
  motion smooth, and there is no appearance feature or ground truth,
  coordinates and IDs alone cannot distinguish a true crossing from an ID
  swap. Where such a case presents as a close encounter (minimum
  inter-track distance at most 0.35× the mean step), an ambiguous residual
  improvement, a meet/approach within one mean step where history is
  insufficient to predict, or a declared division/fusion context
  (siblings sharing a parent, a parent-child pair coexisting at adjacent
  frames, or the two declared parents of a multi-parent child) that
  meets/approaches within one mean step or improves at all below the
  warning gates, it is reported `UNDETERMINED` — an abstention, not a
  pass and not a detection (§9.4/FR-09).
- **Distant pairs with no candidate are silent, by scope.** A pair that
  never meets or approaches (distance above one mean step) and shows no
  swap improvement produces no swap issue, including distant
  insufficient-history pairs (e.g. two parallel tracks 100 units apart
  starting in the same frame). There is no identity candidate to abstain
  on; abstaining on every distant pair would be combinatorial noise.
  That silence asserts nothing about a hypothetical smooth exchange that
  left no encounter, approach, or improvement signature at all — such an
  exchange is unidentifiable from coordinates and is neither detected nor
  individually abstained on.
- **A swap candidate is not proof.** `MOTION.PAIRWISE_ID_SWAP_CANDIDATE`
  (`WARN`, SUSPECTED semantics) says only that the swapped assignment fits
  a constant-velocity model better than the recorded one, by both a
  relative-ratio gate (default `C_swap / C_same <= 0.5`) and an absolute
  margin gate. Genuine sharp turns, division, fusion, and occlusion are
  not modelled and can produce the same signature. Human review against
  the images is required; CellLineage never confirms an identity exchange
  and never rewrites tracks.
- **Coordinates only.** Appearance, masks, and ground truth are not used.
  `area`, `mean_intensity`, and `confidence` columns are carried as
  evidence; they are not identity features and do not influence motion or
  swap verdicts. Two cells that differ only in appearance are
  indistinguishable to this tool.
- **Pairwise only.** Swap checks compare two tracklets at adjacent frames
  `t`/`t+1`; the residual comparison needs at least two historical
  observations each, and a meet/approach without that history abstains as
  `UNDETERMINED` instead. Three-way (or larger) identity rotations and
  swaps across a gap frame are not modelled; at best they surface as
  motion outliers or `UNDETERMINED`. Division/fusion context is recognised
  only from declared `parent_track_id` values — undeclared divisions get
  no context abstention.

## Motion rules: calibration range

- Speed/acceleration findings are **relative** robust-statistic warnings
  (median/MAD within the tracklet, `|z| >= 5` plus materiality gates:
  speed at least 2× or at most ½× the tracklet median, acceleration at
  least 9× the median). There is no default absolute biological speed
  threshold; an absolute limit exists only if you configure one, with
  units, and exceeding it is `WARN`, never `ERROR`.
- The gates were calibrated on the **dev split of the synthetic
  benchmark** (holdout was never used for tuning; see `RULE_CATALOG.md`
  for the measured margins). They are calibrated for pixel-like
  coordinates and the synthetic noise scale. On data with very different
  coordinate units, frame intervals, or motion regimes, the same gates
  may over- or under-flag; the swap margin's absolute fallback floor
  (1.0 coordinate-unit², used when a sequence has too few pair transitions
  to estimate noise) is scale-dependent by nature and may need adjusting
  via `MotionConfig.swap_margin_floor` for non-pixel units.
- A uniformly fast tracklet is not an outlier by design (the score is
  relative to its own median), so a whole-track identity error that keeps
  speed constant will not be caught by `MOTION.OUTLIER`.
- **Short tracklets are `UNASSESSED`, in volume.** A tracklet needs at
  least 5 speed samples (and 5 acceleration samples) before its robust
  score is evaluated; below that, or when the robust scale is zero with
  no fallback, the rule reports one `UNASSESSED` issue per tracklet
  instead of passing silently. On exports with many short tracklets
  (heavy fragmentation, frequent division), expect a large `UNASSESSED`
  count: that is the honest state of the evidence, but it means motion
  coverage on such data is thin. The summary `undetermined_count`
  combines `UNDETERMINED` + `UNASSESSED`, so the summary alone cannot
  tell identity abstentions from short-track abstentions — read the
  issue list, not just the summary counts.
- Duplicate-frame detections are excluded from motion computation (the
  structural rules report the duplicate; motion cannot tell which row is
  correct), so motion evidence around a duplicate is reduced.
- 3D is used only when every observation of a tracklet carries `z`;
  otherwise positions are treated as 2D. Mixed 2D/3D pairs are compared
  in 2D.

## Structural rules: declared semantics only

- Parent/division checks judge **declared** relationships only. Parents
  are never inferred from proximity, so an export without
  `parent_track_id` (including the TrackMate spots-in-tracks preset,
  which has no parent/event column) gets no parent, division, or cycle
  findings — absence of findings there means "not declared", not
  "verified".
- `STRUCT.DIVISION_COUNT` fires only on an explicit `division_complete`
  declaration. Undeclared or partial divisions with a single child are
  not hard errors, by design; conversely, a wrong-but-undeclared division
  will not be caught.
- Fusion (multiple parents) is unsupported in the MVP and reported as
  `UNSUPPORTED_FUSION` / `STRUCT.MULTIPLE_PARENTS`; legitimate fusion
  biology will be flagged for review rather than modelled.
- Time gaps default to `WARN` because entering/leaving the field,
  occlusion, and dropped frames are genuine events. If your pipeline
  guarantees continuity, use `--strict-continuity`; otherwise a real
  identity break hidden inside an allowed gap will only ever be a
  warning.
- `STRUCT.PARENT_TIME_ORDER` requires the parent to end strictly before
  the child starts. Trackers that keep a parent ID alive through division
  (parent continues as one daughter) violate this convention and will be
  flagged; that is a convention mismatch to resolve in export, not
  necessarily a tracking error.

## Format scope

- **CSV only.** UTF-8, comma- or tab-delimited, at most 50 MiB, one
  trajectory table per audit, with generic column mapping plus the
  TrackMate CSV preset. TrackMate XML, GEFF, OME-Zarr, and CTC formats
  are not natively imported in the MVP (PROJECT_BOOK §3.2); export or
  convert to a table first. No new file standard is defined.
- Frame indices must be non-negative integers; timestamp-only exports
  need a frame column added before audit (timestamps are carried and can
  scale motion delta-t, but do not replace frames).
- IDs are normalized to strings (numeric `10.0` → `10`); ID schemes where
  `10` and `10.0` are genuinely different tracks would collide.
- The report embeds minimal evidence witnesses, not the input table;
  reproducing a finding requires the original CSV (the report records its
  SHA-256).

## Performance boundaries

- The pairwise swap check uses **exact candidate pruning**: a pair
  transition is evaluated only if it could classify as `WARN` or
  `UNDETERMINED`. A positive swap margin requires the next-frame
  inter-track distance to be below the sum of the two constant-velocity
  prediction-residual magnitudes (a residual bound, not a distance
  bound — a parallel-lane label exchange far from the other track has
  large residuals and is retained), and a close encounter or approach
  requires the pair to be within the wider approach bound (one mean step
  by default) at `t` or `t + 1`; an x-sorted sweep per frame enumerates
  exactly those candidate pairs. The
  noise-floor quartile is not pruned: `C_same` decomposes into
  per-tracklet residual components, so the quartile is over exactly the
  same multiset of evaluated pair costs as the unpruned check, and
  classifications are identical (pinned by brute-force equivalence
  tests). The worst case is still roughly O(T² · F) for T tracklets
  sharing F frames when residuals/steps are large relative to
  inter-track spacing — then most pairs are genuinely margin-possible
  or close — so dense, long movies with thousands of simultaneous,
  erratically moving tracks remain the first thing that will hurt.
  `--no-swap` disables the pairwise check (structural, gap, and motion
  outlier rules still run) when it is too slow for a given table.
- The 10,000-detection P95 ≤ 5 s target (PROJECT_BOOK §12.2) is
  measured by `scripts/benchmark_audit.py` (warm-up + 20 timed runs,
  nearest-rank P95, full normalize + audit + JSON export) and recorded
  in `evidence/performance/benchmark-10k.txt`. On the target VM
  (2026-12-22) it measured PASS on both scenarios: `typical_lineage`
  (200 tracklets, at most 80 simultaneous) median 0.654 s / P95 0.709 s
  and `stress_dense` (250 simultaneous) median 0.733 s / P95 1.057 s,
  with the same issue counts as the unpruned implementation. These are
  single-machine figures under whatever load the VM had; audit time
  also scales with issue volume, and pathological inputs that flag
  most pairs produce large reports.
- The UI is a single local Streamlit process for one user; it is not a
  multi-user service, and the 50 MB upload cap applies there as well.

## Demo and platform

- The synthetic demo is **fixed**: the same generated cases (duplicate
  error, observable-swap candidate, unobservable-swap `UNDETERMINED`,
  clean division — four sequences in the UI demo, one combined sequence
  in the CLI `demo.csv`) on every load, assembled from the fixed-seed
  generator. It demonstrates outcome kinds; it is not a sample of your
  data and its issue counts mean nothing beyond that.
- Built and measured on Linux x86_64, Python 3.12.3
  (`evidence/environment.txt`). Windows is `WINDOWS_NOT_TESTED`; static
  compatibility is not a Windows measurement. Python is pinned to
  `>=3.12,<3.13`.
- `pandas` and `networkx` are declared dependencies (frozen stack) but
  are not imported by the current code; installing them is presently
  dead weight, recorded in `THIRD_PARTY_NOTICES.md`. `numpy` is
  imported lazily by the swap check only when a sequence has many
  evaluated pair transitions (exact float64 pair sums for the
  noise-floor quartile); small audits never import it, and the rule
  falls back to exact Python enumeration if it is unavailable.

## Privacy boundary, precisely

First-party code opens no network connection, loads no remote resource,
sends no telemetry, and reads no environment variables — verified by
`tests/privacy/test_offline_privacy.py` over all of `src/`, plus the
loopback bind and disabled usage stats in `.streamlit/config.toml`. The
dependency tree nevertheless contains network-capable transitive
libraries of Streamlit (`requests`, `urllib3`, …) that CellLineage never
imports, and the Streamlit server stack itself listens on `127.0.0.1`
for the local UI. The guarantee is about this project's code and
configuration, not about every byte of its dependency tree; if your
environment requires a stronger guarantee, run the CLI (no server) in a
network-isolated environment.
