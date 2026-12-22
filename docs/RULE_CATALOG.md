# Rule catalog

All audit rules implemented by CellLineage, with their default severity,
decision rule, thresholds and honest boundaries. Spec anchors:
PROJECT_BOOK.md sections 9.2-9.5 and FR-03..FR-09;
IMPLEMENTATION_PLAN.md section 4.2 (rule ids and default severities).
Input-column mapping is documented in `INPUT_SCHEMA.md`; product-level
limitations are in `LIMITATIONS.md`.

## Severity and evidence conventions

| Severity | Meaning |
|---|---|
| `ERROR` | A hard structural invariant is violated. Deterministic: the same input always produces it. |
| `WARN` | A soft finding that needs human review (motion outlier, suspected ID-swap candidate, excessive time gap). Never a proof of a biological event or an identity exchange. |
| `UNDETERMINED` | Abstention: the available coordinate evidence cannot decide (pairwise identity at a close encounter, an insufficient-history approach, or a division/fusion-context encounter). Not a pass and not a finding. |
| `UNASSESSED` | Abstention: the rule could not be evaluated (too few motion samples, or a zero robust scale with no fallback). Not a pass. |
| `INFO` | Downgraded finding the user explicitly configured as acceptable (external parents). |

Every issue carries the minimal evidence witness of PROJECT_BOOK
section 9.5: `rule_id`, `sequence_id`, `track_ids`, `frame_range`, and an
`evidence` object with `source_rows` (1-based input lines, header = 1),
`observed`, `threshold` and rule-specific values, plus a human-readable
`explanation` and non-empty `limitations`. Reports never embed the whole
input table. Issue ordering is deterministic, so the same input and
configuration produce the same issue list.

Configuration is `AuditConfig` (see `core/types.py`); motion-only
thresholds that have no `AuditConfig` field yet live in `MotionConfig`
(see `core/rules_motion.py`) and are listed with the motion rules below.

## Input validation rules (`VALIDATION.*`, from normalization)

Row-level data problems do not abort the audit. The offending row becomes
an `ERROR` issue citing its source row and is excluded from detections,
except duplicate node keys, which are reported and kept so the structural
rules can still see them. Like every other issue, a `VALIDATION.*` issue
carries `evidence.observed` (the raw cell value, or the duplicate count),
`evidence.threshold` (what was required) and non-empty `limitations`.

| Rule id | Fires when |
|---|---|
| `VALIDATION.MISSING_TRACK_ID` | Required `track_id` cell is empty or missing. |
| `VALIDATION.ILLEGAL_FRAME` | `frame` is not a non-negative integer. |
| `VALIDATION.NON_FINITE_COORDINATE` | `x` or `y` is empty, non-numeric or non-finite. |
| `VALIDATION.INVALID_OPTIONAL_VALUE` | A mapped optional field (`z`, `timestamp`, `confidence`, `area`, `mean_intensity`) is non-numeric or non-finite; it is treated as absent. |
| `VALIDATION.DUPLICATE_NODE_KEY` | The same `(sequence_id, frame, track_id)` appears more than once; all rows are kept. |

A missing parent is never guessed from spatial proximity, and an unmapped
optional column stays absent (PROJECT_BOOK section 9.1).

## Structural and time rules (`STRUCT.*`, `TIME.*`)

Hard invariants of the parent-child lineage graph (section 9.2). A
tracklet is one `track_id` within one sequence; a parent-child edge comes
only from an explicitly declared `parent_track_id`.

| Rule id | Default severity | Decision rule |
|---|---|---|
| `STRUCT.DUPLICATE_NODE` | ERROR | The same `(sequence_id, frame, track_id)` node key appears more than once (sequence viewpoint). |
| `STRUCT.DUPLICATE_TRACK_FRAME` | ERROR | One tracklet has more than one detection in the same frame (tracklet viewpoint). A duplicate injection therefore yields both duplicate rule ids; they describe the same violation. |
| `STRUCT.INCONSISTENT_PARENT` | ERROR | One tracklet declares more than one distinct parent value across its rows. |
| `STRUCT.PARENT_NOT_FOUND` | ERROR, or INFO when `allow_external_parents` is set | A declared parent `track_id` does not exist in the same sequence. Downgrade only when the user declares that parents may live outside the exported table. |
| `STRUCT.PARENT_TIME_ORDER` | ERROR | `parent.end_frame >= child.start_frame`: the parent must end strictly before the child starts. A lineage cycle necessarily also violates this on its closing edge, and both issues are reported. |
| `STRUCT.MULTIPLE_PARENTS` | ERROR | A child declares more than one parent. Fusion is not supported in the MVP; the issue explanation and evidence mark it `UNSUPPORTED_FUSION` and no edge is silently dropped. A multiple-parents child also yields `STRUCT.INCONSISTENT_PARENT`. |
| `STRUCT.LINEAGE_CYCLE` | ERROR | The parent-child graph contains a directed cycle (including a self-parent). |
| `STRUCT.DIVISION_COUNT` | ERROR | Only an explicit `division_complete` declaration requires exactly two children. `division_partial` allows one or two; an undeclared division is never reported, so a single child is not a hard error unless completeness was declared. Children are counted from declared parent references. |
| `TIME.GAP_EXCEEDED` | WARN, ERROR when `strict_continuity` is set | Adjacent observations of one tracklet differ by more than `max_gap_frames + 1` frames (default `max_gap_frames = 2`, i.e. more than 2 missing frames). Entering/leaving the field of view, occlusion and dropped frames can be genuine, so a gap is not a hard error by default. |
| `TIME.TIMESTAMP_REVERSAL` | ERROR on a decrease, WARN on a repeat | FR-05 time order: within one tracklet the `timestamp` must strictly increase with `frame`. Successive timestamped observations are compared in frame order; a decrease (`timestamp_delta < 0`) is an ERROR, an equal timestamp on two distinct frames (repeated time) is a WARN, since a coarse timestamp resolution can stamp two frames alike. Rows without a timestamp are skipped and never imputed, so a tracklet with no timestamps is not reported. Duplicate detections in one frame are represented by their earliest source row only — the duplicate rules already report that violation. Evidence carries both frames, both timestamps, the delta and both source rows. A clock reset, a descending sort, or merged exports with different time origins look the same to this rule. |

Relevant configuration: `max_gap_frames`, `strict_continuity`,
`allow_external_parents`. The synthetic benchmark's `time_gap` class is
the section 12.1 time-discontinuity class: it contains gap fixtures
(`internal_gap`, `gap_after_division`) and `timestamp_reversal` fixtures,
scored together as one of the four injected classes.

## Motion rules (`MOTION.*`)

Motion conclusions are relative and assumption-bound (sections 9.3-9.4,
FR-08/FR-09, acceptance A12). There is no default absolute biological
speed threshold, and a motion WARN never proves a biological event or an
identity exchange. Coordinates are 2D, or 3D when every observation of a
tracklet carries `z`. Frames with duplicate detections for the same
tracklet are excluded from motion computation (the structural rules report
the duplicate; motion cannot tell which row is correct).

Delta-t basis, in precedence order, recorded as `dt_source` in the
evidence: (1) `frame_interval` (config, else normalized) scales frame
differences; (2) a configured absolute speed limit with
`time_unit == "frame"` uses raw frame differences; (3) if every detection
in the sequence carries a timestamp, timestamp differences are used;
(4) raw frame differences.

### `MOTION.OUTLIER` — WARN / UNASSESSED

For consecutive observations `p_{i-1}, p_i` of one tracklet:

```text
v_i = ||p_i - p_{i-1}||_2 / dt_i
a_i = ||v_i_vec - v_{i-1}_vec||_2 / ((dt_i + dt_{i-1}) / 2)
```

where `v_i_vec` is the velocity vector of segment `i`. Within each
tracklet, speed and acceleration each get a median/MAD robust score
`z = 0.6745 * (value - median) / MAD`. A segment is flagged WARN only
when the deviation is both statistically unusual and material:

| Gate | Default | Source |
|---|---|---|
| Robust score | `|z| >= 5` | `AuditConfig.robust_z_threshold` |
| Speed materiality | speed at least 2x above, or at most 1/2 of, the tracklet median speed | `MotionConfig.speed_ratio_gate` |
| Acceleration materiality | acceleration at least 9x the tracklet median acceleration | `MotionConfig.accel_ratio_gate` |
| Absolute speed | only when the user sets a limit, in `coordinate_unit` per declared time unit; exceeding it is WARN, never ERROR | `AuditConfig.absolute_speed_limit` (default: none) |
| Minimum samples | 5 speed / 5 acceleration samples per tracklet, else UNASSESSED | `MotionConfig.min_samples` |

Why the materiality gates: the robust z alone mis-fires on near-constant
tracks whose MAD is tiny. Calibrated on the dev split of the synthetic
benchmark only (fixture id % 5 != 0; holdout was never used for tuning):
z >= 5 alone flagged 9/114 clean fixtures on speed and 9/114 on
acceleration, while the joint gate flagged 0/114 clean fixtures and still
caught 63/63 observable-swap fixtures. The dev clean acceleration-ratio
maximum was 6.12 against an observable-swap minimum of 13.40, so the 9x
gate sits inside the measured margin; the 2x speed gate is a plain
doubling/halving materiality bound. A uniformly fast tracklet (fast
migration, multi-scale speeds) is therefore not an outlier.

Abstention: a series with fewer than `min_samples` samples, or with
MAD = 0 and no usable fallback scale, is reported once per tracklet as
`UNASSESSED` with the reason (`too_few_samples` or `zero_scale`). The
fallback scale is the mean absolute deviation from the median; it is zero
only when every value is identical. A speed series with a configured
absolute limit counts as assessed even if the robust score is not
computable. Contiguous flagged segments, and overlapping speed /
acceleration flags on one tracklet, are grouped into a single issue whose
evidence lists each metric's value, median, MAD, scale kind, robust z and
ratio to median.

Honest boundary: the score is relative to the tracklet's own median/MAD.
A genuine rapid movement, a segmentation jump and an identity error can
produce the same signature; appearance and ground truth are not used.

### `MOTION.PAIRWISE_ID_SWAP_CANDIDATE` — WARN / UNDETERMINED

For two tracklets of one sequence that are both observed at adjacent
frames `t` and `t + 1` and each have at least one earlier observation (at
least two historical observations up to `t`), constant-velocity
predictions `p_hat = p_t + (dt_next / dt_hist) * (p_t - p_prev)` give:

```text
C_same = ||p_hat_A - p_A,t+1||^2 + ||p_hat_B - p_B,t+1||^2
C_swap = ||p_hat_A - p_B,t+1||^2 + ||p_hat_B - p_A,t+1||^2
```

WARN has SUSPECTED semantics and requires both gates:

| Gate | Default | Source |
|---|---|---|
| Relative improvement | `improvement_ratio = C_swap / C_same <= 0.5` | `AuditConfig.swap_improvement_ratio` |
| Absolute margin | `C_same - C_swap >= max(swap_min_margin, noise_floor)` | `AuditConfig.swap_min_margin` (default 0) and the noise floor below |
| Noise floor | 30x the lower quartile of `C_same` over the sequence's evaluated pair transitions, when at least 8 such transitions exist; otherwise an absolute floor of 1.0 coordinate_unit^2 (also used when the quartile is zero, i.e. noiseless input) | `MotionConfig.swap_noise_factor`, `swap_min_transitions_for_noise`, `swap_margin_floor` |
| Enable switch | candidates on | `AuditConfig.enable_swap_candidates` |

The noise floor is the "synthetic noise estimate" term of section 9.4: it
scales with the sequence's typical same-assignment prediction residual,
so the margin gate is not a fixed pixel threshold. The absolute fallback
floor is scale-dependent by nature; raise or lower
`MotionConfig.swap_margin_floor` when coordinates are not in pixel-like
units and sequences are too short to estimate noise.

Measured margins behind these defaults: observable swaps have
`C_same >= 10.05` and `C_swap <= 0.23` (margin at least about 9.8), while
unobservable swaps improve by at most 0.26; on the dev split the adaptive
floor lands near 0.8-1.8, inside the gap on both sides. The
`improvement_ratio` definition matches the section 13 example
(21.4 / 148.2 = 0.145).

A WARN says only that the swapped assignment is more consistent with
constant-velocity motion than the recorded one. The explanation states
explicitly that it does not prove an identity exchange, and the
limitations record that the assessment is coordinate-only, with no
appearance or ground-truth information, and that division, fusion,
occlusion and genuine sharp turns are not modelled.

`UNDETERMINED` abstention, grouped per contiguous run of transitions for
a pair, is emitted when identity cannot be resolved from coordinates
(section 9.4 / FR-09):

- close encounter: the minimum inter-track distance at `t` or `t + 1` is
  at most `MotionConfig.encounter_distance_ratio` (default 0.35) times
  the pair's mean step length (dev clean close crossings measure at
  least about 0.55; unobservable swaps at most about 0.13), or
- ambiguous improvement: the swapped assignment improves
  (`C_swap / C_same <= 0.5`) but by less than the margin gate, or
- insufficient-history approach: the pair lacks the earlier observation
  needed to predict *and* meets/approaches, i.e. the minimum inter-track
  distance is at most `MotionConfig.approach_distance_ratio` (default
  1.0, one mean step) times the mean step length, or
- division/fusion context: the pair is declared siblings (shared
  `parent_track_id`), a parent-child pair coexisting at adjacent frames,
  or the two declared parents of one multi-parent (unsupported-fusion)
  child, *and* either they meet/approach within the approach gate, or the
  swapped assignment improves at all (positive margin, ratio below 1)
  without clearing the WARN gates. Division and fusion are not modelled
  by the constant-velocity comparison, so weaker evidence abstains here;
  the evidence records `lineage_context` and reason
  `division_or_fusion_context`. Context comes only from declared parents;
  nothing is inferred from proximity.

Distant pairs that never meet/approach and show no swap improvement
produce no issue, including distant insufficient-history pairs: there is
no identity candidate to abstain on, and that silence asserts nothing
about a signature-free smooth exchange. An abstention adjacent to a WARN
for the same pair is suppressed, since the encounter is already flagged.
A clean close crossing with no lineage context, where `C_swap >> C_same`
and the encounter ratio is above the gate, produces no issue at all.

Implementation note (performance only, no semantic change): pair
transitions are pruned before evaluation only when they provably cannot
classify. With prediction residuals `r_A`, `r_B` and next-frame
separation `d`, `C_swap - C_same = 2||d||² + 2 d·(r_A - r_B)`, so a
positive margin — required for WARN and for ambiguous-improvement and
division/fusion-context-improvement abstention — needs
`||d|| < ||r_A|| + ||r_B||`; this residual bound retains far-apart
parallel-lane exchanges, whose residuals are about the lane separation.
Close encounters and approaches are bounded by the wider approach gate
(`max(encounter, approach)` ratios) at `t` or `t + 1`. An x-sorted sweep per frame enumerates the pairs
satisfying either bound and evaluates them with the formulas above. The
noise floor is computed over all evaluated pair transitions exactly as
defined (`C_same` is the sum of the two per-tracklet residual costs, so
the quartile sample is unchanged; large pair counts use NumPy float64
pair sums, the same IEEE addition). Brute-force equivalence tests pin
the pruned and unpruned issue sets to identical evidence.

Honest boundary (section 9.4): if two cells look identical, the
post-swap coordinates and motion stay smooth, and there is no appearance
feature or ground truth, coordinates and IDs alone cannot distinguish a
true crossing from an ID exchange. Where such a case presents as one of
the abstention candidates above it must abstain as `UNDETERMINED` and is
never counted as a detection; a pair with no encounter, approach, or
improvement signature produces no swap issue, which is scoped silence,
not a ruling-out.

## Synthetic benchmark numbers for the motion rules

Measured by `tests/property/test_motion_oracle.py` running only the
motion rules with default configuration over the 500 fixed-seed synthetic
fixtures, scored by the independent oracle (`score_predictions`).
Thresholds were calibrated on dev and frozen before holdout was read;
holdout is report-only.

| Split | Fixtures | Swap class P / R / F1 | Clean false-positive rate | Unobservable abstention |
|---|---:|---|---|---|
| dev (id % 5 != 0) | 400 | 1.0000 / 1.0000 / 1.0000 (tp 63, fp 0, fn 0) | 0/114 = 0.0000 | 43/43 = 1.0000 |
| holdout (id % 5 == 0) | 100 | 1.0000 / 1.0000 / 1.0000 (tp 17, fp 0, fn 0) | 0/26 = 0.0000 | 7/7 = 1.0000 |

These numbers describe the project's own synthetic fault model only
(PROJECT_BOOK section 12.3). They are not a detection accuracy on real
microscopy data and do not claim that all real ID switches are
identifiable; the unobservable family above is precisely the part that
must abstain. The four-class macro-F1 gate (A2) is evaluated on the full
audit (structural + time + motion) by the independent gate task, not by
the motion rules alone.
