"""Motion outlier and pairwise ID-swap candidate rules (P061-T005).

Spec anchors: PROJECT_BOOK.md section 9.3 (motion anomaly), section 9.4
(pairwise ID-switch candidate and its unidentifiability boundary), FR-08,
FR-09, and the rule-id / severity table in IMPLEMENTATION_PLAN.md
section 4.2.  Acceptance anchors: A2/A3/A5/A12 in ``handoff/SPEC_FREEZE.md``.

Entry point for T006 orchestration::

    run_motion_rules(normalized, config=None, motion_config=None) -> list[Issue]

``normalized`` is a :class:`~celllineage.core.types.NormalizedSequenceSet`.
``config`` is an :class:`~celllineage.core.types.AuditConfig` (defaults when
omitted); the fields used here are ``absolute_speed_limit``,
``coordinate_unit``, ``time_unit``, ``frame_interval``,
``robust_z_threshold``, ``swap_improvement_ratio``, ``swap_min_margin`` and
``enable_swap_candidates``.  ``motion_config`` is the optional
:class:`MotionConfig` defined in this module for the thresholds that have no
``AuditConfig`` field yet; T006 wiring only has to pass it through (or fold
its fields into ``AuditConfig`` later -- the defaults below are the frozen
behaviour either way).

MOTION.OUTLIER (section 9.3, FR-08)
-----------------------------------
For consecutive observations ``p_{i-1}, p_i`` of one tracklet (2D, or 3D when
every observation of the tracklet carries ``z``)::

    v_i = ||p_i - p_{i-1}||_2 / dt_i
    a_i = ||v_i_vec - v_{i-1}_vec||_2 / ((dt_i + dt_{i-1}) / 2)

where ``v_i_vec`` is the velocity *vector* of segment ``i``.  Within each
tracklet, speed and acceleration each get a median/MAD robust score
``z = 0.6745 * (value - median) / MAD``.  A segment is flagged WARN only
when the deviation is both statistically unusual
(``|z| >= robust_z_threshold``, default 5) and material: speed at least
``speed_ratio_gate`` (default 2x) above or below the tracklet median speed,
acceleration at least ``accel_ratio_gate`` (default 9x) the median
acceleration.  The materiality gate exists because the robust z alone
mis-fires on near-constant tracks whose MAD is tiny: on the dev split of
the synthetic benchmark (fixture id % 5 != 0; holdout was never used for
calibration) z >= 5 alone flagged 9/114 clean fixtures on speed and 9/114
on acceleration, while the joint gate flagged 0/114 clean and still caught
63/63 observable-swap fixtures (dev clean acceleration ratio max 6.12 vs
observable-swap min 13.40, so the 9x gate sits inside the measured margin;
a uniformly fast tracklet is therefore not an outlier -- there is no
default absolute biological speed threshold).

An absolute speed judgement is made only when the user configures
``absolute_speed_limit`` (in ``coordinate_unit`` per declared time unit);
exceeding it is WARN, never ERROR.  When a series has fewer than
``min_samples`` samples, or its MAD is zero with no usable fallback scale
(mean absolute deviation from the median is the fallback; it is zero only
when every value is identical), that series is reported once per tracklet
as UNASSESSED instead of being silently passed.  A speed series with a
configured absolute limit counts as assessed even if the robust score is
not computable.

Delta-t basis, in precedence order: (1) ``frame_interval`` (config, else
normalized) scales frame differences; (2) a configured absolute limit with
``time_unit == "frame"`` uses raw frame differences; (3) if every detection
in the sequence carries a timestamp, timestamp differences are used;
(4) raw frame differences.  The basis is recorded in the evidence
(``dt_source``) so a speed value can always be re-derived.  Frames with
duplicate detections for the same tracklet are excluded from motion
computation (the structural rules report the duplicate; motion cannot tell
which row is correct).

MOTION.PAIRWISE_ID_SWAP_CANDIDATE (section 9.4, FR-09)
-------------------------------------------------------
For two tracklets of one sequence that are both observed at adjacent frames
``t`` and ``t + 1`` and each have at least one earlier observation (so at
least two historical observations up to ``t``), constant-velocity
predictions ``p_hat = p_t + (dt_next / dt_hist) * (p_t - p_prev)`` give::

    C_same = ||p_hat_A - p_A,t+1||^2 + ||p_hat_B - p_B,t+1||^2
    C_swap = ||p_hat_A - p_B,t+1||^2 + ||p_hat_B - p_A,t+1||^2

WARN (SUSPECTED semantics) requires both gates: relative improvement
``improvement_ratio = C_swap / C_same <= swap_improvement_ratio`` (default
0.5, matching the section 13 example where 21.4 / 148.2 = 0.145) and
absolute margin ``C_same - C_swap >= max(swap_min_margin, noise_floor)``.
The noise floor is the section 9.4 "synthetic noise estimate" term: with
at least ``swap_min_transitions_for_noise`` evaluated transitions in the
sequence it is ``swap_noise_factor`` (default 30) times the lower quartile
of ``C_same`` over those transitions (typical same-assignment prediction
residual cost); with too few transitions, or a zero quartile (noiseless
input), it falls back to the absolute ``swap_margin_floor`` (default 1.0
coordinate_unit^2).  Measured margins behind these defaults: observable
swaps have ``C_same`` >= 10.05 and ``C_swap`` <= 0.23 (margin >= ~9.8),
unobservable swaps improve by at most 0.26, and on dev the adaptive floor
lands near 0.8-1.8 -- inside the gap on both sides.  A WARN says only that
the swapped assignment is more consistent with constant-velocity motion;
it does not prove an identity exchange (no appearance or ground-truth
information is used).

UNDETERMINED (abstention) is emitted, grouped per contiguous run of
transitions for a pair, when identity cannot be resolved from coordinates
(section 9.4 / FR-09: insufficient observations, or an unmodelled
encounter/division/fusion event):

- close encounter: minimum inter-track distance at ``t`` or ``t + 1`` at
  most ``encounter_distance_ratio`` (default 0.35) times the mean step
  length -- dev close-crossing-clean encounters measure >= ~0.55 while
  unobservable swaps measure <= ~0.13;
- ambiguous improvement: the swapped assignment improves but below the
  WARN margin/ratio gates;
- insufficient-history approach: the pair lacks the history needed to
  predict *and* the tracklets meet or approach, i.e. the minimum
  inter-track distance is at most ``approach_distance_ratio`` (default
  1.0, one mean step -- within a single frame's displacement the two
  identities could interchange) times the mean step length;
- division/fusion context: the pair is declared siblings (shared parent),
  a parent-child pair coexisting at adjacent frames, or the two declared
  parents of one multi-parent (unsupported-fusion) child, *and* either
  they meet/approach within the same approach gate, or the swapped
  assignment improves at all (positive margin, improvement ratio below 1)
  without clearing the WARN gates, or history is insufficient within the
  approach gate.  Division and fusion are not modelled by the
  constant-velocity comparison, so weaker evidence abstains here than for
  an unrelated pair.

Distant pairs with no encounter, no approach and no swap improvement
produce no issue, including distant insufficient-history pairs: there is
no identity candidate to abstain on, and abstaining on every distant pair
would be combinatorial noise, not evidence.  That silence is scoped: it
asserts nothing about a hypothetical smooth exchange that left no
encounter/approach/improvement signature at all.  This is what makes
unobservable smooth swaps abstain (A5) instead of being confirmed or
silently passed, while a clean close crossing (``C_swap >> C_same``,
encounter ratio above the gate, no lineage context) produces no issue.

Exact candidate pruning (performance, no semantic change)
----------------------------------------------------------
The naive form evaluates every pair at every common frame, O(T^2 * F).
The implementation instead builds one transition entry per tracklet per
adjacent frame pair (O(N)), then enumerates only candidate pairs that
could possibly classify as WARN or UNDETERMINED, using two necessary
conditions.  Write ``r_A = p_hat_A - p_A,t+1`` for the prediction
residual, ``s_A = ||r_A||^2``, and ``d = p_A,t+1 - p_B,t+1``.  Algebra
gives ``C_swap - C_same = 2 * ||d||^2 + 2 * d . (r_A - r_B)``, hence
``C_same - C_swap <= -2 * ||d|| * (||d|| - ||r_A|| - ||r_B||)``: a
positive margin (required for WARN, whose margin threshold is always
positive, and for ambiguous-improvement and division/fusion-context
improvement UNDETERMINED) is impossible
unless ``||d|| < ||r_A|| + ||r_B||``.  This is a residual bound, not a
distance bound: a parallel-lane swap far from the other track has
residuals of about the lane separation on both tracks, so it is
retained.  A close encounter or an approach (insufficient-history or
division/fusion-context) requires
``min(dist_t, dist_t+1) <= gate_ratio * mean_step`` with
``gate_ratio = max(encounter_ratio, approach_ratio)``, i.e. the pair
is within ``a_A + a_B`` at ``t`` or ``t + 1`` for
``a = gate_ratio * step / 2``.  So with per-track radius
``c = max(a, ||r||)`` (plus a 1e-9 relative slack for floating-point
rounding), every classifiable pair is within ``c_A + c_B`` in x at ``t``
or at ``t + 1``; an x-sorted sweep per frame enumerates exactly those
pairs, and each candidate is then evaluated with the original formulas.
Pairs that are neither close nor margin-possible classify as no issue
and are omitted; omitting them cannot change run grouping, which keys
on frame adjacency of the classified transitions.

The noise floor is *not* pruned: ``C_same = s_A + s_B`` decomposes per
tracklet, so the lower quartile is taken over exactly the same multiset
of evaluated pair-transition costs as the naive form (enumerated in
Python for small inputs, or as float64 pair sums with NumPy -- the same
IEEE addition -- when the pair count is large).  The threshold, and
therefore every classification, is identical.  Worst case remains
quadratic in simultaneous tracklets when residuals/steps are large
relative to inter-track spacing (then most pairs are genuinely
margin-possible or close); the common case of small residuals in a
spread field is near-linear in detections.

Every issue carries the section 9.5 minimal witness: ``track_ids``,
``frame_range``, and ``evidence`` with ``source_rows``, ``observed``,
``threshold`` and rule-specific values (costs, improvement ratio, frame,
medians, gates); ``explanation`` and non-empty ``limitations`` are always
set.  ``issue_id`` is deterministic and the returned list is sorted by
``(sequence_id, rule_id, track_ids, frame_range, issue_id)``.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from celllineage.core.types import (
    AuditConfig,
    Detection,
    Issue,
    NormalizedSequenceSet,
    Severity,
)

__all__ = [
    "MOTION_RULE_IDS",
    "RULE_MOTION_OUTLIER",
    "RULE_PAIRWISE_ID_SWAP_CANDIDATE",
    "MotionConfig",
    "run_motion_rules",
]

RULE_MOTION_OUTLIER = "MOTION.OUTLIER"
RULE_PAIRWISE_ID_SWAP_CANDIDATE = "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"

MOTION_RULE_IDS: tuple[str, ...] = (
    RULE_MOTION_OUTLIER,
    RULE_PAIRWISE_ID_SWAP_CANDIDATE,
)

_ROBUST_Z_COEFFICIENT = 0.6745

_COORDINATE_ONLY_LIMITATION = (
    "Coordinate-only assessment: no appearance, intensity, area or "
    "ground-truth information is used."
)


@dataclass(frozen=True)
class MotionConfig:
    """Thresholds with no ``AuditConfig`` field yet (T006 pass-through).

    - ``min_samples``: minimum speed/acceleration samples in a tracklet
      before its robust score is assessed (below this: UNASSESSED).
    - ``speed_ratio_gate`` / ``accel_ratio_gate``: materiality gates -- a
      flagged speed must be at least this factor above/below the tracklet
      median speed; a flagged acceleration at least this factor above the
      median acceleration.  See the module docstring for the dev-split
      calibration behind the defaults.
    - ``swap_noise_factor``: multiplier on the lower quartile of
      same-assignment costs that forms the adaptive swap margin floor.
    - ``swap_margin_floor``: absolute margin floor (coordinate_unit^2)
      used when too few transitions exist to estimate noise, or the
      estimate is zero (noiseless input).  Scale-dependent by nature;
      raise/lower it when coordinates are not in pixel-like units and
      sequences are short.
    - ``swap_min_transitions_for_noise``: evaluated pair transitions in a
      sequence required before the adaptive floor replaces the absolute
      one.
    - ``encounter_distance_ratio``: close-encounter gate for UNDETERMINED
      abstention, as a multiple of the pair's mean step length.
    - ``approach_distance_ratio``: wider meet/approach gate, same units,
      applied only where the constant-velocity comparison is not
      applicable: insufficient-history pairs and division/fusion-context
      pairs (siblings, parent-child, fusion co-parents).  The default
      1.0 is one mean step: at that separation the identities could
      interchange within a single frame's displacement.  Values below
      ``encounter_distance_ratio`` do not narrow the close-encounter
      gate; the effective approach gate is the maximum of the two.
    """

    min_samples: int = 5
    speed_ratio_gate: float = 2.0
    accel_ratio_gate: float = 9.0
    swap_noise_factor: float = 30.0
    swap_margin_floor: float = 1.0
    swap_min_transitions_for_noise: int = 8
    encounter_distance_ratio: float = 0.35
    approach_distance_ratio: float = 1.0

    def __post_init__(self) -> None:
        if self.min_samples < 2:
            raise ValueError("min_samples must be at least 2")
        for name in (
            "speed_ratio_gate",
            "accel_ratio_gate",
            "swap_noise_factor",
            "swap_margin_floor",
            "encounter_distance_ratio",
            "approach_distance_ratio",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        if self.swap_min_transitions_for_noise < 1:
            raise ValueError("swap_min_transitions_for_noise must be at least 1")


def _validate_audit_config(config: AuditConfig) -> None:
    if not math.isfinite(config.robust_z_threshold) or config.robust_z_threshold <= 0:
        raise ValueError("robust_z_threshold must be a positive finite number")
    if not math.isfinite(config.swap_improvement_ratio) or not (
        0 < config.swap_improvement_ratio <= 1
    ):
        raise ValueError(
            "swap_improvement_ratio is the maximum allowed C_swap / C_same "
            "and must lie in (0, 1]"
        )
    if not math.isfinite(config.swap_min_margin) or config.swap_min_margin < 0:
        raise ValueError("swap_min_margin must be a non-negative finite number")
    if config.absolute_speed_limit is not None and (
        not math.isfinite(config.absolute_speed_limit) or config.absolute_speed_limit <= 0
    ):
        raise ValueError("absolute_speed_limit must be a positive finite number when set")
    if config.frame_interval is not None and (
        not math.isfinite(config.frame_interval) or config.frame_interval <= 0
    ):
        raise ValueError("frame_interval must be a positive finite number when set")


def _track_sort_key(track_id: str) -> tuple[int, str]:
    try:
        return (int(track_id), track_id)
    except ValueError:
        return (10**9, track_id)


@dataclass(frozen=True)
class _Point:
    frame: int
    position: tuple[float, ...]
    source_row: int
    time: float


@dataclass(frozen=True)
class _TrackSeries:
    sequence_id: str
    track_id: str
    points: tuple[_Point, ...]  # frame-sorted, duplicate frames excluded
    dimensions: int
    excluded_duplicate_frames: int
    by_frame: dict[int, _Point]
    frame_index: dict[int, int]
    # Declared parents (all distinct declarations; >1 is the unsupported
    # fusion case).  Used only to recognise division/fusion context for
    # UNDETERMINED abstention (section 9.4); parents are never inferred.
    parent_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _TimeBasis:
    source: str  # "frame_interval" | "timestamp" | "frame"
    interval: float  # multiplier for frame differences (unused for timestamp)
    unit: str


def _time_basis(
    normalized: NormalizedSequenceSet,
    config: AuditConfig,
    sequence_detections: list[Detection],
) -> _TimeBasis:
    interval = config.frame_interval if config.frame_interval is not None else (
        normalized.frame_interval
    )
    if interval is not None:
        return _TimeBasis("frame_interval", interval, config.time_unit)
    if config.absolute_speed_limit is not None and config.time_unit == "frame":
        return _TimeBasis("frame", 1.0, "frame")
    if sequence_detections and all(d.timestamp is not None for d in sequence_detections):
        unit = config.time_unit if config.time_unit != "frame" else "timestamp unit"
        return _TimeBasis("timestamp", 1.0, unit)
    return _TimeBasis("frame", 1.0, "frame")


def _build_series(
    normalized: NormalizedSequenceSet, config: AuditConfig
) -> tuple[dict[str, list[_TrackSeries]], dict[str, _TimeBasis]]:
    """Group detections into per-sequence tracklet series.

    Uses ``normalized.tracklets`` when present (the normalize_table output)
    and falls back to grouping ``normalized.detections`` for hand-built
    inputs.  Frames carrying duplicate detections for one tracklet are
    excluded: which row is correct is unknowable here.
    """
    grouped: dict[tuple[str, str], list[Detection]] = defaultdict(list)
    declared_parents: dict[tuple[str, str], set[str]] = defaultdict(set)
    if normalized.tracklets:
        for tracklet in normalized.tracklets:
            key = (tracklet.sequence_id, tracklet.track_id)
            grouped[key].extend(tracklet.detections)
            declared_parents[key].update(tracklet.parent_track_ids)
            if tracklet.parent_track_id is not None:
                declared_parents[key].add(tracklet.parent_track_id)
    else:
        for detection in normalized.detections:
            grouped[(detection.sequence_id, detection.track_id)].append(detection)
    for (sequence_id, track_id), detections in grouped.items():
        for detection in detections:
            if detection.parent_track_id is not None:
                declared_parents[(sequence_id, track_id)].add(
                    detection.parent_track_id
                )

    by_sequence_detections: dict[str, list[Detection]] = defaultdict(list)
    for (sequence_id, _track_id), detections in grouped.items():
        by_sequence_detections[sequence_id].extend(detections)
    bases = {
        sequence_id: _time_basis(normalized, config, detections)
        for sequence_id, detections in by_sequence_detections.items()
    }

    series_by_sequence: dict[str, list[_TrackSeries]] = defaultdict(list)
    for (sequence_id, track_id), detections in grouped.items():
        basis = bases[sequence_id]
        frames: dict[int, list[Detection]] = defaultdict(list)
        for detection in detections:
            frames[detection.frame].append(detection)
        kept = [group[0] for _frame, group in sorted(frames.items()) if len(group) == 1]
        excluded = sum(1 for group in frames.values() if len(group) > 1)
        use_z = bool(kept) and all(d.z is not None for d in kept)
        points = tuple(
            _Point(
                frame=d.frame,
                position=(d.x, d.y, d.z) if use_z and d.z is not None else (d.x, d.y),
                source_row=d.source_row,
                time=(
                    d.timestamp
                    if basis.source == "timestamp" and d.timestamp is not None
                    else d.frame * basis.interval
                ),
            )
            for d in kept
        )
        series_by_sequence[sequence_id].append(
            _TrackSeries(
                sequence_id=sequence_id,
                track_id=track_id,
                points=points,
                dimensions=3 if use_z else 2,
                excluded_duplicate_frames=excluded,
                by_frame={point.frame: point for point in points},
                frame_index={point.frame: i for i, point in enumerate(points)},
                parent_ids=frozenset(
                    declared_parents.get((sequence_id, track_id), ())
                ),
            )
        )
    for sequence_id in series_by_sequence:
        series_by_sequence[sequence_id].sort(key=lambda s: _track_sort_key(s.track_id))
    return dict(series_by_sequence), bases


def _dist(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))


def _dist2(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b, strict=True))


@dataclass(frozen=True)
class _RobustStats:
    median: float
    mad: float
    scale: float
    scale_kind: str  # "mad" | "mean_absolute_deviation_fallback"
    z_scores: tuple[float, ...]


def _robust_stats(values: list[float]) -> _RobustStats | None:
    """Median/MAD robust scores; ``None`` when no usable scale exists.

    MAD = 0 falls back to the mean absolute deviation from the median,
    which is zero only when every value is identical -- then there is no
    fallback and the caller reports UNASSESSED (section 9.3).
    """
    median = statistics.median(values)
    deviations = [abs(value - median) for value in values]
    mad = statistics.median(deviations)
    if mad > 0:
        scale, kind = mad, "mad"
    else:
        mean_deviation = statistics.fmean(deviations)
        if mean_deviation <= 0:
            return None
        scale, kind = mean_deviation, "mean_absolute_deviation_fallback"
    return _RobustStats(
        median=median,
        mad=mad,
        scale=scale,
        scale_kind=kind,
        z_scores=tuple(
            _ROBUST_Z_COEFFICIENT * (value - median) / scale for value in values
        ),
    )


@dataclass(frozen=True)
class _FlaggedMetric:
    metric: str  # "speed" | "acceleration"
    frame_range: tuple[int, int]
    source_rows: tuple[int, ...]
    evidence: dict[str, Any]


def _motion_outlier_issues(
    series: _TrackSeries,
    basis: _TimeBasis,
    coordinate_unit: str,
    config: AuditConfig,
    motion: MotionConfig,
) -> list[Issue]:
    points = series.points
    segments: list[tuple[_Point, _Point, float, tuple[float, ...]]] = []
    for prev, curr in zip(points, points[1:], strict=False):
        dt = curr.time - prev.time
        if dt <= 0:
            continue
        velocity = tuple(
            (c - p) / dt for p, c in zip(prev.position, curr.position, strict=True)
        )
        segments.append((prev, curr, dt, velocity))
    speeds = [math.sqrt(sum(component**2 for component in seg[3])) for seg in segments]
    accelerations: list[float] = []
    for first, second in zip(segments, segments[1:], strict=False):
        delta_v = _dist(second[3], first[3])
        accelerations.append(delta_v / ((first[2] + second[2]) / 2.0))

    flagged: list[_FlaggedMetric] = []
    unassessed: list[dict[str, Any]] = []

    # --- speed series: robust gate and/or user absolute limit ---
    speed_stats: _RobustStats | None = None
    if len(speeds) >= motion.min_samples:
        speed_stats = _robust_stats(speeds)
        if speed_stats is None and config.absolute_speed_limit is None:
            unassessed.append(
                {"metric": "speed", "reason": "zero_scale", "samples": len(speeds)}
            )
    elif config.absolute_speed_limit is None:
        unassessed.append(
            {
                "metric": "speed",
                "reason": "too_few_samples",
                "samples": len(speeds),
                "min_samples": motion.min_samples,
            }
        )
    speed_flags: dict[int, dict[str, Any]] = {}
    for index, speed in enumerate(speeds):
        reasons: list[str] = []
        detail: dict[str, Any] = {"value": speed}
        if speed_stats is not None:
            z_score = speed_stats.z_scores[index]
            median = speed_stats.median
            ratio = speed / median if median > 0 else None
            material = (
                median == 0 and speed > 0
            ) or (
                ratio is not None
                and (ratio >= motion.speed_ratio_gate or ratio <= 1.0 / motion.speed_ratio_gate)
            )
            detail.update(
                {
                    "robust_z": z_score,
                    "median": median,
                    "mad": speed_stats.mad,
                    "scale": speed_stats.scale,
                    "scale_kind": speed_stats.scale_kind,
                    "ratio_to_median": ratio,
                }
            )
            if abs(z_score) >= config.robust_z_threshold and material:
                reasons.append("robust_outlier")
        if (
            config.absolute_speed_limit is not None
            and speed > config.absolute_speed_limit
        ):
            reasons.append("absolute_speed_limit")
            detail["absolute_speed_limit"] = config.absolute_speed_limit
        if reasons:
            detail["reasons"] = reasons
            speed_flags[index] = detail
    for run in _contiguous_runs(sorted(speed_flags)):
        representative = max(run, key=lambda i: speeds[i])
        detail = dict(speed_flags[representative])
        detail["flagged_segments"] = len(run)
        flagged.append(
            _FlaggedMetric(
                metric="speed",
                frame_range=(segments[run[0]][0].frame, segments[run[-1]][1].frame),
                source_rows=(
                    segments[representative][0].source_row,
                    segments[representative][1].source_row,
                ),
                evidence=detail,
            )
        )

    # --- acceleration series: robust gate only ---
    accel_stats: _RobustStats | None = None
    if len(accelerations) >= motion.min_samples:
        accel_stats = _robust_stats(accelerations)
        if accel_stats is None:
            unassessed.append(
                {
                    "metric": "acceleration",
                    "reason": "zero_scale",
                    "samples": len(accelerations),
                }
            )
    else:
        unassessed.append(
            {
                "metric": "acceleration",
                "reason": "too_few_samples",
                "samples": len(accelerations),
                "min_samples": motion.min_samples,
            }
        )
    if accel_stats is not None:
        accel_flags: dict[int, dict[str, Any]] = {}
        for index, acceleration in enumerate(accelerations):
            z_score = accel_stats.z_scores[index]
            median = accel_stats.median
            ratio = acceleration / median if median > 0 else None
            material = (median == 0 and acceleration > 0) or (
                ratio is not None and ratio >= motion.accel_ratio_gate
            )
            if z_score >= config.robust_z_threshold and material:
                accel_flags[index] = {
                    "value": acceleration,
                    "robust_z": z_score,
                    "median": median,
                    "mad": accel_stats.mad,
                    "scale": accel_stats.scale,
                    "scale_kind": accel_stats.scale_kind,
                    "ratio_to_median": ratio,
                    "reasons": ["robust_outlier"],
                }
        for run in _contiguous_runs(sorted(accel_flags)):
            representative = max(run, key=lambda i: accelerations[i])
            detail = dict(accel_flags[representative])
            detail["flagged_segments"] = len(run)
            flagged.append(
                _FlaggedMetric(
                    metric="acceleration",
                    frame_range=(
                        segments[run[0]][0].frame,
                        segments[run[-1] + 1][1].frame,
                    ),
                    source_rows=(
                        segments[representative][0].source_row,
                        segments[representative][1].source_row,
                        segments[representative + 1][1].source_row,
                    ),
                    evidence=detail,
                )
            )

    issues: list[Issue] = []
    for group in _group_flagged(flagged):
        frame_range = (
            min(item.frame_range[0] for item in group),
            max(item.frame_range[1] for item in group),
        )
        metrics = [
            {"metric": item.metric, "frame_range": list(item.frame_range), **item.evidence}
            for item in group
        ]
        issues.append(
            Issue(
                issue_id=(
                    f"{series.sequence_id}:{RULE_MOTION_OUTLIER}:{series.track_id}:"
                    f"{frame_range[0]}-{frame_range[1]}"
                ),
                rule_id=RULE_MOTION_OUTLIER,
                severity=Severity.WARN,
                sequence_id=series.sequence_id,
                track_ids=(series.track_id,),
                frame_range=frame_range,
                evidence={
                    "source_rows": sorted(
                        {row for item in group for row in item.source_rows}
                    ),
                    "observed": {
                        item.metric: item.evidence["value"] for item in group
                    },
                    "threshold": {
                        "robust_z_threshold": config.robust_z_threshold,
                        "speed_ratio_gate": motion.speed_ratio_gate,
                        "accel_ratio_gate": motion.accel_ratio_gate,
                        "absolute_speed_limit": config.absolute_speed_limit,
                    },
                    "metrics": metrics,
                    "dimensions": series.dimensions,
                    "coordinate_unit": coordinate_unit,
                    "time_unit": basis.unit,
                    "dt_source": basis.source,
                },
                explanation=(
                    "Speed and/or acceleration deviates materially from this "
                    "tracklet's own median (robust median/MAD score), or "
                    "exceeds the user-configured absolute speed limit. "
                    "This is a motion-consistency warning, not evidence of "
                    "a biological event."
                ),
                limitations=(
                    _COORDINATE_ONLY_LIMITATION,
                    "The robust score is relative to this tracklet's own "
                    "median/MAD; a uniformly fast tracklet is not flagged "
                    "unless the user configures an absolute speed limit.",
                    "A genuine rapid movement, a segmentation jump and an "
                    "identity error can produce the same signature.",
                ),
            )
        )

    if unassessed:
        frame_range = (
            (points[0].frame, points[-1].frame) if points else (0, 0)
        )
        issues.append(
            Issue(
                issue_id=(
                    f"{series.sequence_id}:{RULE_MOTION_OUTLIER}:{series.track_id}:"
                    "unassessed"
                ),
                rule_id=RULE_MOTION_OUTLIER,
                severity=Severity.UNASSESSED,
                sequence_id=series.sequence_id,
                track_ids=(series.track_id,),
                frame_range=frame_range,
                evidence={
                    "source_rows": (
                        sorted({points[0].source_row, points[-1].source_row}) if points else []
                    ),
                    "observed": {"unassessed_series": unassessed},
                    "threshold": {"min_samples": motion.min_samples},
                    "dimensions": series.dimensions,
                    "coordinate_unit": coordinate_unit,
                    "time_unit": basis.unit,
                    "dt_source": basis.source,
                    "excluded_duplicate_frames": series.excluded_duplicate_frames,
                },
                explanation=(
                    "Motion could not be assessed for this tracklet: too "
                    "few speed/acceleration samples, or a zero robust scale "
                    "with no usable fallback. No motion conclusion is drawn."
                ),
                limitations=(
                    _COORDINATE_ONLY_LIMITATION,
                    "UNASSESSED is an abstention, not a pass: a short or "
                    "perfectly uniform tracklet can still contain an "
                    "identity error.",
                ),
            )
        )
    return issues


def _contiguous_runs(indices: list[int]) -> list[list[int]]:
    runs: list[list[int]] = []
    for index in indices:
        if runs and index == runs[-1][-1] + 1:
            runs[-1].append(index)
        else:
            runs.append([index])
    return runs


def _group_flagged(flagged: list[_FlaggedMetric]) -> list[list[_FlaggedMetric]]:
    """Merge flagged metrics whose frame ranges overlap or touch."""
    groups: list[list[_FlaggedMetric]] = []
    for item in sorted(flagged, key=lambda f: (f.frame_range, f.metric)):
        if groups and item.frame_range[0] <= max(
            member.frame_range[1] for member in groups[-1]
        ) + 1:
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


@dataclass(frozen=True)
class _PairTransition:
    track_a: str
    track_b: str
    frame: int  # t; the transition is t -> t + 1
    dimensions: int
    distance_ratio: float
    distance_at_frame: float
    distance_at_next: float
    source_rows: tuple[int, ...]
    same_cost: float | None = None
    swap_cost: float | None = None
    insufficient_history: bool = False
    # "siblings" | "parent_child" | "fusion_co_parents" | None: declared
    # division/fusion context (section 9.4 unmodelled-event abstention).
    lineage_context: str | None = None

    @property
    def margin(self) -> float | None:
        if self.same_cost is None or self.swap_cost is None:
            return None
        return self.same_cost - self.swap_cost

    @property
    def improvement_ratio(self) -> float | None:
        if self.same_cost is None or self.swap_cost is None or self.same_cost <= 0:
            return None
        return self.swap_cost / self.same_cost


@dataclass(frozen=True)
class _TransitionEntry:
    """One tracklet's t -> t+1 data, built once (not once per pair).

    ``step`` / ``residual_len`` / ``same_component`` are indexed by
    ``dimensions - 2`` of the *pair* projection: index 0 is the 2D
    projection, index 1 the 3D values (equal to the 2D values for a 2D
    tracklet, which never takes part in a 3D pair).  ``same_component``
    is ``s = ||p_hat - p_next||^2`` in that projection, so a pair's
    ``C_same`` is exactly ``s_A + s_B`` with the same float operands the
    naive per-pair formula used.  ``prediction`` is in the tracklet's
    own dimensions; projecting it is exact because prediction is
    componentwise.  ``evaluated`` is False when history is insufficient
    (first observation, or a non-positive historical/next dt), matching
    the naive ``insufficient_history`` condition per tracklet.
    """

    track_id: str
    frame: int
    dimensions: int
    now: _Point
    nxt: _Point
    prev: _Point | None
    prediction: tuple[float, ...] | None
    step: tuple[float, float]
    residual_len: tuple[float, float]
    same_component: tuple[float, float] | None

    @property
    def evaluated(self) -> bool:
        return self.prediction is not None


def _transition_entries(
    series_list: list[_TrackSeries],
) -> dict[int, list[_TransitionEntry]]:
    """Group per-tracklet transition entries by frame t.

    Entries within a frame keep ``series_list`` order, so a candidate
    pair ``(i, j)`` with ``i < j`` has the same track order as the naive
    nested pair loop.
    """
    by_frame: dict[int, list[_TransitionEntry]] = defaultdict(list)
    for series in series_list:
        for index, now in enumerate(series.points):
            nxt = series.by_frame.get(now.frame + 1)
            if nxt is None:
                continue
            prev = series.points[index - 1] if index > 0 else None
            prediction: tuple[float, ...] | None = None
            if prev is not None:
                dt_hist = now.time - prev.time
                dt_next = nxt.time - now.time
                if dt_hist > 0 and dt_next > 0:
                    scale = dt_next / dt_hist
                    prediction = tuple(
                        n + scale * (n - p)
                        for p, n in zip(prev.position, now.position, strict=True)
                    )
            step_2d = _dist(now.position[:2], nxt.position[:2])
            step_3d = (
                _dist(now.position, nxt.position) if series.dimensions == 3 else step_2d
            )
            same_component: tuple[float, float] | None = None
            residual_len = (0.0, 0.0)
            if prediction is not None:
                same_2d = _dist2(prediction[:2], nxt.position[:2])
                same_3d = (
                    _dist2(prediction, nxt.position)
                    if series.dimensions == 3
                    else same_2d
                )
                same_component = (same_2d, same_3d)
                residual_len = (math.sqrt(same_2d), math.sqrt(same_3d))
            by_frame[now.frame].append(
                _TransitionEntry(
                    track_id=series.track_id,
                    frame=now.frame,
                    dimensions=series.dimensions,
                    now=now,
                    nxt=nxt,
                    prev=prev if prediction is not None else None,
                    prediction=prediction,
                    step=(step_2d, step_3d),
                    residual_len=residual_len,
                    same_component=same_component,
                )
            )
    return dict(by_frame)


# Relative slack on candidate radii / the margin-possible test.  The
# pruning inequalities are exact in real arithmetic; the slack (far
# above float64 rounding, far below any material margin) only ever
# *adds* candidates, which are then evaluated with the original
# formulas, so it cannot change a classification.
_PRUNE_SLACK = 1.0 + 1e-9
_PRUNE_EPSILON = 1e-12

# Above this many evaluated pair transitions, the exact noise-floor
# quartile enumerates pair sums with NumPy float64 instead of Python.
_NUMPY_PAIR_SUM_THRESHOLD = 32768


def _candidate_pairs(
    entries: list[_TransitionEntry], encounter_ratio: float, approach_ratio: float
) -> set[tuple[int, int]]:
    """Index pairs that could classify as WARN or UNDETERMINED.

    See the module docstring for the proof.  The encounter radius uses
    ``max(encounter_ratio, approach_ratio)`` so insufficient-history and
    division/fusion-context approaches are enumerated too; classification
    still applies each gate only where it belongs.  Mixed 2D/3D pairs are
    judged in 2D and 3D/3D pairs in 3D, so the sweep runs per
    projection; a projection is skipped when no pair uses it.
    """
    gate_ratio = max(encounter_ratio, approach_ratio)
    pairs: set[tuple[int, int]] = set()
    has_2d = any(entry.dimensions == 2 for entry in entries)
    has_3d = any(entry.dimensions == 3 for entry in entries)
    projections: list[int] = []
    if has_2d:
        projections.append(2)
    if has_3d:
        projections.append(3)
    for dimensions in projections:
        slot = dimensions - 2
        radii = [
            max(
                gate_ratio * entry.step[slot] / 2.0,
                entry.residual_len[slot],
            )
            * _PRUNE_SLACK
            + _PRUNE_EPSILON
            for entry in entries
        ]
        for at_next in (False, True):
            order = sorted(
                range(len(entries)),
                key=lambda i: (entries[i].nxt if at_next else entries[i].now).position[0],
            )
            xs = [
                (entries[i].nxt if at_next else entries[i].now).position[0]
                for i in order
            ]
            # suffix_max[k] bounds every radius from k on, so the inner
            # scan may stop once x outruns radius_i + suffix_max.
            suffix_max = [0.0] * (len(order) + 1)
            for k in range(len(order) - 1, -1, -1):
                suffix_max[k] = max(radii[order[k]], suffix_max[k + 1])
            for a_pos, i in enumerate(order):
                radius_i = radii[i]
                x_i = xs[a_pos]
                for b_pos in range(a_pos + 1, len(order)):
                    dx = xs[b_pos] - x_i
                    if dx > radius_i + suffix_max[b_pos]:
                        break
                    j = order[b_pos]
                    if dx > radius_i + radii[j]:
                        continue
                    pair_dimensions = (
                        3
                        if entries[i].dimensions == 3 and entries[j].dimensions == 3
                        else 2
                    )
                    if pair_dimensions != dimensions:
                        continue
                    pairs.add((i, j) if i < j else (j, i))
    return pairs


def _candidate_transition(
    entry_a: _TransitionEntry,
    entry_b: _TransitionEntry,
    encounter_ratio: float,
    approach_ratio: float,
    lineage_context: str | None,
) -> _PairTransition | None:
    """Evaluate one candidate pair with the original formulas.

    Returns ``None`` when the pair is provably no-issue: not a close
    encounter, not an approach where the approach gate applies
    (insufficient history or division/fusion context), and not
    margin-possible (see module docstring).  Such transitions classify
    as ``None`` in the naive form and omitting them does not affect run
    grouping (frame-adjacency keyed).
    """
    dimensions = (
        3 if entry_a.dimensions == 3 and entry_b.dimensions == 3 else 2
    )
    slot = dimensions - 2
    a_now, a_next = entry_a.now, entry_a.nxt
    b_now, b_next = entry_b.now, entry_b.nxt
    distance_at_frame = _dist(a_now.position[:dimensions], b_now.position[:dimensions])
    distance_at_next = _dist(a_next.position[:dimensions], b_next.position[:dimensions])
    mean_step = (entry_a.step[slot] + entry_b.step[slot]) / 2.0
    min_distance = min(distance_at_frame, distance_at_next)
    if mean_step > 0:
        distance_ratio = min_distance / mean_step
    else:
        distance_ratio = 0.0 if min_distance == 0 else math.inf
    close_encounter = distance_ratio <= encounter_ratio
    insufficient_history = not (entry_a.evaluated and entry_b.evaluated)
    approach = distance_ratio <= max(encounter_ratio, approach_ratio) and (
        insufficient_history or lineage_context is not None
    )
    margin_possible = (
        entry_a.evaluated
        and entry_b.evaluated
        and distance_at_next
        <= (entry_a.residual_len[slot] + entry_b.residual_len[slot]) * _PRUNE_SLACK
        + _PRUNE_EPSILON
    )
    if not close_encounter and not approach and not margin_possible:
        return None
    rows = (a_now.source_row, a_next.source_row, b_now.source_row, b_next.source_row)
    if (
        entry_a.prediction is None
        or entry_b.prediction is None
        or entry_a.same_component is None
        or entry_b.same_component is None
        or entry_a.prev is None
        or entry_b.prev is None
    ):
        return _PairTransition(
            track_a=entry_a.track_id,
            track_b=entry_b.track_id,
            frame=entry_a.frame,
            dimensions=dimensions,
            distance_ratio=distance_ratio,
            distance_at_frame=distance_at_frame,
            distance_at_next=distance_at_next,
            source_rows=rows,
            insufficient_history=True,
            lineage_context=lineage_context,
        )
    pred_a = entry_a.prediction[:dimensions]
    pred_b = entry_b.prediction[:dimensions]
    same_cost = entry_a.same_component[slot] + entry_b.same_component[slot]
    swap_cost = _dist2(pred_a, b_next.position[:dimensions]) + _dist2(
        pred_b, a_next.position[:dimensions]
    )
    return _PairTransition(
        track_a=entry_a.track_id,
        track_b=entry_b.track_id,
        frame=entry_a.frame,
        dimensions=dimensions,
        distance_ratio=distance_ratio,
        distance_at_frame=distance_at_frame,
        distance_at_next=distance_at_next,
        source_rows=tuple(
            sorted({entry_a.prev.source_row, entry_b.prev.source_row, *rows})
        ),
        same_cost=same_cost,
        swap_cost=swap_cost,
        lineage_context=lineage_context,
    )


def _noise_floor(
    entries_by_frame: dict[int, list[_TransitionEntry]],
    motion: MotionConfig,
) -> tuple[float, str]:
    """Adaptive swap margin floor over *all* evaluated pair transitions.

    ``C_same = s_A + s_B`` per pair (see module docstring), so the
    lower quartile below is over exactly the naive multiset of pair
    costs; nothing is pruned from this statistic.
    """
    evaluated_by_frame: list[list[_TransitionEntry]] = []
    pair_count = 0
    for frame in sorted(entries_by_frame):
        evaluated = [e for e in entries_by_frame[frame] if e.evaluated]
        if len(evaluated) >= 2:
            evaluated_by_frame.append(evaluated)
            pair_count += len(evaluated) * (len(evaluated) - 1) // 2
    if pair_count < motion.swap_min_transitions_for_noise:
        return motion.swap_margin_floor, "absolute_fallback_too_few_transitions"

    def pair_same(a: _TransitionEntry, b: _TransitionEntry) -> float:
        slot = 1 if a.dimensions == 3 and b.dimensions == 3 else 0
        assert a.same_component is not None and b.same_component is not None
        return a.same_component[slot] + b.same_component[slot]

    lower_quartile: float
    if pair_count <= _NUMPY_PAIR_SUM_THRESHOLD:
        ordered = sorted(
            pair_same(evaluated[i], evaluated[j])
            for evaluated in evaluated_by_frame
            for i in range(len(evaluated))
            for j in range(i + 1, len(evaluated))
        )
        lower_quartile = ordered[len(ordered) // 4]
    else:
        lower_quartile = _pair_sum_lower_quartile_numpy(evaluated_by_frame)
    if lower_quartile > 0:
        return motion.swap_noise_factor * lower_quartile, "adaptive_lower_quartile"
    return motion.swap_margin_floor, "absolute_fallback_zero_noise_estimate"


def _pair_sum_lower_quartile_numpy(
    evaluated_by_frame: list[list[_TransitionEntry]],
) -> float:
    """Exact ``sorted(pair_sums)[len // 4]`` via NumPy float64 pair sums.

    Each pair sum is one float64 addition of the same two components
    the Python path adds, and ``np.partition`` returns the exact order
    statistic, so the result is bit-identical to sorting in Python.
    Rows are processed in blocks so a frame with very many simultaneous
    tracklets does not materialize a full T x T matrix at once.  Falls
    back to Python enumeration if NumPy is unavailable (it is a
    declared dependency; the fallback keeps the rule exact regardless).
    """
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - numpy is a declared dependency
        ordered = sorted(
            (
                a.same_component[1 if a.dimensions == 3 and b.dimensions == 3 else 0]
                + b.same_component[1 if a.dimensions == 3 and b.dimensions == 3 else 0]
            )
            for evaluated in evaluated_by_frame
            for i, a in enumerate(evaluated)
            for b in evaluated[i + 1 :]
            if a.same_component is not None and b.same_component is not None
        )
        return ordered[len(ordered) // 4]

    blocks: list[Any] = []
    total = 0
    for evaluated in evaluated_by_frame:
        same_2d = np.array(
            [e.same_component[0] for e in evaluated if e.same_component is not None],
            dtype=np.float64,
        )
        same_3d = np.array(
            [e.same_component[1] for e in evaluated if e.same_component is not None],
            dtype=np.float64,
        )
        is_3d = np.array([e.dimensions == 3 for e in evaluated], dtype=bool)
        count = len(evaluated)
        columns = np.arange(count)
        for start in range(0, count, 256):
            stop = min(start + 256, count)
            both_3d = is_3d[start:stop, None] & is_3d[None, :]
            left = np.where(both_3d, same_3d[start:stop, None], same_2d[start:stop, None])
            right = np.where(both_3d, same_3d[None, :], same_2d[None, :])
            sums = left + right
            upper = columns[None, :] > columns[start:stop, None]
            block = sums[upper]
            blocks.append(block)
            total += int(block.size)
    all_sums = np.concatenate(blocks) if len(blocks) > 1 else blocks[0]
    return float(np.partition(all_sums, total // 4)[total // 4])


def _lineage_contexts(
    series_list: list[_TrackSeries],
) -> dict[tuple[str, str], str]:
    """Declared division/fusion context per unordered track pair.

    ``parent_child``: one track declares the other as a parent (they
    coexist at adjacent frames for a transition to exist at all).
    ``siblings``: both declare a common parent -- division offspring,
    whether or not the parent itself is in the table.  ``fusion_co_parents``:
    both are declared parents of one multi-parent child (the unsupported
    fusion case the structural rules report).  Priority is in that order
    when several apply.  Nothing is inferred from proximity.
    """
    present = {series.track_id for series in series_list}
    parents_of = {series.track_id: series.parent_ids for series in series_list}
    contexts: dict[tuple[str, str], str] = {}

    def pair_key(a: str, b: str) -> tuple[str, str]:
        return (a, b) if _track_sort_key(a) <= _track_sort_key(b) else (b, a)

    children_of: dict[str, list[str]] = defaultdict(list)
    for child, parents in parents_of.items():
        for parent in parents:
            children_of[parent].append(child)
            if parent in present and parent != child:
                contexts[pair_key(parent, child)] = "parent_child"
    for siblings in children_of.values():
        ordered = sorted(set(siblings), key=_track_sort_key)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1 :]:
                contexts.setdefault(pair_key(a, b), "siblings")
    for parents in parents_of.values():
        if len(parents) < 2:
            continue
        ordered = sorted(parents & present, key=_track_sort_key)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1 :]:
                contexts.setdefault(pair_key(a, b), "fusion_co_parents")
    return contexts


def _swap_issues(
    sequence_id: str,
    series_list: list[_TrackSeries],
    coordinate_unit: str,
    config: AuditConfig,
    motion: MotionConfig,
) -> list[Issue]:
    if not config.enable_swap_candidates:
        return []
    contexts = _lineage_contexts(series_list)
    entries_by_frame = _transition_entries(series_list)
    transitions_by_pair: dict[tuple[str, str], list[_PairTransition]] = {}
    for frame in sorted(entries_by_frame):
        entries = entries_by_frame[frame]
        if len(entries) < 2:
            continue
        for i, j in sorted(
            _candidate_pairs(
                entries,
                motion.encounter_distance_ratio,
                motion.approach_distance_ratio,
            )
        ):
            transition = _candidate_transition(
                entries[i],
                entries[j],
                motion.encounter_distance_ratio,
                motion.approach_distance_ratio,
                contexts.get((entries[i].track_id, entries[j].track_id)),
            )
            if transition is not None:
                transitions_by_pair.setdefault(
                    (transition.track_a, transition.track_b), []
                ).append(transition)

    noise_floor, noise_basis = _noise_floor(entries_by_frame, motion)
    margin_threshold = max(config.swap_min_margin, noise_floor)

    def classify(transition: _PairTransition) -> str | None:
        """Return "warn", "undetermined" or None (no issue)."""
        margin = transition.margin
        ratio = transition.improvement_ratio
        if (
            margin is not None
            and ratio is not None
            and ratio <= config.swap_improvement_ratio
            and margin >= margin_threshold
        ):
            return "warn"
        close_encounter = transition.distance_ratio <= motion.encounter_distance_ratio
        ambiguous_improvement = (
            margin is not None
            and ratio is not None
            and margin > 0
            and ratio <= config.swap_improvement_ratio
        )
        approach_gate = max(
            motion.encounter_distance_ratio, motion.approach_distance_ratio
        )
        approach = transition.distance_ratio <= approach_gate
        # Section 9.4: observations insufficient at a meet/approach, or a
        # division/fusion event the constant-velocity model does not
        # represent -- abstain on weaker evidence than an unrelated pair.
        insufficient_approach = transition.insufficient_history and approach
        context_abstention = transition.lineage_context is not None and (
            approach
            or (margin is not None and ratio is not None and margin > 0 and ratio < 1)
        )
        if (
            close_encounter
            or ambiguous_improvement
            or insufficient_approach
            or context_abstention
        ):
            return "undetermined"
        return None

    issues: list[Issue] = []
    for (track_a, track_b), transitions in sorted(
        transitions_by_pair.items(),
        key=lambda item: (_track_sort_key(item[0][0]), _track_sort_key(item[0][1])),
    ):
        classified = [(t, classify(t)) for t in transitions]
        runs: list[tuple[str, list[_PairTransition]]] = []
        for transition, kind in classified:
            if kind is None:
                continue
            if (
                runs
                and runs[-1][0] == kind
                and transition.frame == runs[-1][1][-1].frame + 1
            ):
                runs[-1][1].append(transition)
            else:
                runs.append((kind, [transition]))
        warn_spans = [
            (run[0].frame, run[-1].frame + 1) for kind, run in runs if kind == "warn"
        ]
        for kind, run in runs:
            if kind == "undetermined" and any(
                run[0].frame <= warn_end + 1 and warn_start - 1 <= run[-1].frame + 1
                for warn_start, warn_end in warn_spans
            ):
                # Already flagged WARN for this pair at this encounter; an
                # adjacent abstention would only duplicate the finding.
                continue
            issues.append(
                _swap_issue(
                    sequence_id=sequence_id,
                    track_a=track_a,
                    track_b=track_b,
                    kind=kind,
                    run=run,
                    coordinate_unit=coordinate_unit,
                    config=config,
                    motion=motion,
                    margin_threshold=margin_threshold,
                    noise_floor=noise_floor,
                    noise_basis=noise_basis,
                )
            )
    return issues


def _swap_issue(
    *,
    sequence_id: str,
    track_a: str,
    track_b: str,
    kind: str,
    run: list[_PairTransition],
    coordinate_unit: str,
    config: AuditConfig,
    motion: MotionConfig,
    margin_threshold: float,
    noise_floor: float,
    noise_basis: str,
) -> Issue:
    evaluated = [t for t in run if t.margin is not None]
    if kind == "warn":
        representative = max(evaluated, key=lambda t: t.margin or 0.0)
    elif evaluated:
        representative = max(evaluated, key=lambda t: t.margin or 0.0)
    else:
        representative = min(run, key=lambda t: t.distance_ratio)
    margin = representative.margin
    ratio = representative.improvement_ratio
    reasons: list[str] = []
    if kind == "warn":
        reasons.append("swapped_assignment_more_consistent")
    else:
        approach_gate = max(
            motion.encounter_distance_ratio, motion.approach_distance_ratio
        )
        if any(t.insufficient_history for t in run):
            reasons.append("insufficient_history")
        if any(
            t.insufficient_history
            and motion.encounter_distance_ratio < t.distance_ratio <= approach_gate
            for t in run
        ):
            reasons.append("insufficient_history_approach")
        if any(
            t.distance_ratio <= motion.encounter_distance_ratio for t in run
        ):
            reasons.append("close_encounter")
        if any(t.lineage_context is not None for t in run):
            reasons.append("division_or_fusion_context")
        if any(
            (t.margin or 0.0) > 0
            and t.improvement_ratio is not None
            and t.improvement_ratio <= config.swap_improvement_ratio
            for t in run
        ):
            reasons.append("ambiguous_improvement_below_margin_gate")
        elif any(
            t.lineage_context is not None
            and (t.margin or 0.0) > 0
            and t.improvement_ratio is not None
            and t.improvement_ratio < 1
            for t in run
        ):
            reasons.append("context_improvement_below_warn_gates")
    frame_range = (representative.frame, representative.frame + 1)
    evidence: dict[str, Any] = {
        "source_rows": sorted(representative.source_rows),
        "observed": margin,
        "threshold": margin_threshold,
        "track_ids": [track_a, track_b],
        "frame": representative.frame + 1,
        "transition": [representative.frame, representative.frame + 1],
        "same_cost": representative.same_cost,
        "swap_cost": representative.swap_cost,
        "improvement_ratio": ratio,
        "improvement_fraction": (1.0 - ratio) if ratio is not None else None,
        "margin": margin,
        "margin_threshold": margin_threshold,
        "noise_floor": noise_floor,
        "noise_basis": noise_basis,
        "improvement_ratio_threshold": config.swap_improvement_ratio,
        "distance_at_frame": representative.distance_at_frame,
        "distance_at_next_frame": representative.distance_at_next,
        "distance_ratio": (
            representative.distance_ratio
            if math.isfinite(representative.distance_ratio)
            else None
        ),
        "encounter_distance_ratio_threshold": motion.encounter_distance_ratio,
        "approach_distance_ratio_threshold": max(
            motion.encounter_distance_ratio, motion.approach_distance_ratio
        ),
        "lineage_context": next(
            (t.lineage_context for t in run if t.lineage_context is not None), None
        ),
        "run_transitions": len(run),
        "run_frame_range": [run[0].frame, run[-1].frame + 1],
        "reasons": reasons,
        "dimensions": representative.dimensions,
        "coordinate_unit": coordinate_unit,
    }
    if kind == "warn":
        severity = Severity.WARN
        explanation = (
            "SUSPECTED pairwise ID swap candidate: exchanging the two "
            "tracklets' identities at this transition is substantially "
            "more consistent with constant-velocity motion than keeping "
            "them (see same_cost vs swap_cost). This does not prove an "
            "identity exchange; manual review is recommended."
        )
    else:
        severity = Severity.UNDETERMINED
        explanation = (
            "Identity cannot be determined from coordinates alone at "
            "this encounter: the tracklets pass too close, the swapped "
            "assignment improves too little to clear the WARN gates, "
            "history is insufficient to predict at a meet/approach, or "
            "the pair is in a declared division/fusion context the "
            "constant-velocity model does not represent. No identity "
            "exchange is asserted or ruled out."
        )
    return Issue(
        issue_id=(
            f"{sequence_id}:{RULE_PAIRWISE_ID_SWAP_CANDIDATE}:"
            f"{track_a}-{track_b}:{representative.frame + 1}"
        ),
        rule_id=RULE_PAIRWISE_ID_SWAP_CANDIDATE,
        severity=severity,
        sequence_id=sequence_id,
        track_ids=(track_a, track_b),
        frame_range=frame_range,
        evidence=evidence,
        explanation=explanation,
        limitations=(
            _COORDINATE_ONLY_LIMITATION,
            "Constant-velocity prediction only; division, fusion, "
            "occlusion and genuine sharp turns are not modelled.",
            "A smooth identity exchange with no coordinate signature is "
            "unidentifiable and must remain UNDETERMINED (section 9.4).",
        ),
    )


def run_motion_rules(
    normalized: NormalizedSequenceSet,
    config: AuditConfig | None = None,
    motion_config: MotionConfig | None = None,
) -> list[Issue]:
    """Run MOTION.OUTLIER and MOTION.PAIRWISE_ID_SWAP_CANDIDATE.

    ``config`` defaults to :class:`AuditConfig` defaults (robust z 5,
    swap improvement ratio 0.5, no absolute speed limit, swap candidates
    enabled); ``motion_config`` defaults to :class:`MotionConfig`
    defaults.  Returns issues sorted deterministically by
    ``(sequence_id, rule_id, track_ids, frame_range, issue_id)``; the same
    input and config always produce the same list.  Raises ``ValueError``
    for invalid threshold configuration.
    """
    audit_config = config if config is not None else AuditConfig()
    motion = motion_config if motion_config is not None else MotionConfig()
    _validate_audit_config(audit_config)

    series_by_sequence, bases = _build_series(normalized, audit_config)
    issues: list[Issue] = []
    for sequence_id in sorted(series_by_sequence):
        basis = bases[sequence_id]
        for series in series_by_sequence[sequence_id]:
            issues.extend(
                _motion_outlier_issues(
                    series, basis, normalized.coordinate_unit, audit_config, motion
                )
            )
        issues.extend(
            _swap_issues(
                sequence_id,
                series_by_sequence[sequence_id],
                normalized.coordinate_unit,
                audit_config,
                motion,
            )
        )
    issues.sort(
        key=lambda issue: (
            issue.sequence_id,
            issue.rule_id,
            tuple(_track_sort_key(track_id) for track_id in issue.track_ids),
            issue.frame_range or (-1, -1),
            issue.issue_id,
        )
    )
    return issues
