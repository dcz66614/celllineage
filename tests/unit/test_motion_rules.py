"""Unit tests for MOTION.OUTLIER and MOTION.PAIRWISE_ID_SWAP_CANDIDATE (T005).

Anchors: PROJECT_BOOK.md sections 9.3/9.4, FR-08/FR-09, plan section 4.2.
Threshold defaults were calibrated on the dev split only (see
rules_motion module docstring); these hand-built cases pin the semantics:
robust-z + materiality gates, UNASSESSED abstention, SUSPECTED swap WARN,
UNDETERMINED abstention for unobservable / insufficient-history encounters,
and no false candidate on a clean close crossing.
"""

from __future__ import annotations

import math
import random
from typing import Any

import pytest

from celllineage.core.normalize import normalize_table
from celllineage.core.rules_motion import (
    RULE_MOTION_OUTLIER,
    RULE_PAIRWISE_ID_SWAP_CANDIDATE,
    MotionConfig,
    run_motion_rules,
)
from celllineage.core.types import AuditConfig, ColumnMap, Issue, Severity

_NOISE = (0.0, 0.03, -0.02, 0.01, -0.03, 0.02, -0.01)


def _noise(index: int) -> float:
    return _NOISE[index % len(_NOISE)]


def _normalized(
    tracks: dict[str, list[tuple[Any, ...]]],
    *,
    timestamps: dict[tuple[str, int], float] | None = None,
    parents: dict[str, str | list[str]] | None = None,
    events: dict[tuple[str, int], str] | None = None,
) -> Any:
    """Build a NormalizedSequenceSet from {track_id: [(frame, x, y[, z]), ...]}.

    ``parents`` maps a track to its declared parent, or to a list of
    declared parents cycled across its rows (the multi-parent / fusion
    declaration).  ``events`` maps ``(track_id, frame)`` to an event.
    """
    rows: list[dict[str, Any]] = []
    has_z = any(len(point) > 3 for points in tracks.values() for point in points)
    for track_id, points in tracks.items():
        declared = (parents or {}).get(track_id)
        for index, point in enumerate(points):
            frame, x, y = point[0], point[1], point[2]
            parent = (
                declared[index % len(declared)]
                if isinstance(declared, list)
                else declared
            )
            row: dict[str, Any] = {
                "frame": frame,
                "track_id": track_id,
                "x": x,
                "y": y,
                "z": point[3] if len(point) > 3 else None,
                "timestamp": (timestamps or {}).get((track_id, frame)),
                "parent_track_id": parent,
                "event": (events or {}).get((track_id, frame)),
            }
            rows.append(row)
    column_map = ColumnMap(
        frame="frame",
        track_id="track_id",
        x="x",
        y="y",
        z="z" if has_z else None,
        timestamp="timestamp" if timestamps else None,
        parent_track_id="parent_track_id" if parents else None,
        event="event" if events else None,
    )
    return normalize_table(rows, column_map)


def _linear(
    frames: range,
    start: tuple[float, float],
    velocity: tuple[float, float],
    *,
    noise: bool = True,
) -> list[tuple[Any, ...]]:
    return [
        (
            frame,
            start[0] + velocity[0] * (frame - frames.start),
            start[1] + velocity[1] * (frame - frames.start) + (_noise(frame) if noise else 0.0),
        )
        for frame in frames
    ]


def _issues(
    tracks: dict[str, list[tuple[Any, ...]]],
    config: AuditConfig | None = None,
    motion_config: MotionConfig | None = None,
    *,
    timestamps: dict[tuple[str, int], float] | None = None,
    parents: dict[str, str | list[str]] | None = None,
    events: dict[tuple[str, int], str] | None = None,
) -> list[Issue]:
    return run_motion_rules(
        _normalized(tracks, timestamps=timestamps, parents=parents, events=events),
        config,
        motion_config,
    )


def _by_rule(issues: list[Issue], rule_id: str) -> list[Issue]:
    return [issue for issue in issues if issue.rule_id == rule_id]


def _warns(issues: list[Issue], rule_id: str) -> list[Issue]:
    return [
        issue
        for issue in _by_rule(issues, rule_id)
        if issue.severity is Severity.WARN
    ]


# ---------------------------------------------------------------------------
# MOTION.OUTLIER
# ---------------------------------------------------------------------------


def test_speed_jump_is_warn_with_evidence() -> None:
    points = [(frame, float(frame), _noise(frame)) for frame in range(11)]
    points.append((11, 16.0, _noise(11)))  # one segment at ~6x median speed
    issues = _issues({"10": points})
    warns = _warns(issues, RULE_MOTION_OUTLIER)
    assert len(warns) == 1
    issue = warns[0]
    assert issue.track_ids == ("10",)
    assert issue.frame_range is not None and issue.frame_range[1] == 11
    metrics = {metric["metric"]: metric for metric in issue.evidence["metrics"]}
    assert "speed" in metrics
    assert metrics["speed"]["value"] > 5.0
    assert metrics["speed"]["ratio_to_median"] >= 2.0
    assert abs(metrics["speed"]["robust_z"]) >= 5.0
    assert issue.evidence["source_rows"]
    assert issue.limitations


def test_speed_drop_is_warn() -> None:
    points = [(frame, 3.0 * frame, _noise(frame)) for frame in range(11)]
    points.append((11, 30.2, _noise(11)))
    points.append((12, 30.4, _noise(12)))
    warns = _warns(_issues({"10": points}), RULE_MOTION_OUTLIER)
    assert len(warns) == 1
    metrics = {metric["metric"]: metric for metric in warns[0].evidence["metrics"]}
    assert metrics["speed"]["robust_z"] <= -5.0
    assert metrics["speed"]["ratio_to_median"] <= 0.5


def test_acceleration_turn_at_constant_speed_is_warn() -> None:
    points: list[tuple[Any, ...]] = []
    x = y = 0.0
    for frame in range(15):
        points.append((frame, x + _noise(frame), y + _noise(frame + 3)))
        if frame < 7:
            x += 2.0
        else:
            y += 2.0
    warns = _warns(_issues({"10": points}), RULE_MOTION_OUTLIER)
    assert len(warns) == 1
    metrics = {metric["metric"]: metric for metric in warns[0].evidence["metrics"]}
    assert "acceleration" in metrics
    assert metrics["acceleration"]["ratio_to_median"] >= 9.0


def test_fast_uniform_track_is_not_an_outlier_without_absolute_limit() -> None:
    # FR-08 / A12: no default absolute biological speed threshold.
    issues = _issues({"10": _linear(range(14), (0.0, 0.0), (8.0, 0.0))})
    assert _warns(issues, RULE_MOTION_OUTLIER) == []
    assert _by_rule(issues, RULE_MOTION_OUTLIER) == []


def test_smooth_local_acceleration_is_not_an_outlier() -> None:
    points: list[tuple[Any, ...]] = []
    x = 0.0
    for frame in range(24):
        points.append((frame, x, _noise(frame)))
        x += 2.3 * (1.0 + 0.55 * math.sin(2.0 * math.pi * frame / 18.0))
    assert _warns(_issues({"10": points}), RULE_MOTION_OUTLIER) == []


def test_short_track_is_unassessed_not_passed() -> None:
    issues = _issues({"10": _linear(range(3), (0.0, 0.0), (1.0, 0.0))})
    outliers = _by_rule(issues, RULE_MOTION_OUTLIER)
    assert len(outliers) == 1
    assert outliers[0].severity is Severity.UNASSESSED
    series = outliers[0].evidence["observed"]["unassessed_series"]
    assert {entry["metric"] for entry in series} == {"speed", "acceleration"}
    assert all(entry["reason"] == "too_few_samples" for entry in series)


def test_exactly_uniform_track_is_unassessed_zero_scale() -> None:
    points = [(frame, float(frame), 0.0) for frame in range(12)]
    issues = _issues({"10": points})
    outliers = _by_rule(issues, RULE_MOTION_OUTLIER)
    assert len(outliers) == 1
    assert outliers[0].severity is Severity.UNASSESSED
    series = outliers[0].evidence["observed"]["unassessed_series"]
    assert all(entry["reason"] == "zero_scale" for entry in series)


def test_mad_zero_with_jump_uses_mean_deviation_fallback() -> None:
    points = [(frame, float(frame), 0.0) for frame in range(11)]
    points.append((11, 14.0, 0.0))  # speed 3 against an otherwise exact 1
    warns = _warns(_issues({"10": points}), RULE_MOTION_OUTLIER)
    assert len(warns) == 1
    metrics = {metric["metric"]: metric for metric in warns[0].evidence["metrics"]}
    assert metrics["speed"]["mad"] == 0.0
    assert metrics["speed"]["scale_kind"] == "mean_absolute_deviation_fallback"


def test_absolute_speed_limit_is_user_configured_only() -> None:
    tracks = {"10": _linear(range(14), (0.0, 0.0), (8.0, 0.0))}
    timestamps = {("10", frame): frame * 0.5 for frame in range(14)}
    issues = _issues(
        tracks,
        AuditConfig(absolute_speed_limit=5.0),
        timestamps=timestamps,
    )
    warns = _warns(issues, RULE_MOTION_OUTLIER)
    assert len(warns) == 1
    metrics = {metric["metric"]: metric for metric in warns[0].evidence["metrics"]}
    assert "absolute_speed_limit" in metrics["speed"]["reasons"]
    # Limit declared per frame, so frame dt wins over the timestamp column:
    # the recorded speed is ~8 coordinate units/frame, not ~16/second.
    assert metrics["speed"]["value"] == pytest.approx(8.0, abs=0.1)
    assert warns[0].evidence["dt_source"] == "frame"
    assert warns[0].evidence["threshold"]["absolute_speed_limit"] == 5.0


def test_z_dimension_jump_is_assessed_in_3d() -> None:
    points = [
        (frame, float(frame), _noise(frame), 0.0 if frame <= 10 else 6.0)
        for frame in range(13)
    ]
    warns = _warns(_issues({"10": points}), RULE_MOTION_OUTLIER)
    assert len(warns) == 1
    assert warns[0].evidence["dimensions"] == 3


def test_gap_displacement_is_divided_by_dt() -> None:
    frames = [*range(8), 10, 11, 12, 13, 14]
    points = [(frame, float(frame), _noise(frame)) for frame in frames]
    assert _warns(_issues({"10": points}), RULE_MOTION_OUTLIER) == []


def test_timestamp_dt_basis_is_recorded() -> None:
    tracks = {"10": _linear(range(3), (0.0, 0.0), (1.0, 0.0))}
    timestamps = {("10", frame): frame * 2.0 for frame in range(3)}
    issues = _issues(tracks, timestamps=timestamps)
    unassessed = _by_rule(issues, RULE_MOTION_OUTLIER)
    assert len(unassessed) == 1
    assert unassessed[0].evidence["dt_source"] == "timestamp"


def test_duplicate_frame_is_excluded_from_motion() -> None:
    points = _linear(range(12), (0.0, 0.0), (1.0, 0.0))
    points.append((5, 5.0, 20.0))  # duplicate node key, offset row
    issues = _issues({"10": points})
    assert _warns(issues, RULE_MOTION_OUTLIER) == []


def test_min_samples_is_configurable() -> None:
    tracks = {"10": [(0, 0.0, 0.0), (1, 1.0, 0.04), (2, 2.0, -0.01), (3, 3.0, 0.02)]}
    issues = _issues(tracks, motion_config=MotionConfig(min_samples=2))
    assert _by_rule(issues, RULE_MOTION_OUTLIER) == []


# ---------------------------------------------------------------------------
# MOTION.PAIRWISE_ID_SWAP_CANDIDATE
# ---------------------------------------------------------------------------


def _pair(
    velocity_a: tuple[float, float],
    velocity_b: tuple[float, float],
    *,
    swap_frame: int | None,
    offset_a: tuple[float, float] = (0.0, 0.0),
    offset_b: tuple[float, float] = (0.0, 0.0),
    noise: bool = True,
    frames: range = range(16),
) -> dict[str, list[tuple[Any, ...]]]:
    """Two underlying linear tracks crossing near frame 7.5, ids optionally swapped."""
    tracks: dict[str, list[tuple[Any, ...]]] = {"10": [], "11": []}
    for frame in frames:
        rel = frame - 7.5
        under_a = (
            100.0 + offset_a[0] + velocity_a[0] * rel,
            100.0 + offset_a[1] + velocity_a[1] * rel,
        )
        under_b = (
            100.0 + offset_b[0] + velocity_b[0] * rel,
            100.0 + offset_b[1] + velocity_b[1] * rel,
        )
        labelled_a, labelled_b = under_a, under_b
        if swap_frame is not None and frame >= swap_frame:
            labelled_a, labelled_b = under_b, under_a
        tracks["10"].append(
            (frame, labelled_a[0], labelled_a[1] + (_noise(frame) if noise else 0.0))
        )
        tracks["11"].append(
            (frame, labelled_b[0], labelled_b[1] + (_noise(frame + 2) if noise else 0.0))
        )
    return tracks


def test_observable_crossing_swap_is_suspected_warn() -> None:
    issues = _issues(_pair((3.0, 2.5), (3.0, -2.5), swap_frame=8))
    warns = _warns(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(warns) == 1
    issue = warns[0]
    assert issue.track_ids == ("10", "11")
    assert issue.frame_range == (7, 8)
    evidence = issue.evidence
    assert evidence["frame"] == 8
    assert evidence["same_cost"] > evidence["swap_cost"]
    assert evidence["improvement_ratio"] <= 0.5
    assert evidence["margin"] >= evidence["margin_threshold"]
    assert len(evidence["source_rows"]) == 6  # prev/current/next rows, both tracks
    assert "SUSPECTED" in issue.explanation
    assert "does not prove" in issue.explanation
    assert any("Coordinate-only" in limit for limit in issue.limitations)


def test_clean_close_crossing_is_not_a_swap_candidate() -> None:
    issues = _issues(_pair((3.0, 2.5), (3.0, -2.5), swap_frame=None))
    assert _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE) == []


def test_unobservable_shallow_crossing_abstains() -> None:
    issues = _issues(_pair((2.7, 0.05), (2.7, -0.05), swap_frame=8, noise=False))
    swaps = _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1  # contiguous encounter grouped into one abstention
    assert swaps[0].severity is Severity.UNDETERMINED
    assert "close_encounter" in swaps[0].evidence["reasons"]


def test_unobservable_co_moving_tiny_offset_abstains() -> None:
    issues = _issues(
        _pair(
            (2.5, 0.0),
            (2.5, 0.0),
            swap_frame=8,
            offset_a=(0.0, -0.05),
            offset_b=(0.0, 0.05),
            noise=False,
        )
    )
    swaps = _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED


def test_close_pair_with_insufficient_history_abstains() -> None:
    tracks = {
        "10": _linear(range(6), (0.0, 0.0), (2.0, 0.0), noise=False),
        "11": _linear(range(4, 10), (8.0, 0.1), (2.0, 0.0), noise=False),
    }
    swaps = _by_rule(_issues(tracks), RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert "insufficient_history" in swaps[0].evidence["reasons"]


def test_distant_pair_with_insufficient_history_is_silent() -> None:
    tracks = {
        "10": _linear(range(6), (0.0, 0.0), (2.0, 0.0), noise=False),
        "11": _linear(range(4, 10), (8.0, 50.0), (2.0, 0.0), noise=False),
    }
    assert _by_rule(_issues(tracks), RULE_PAIRWISE_ID_SWAP_CANDIDATE) == []


def test_review_repro_distant_parallel_insufficient_history_no_candidate() -> None:
    # T013 review P1-2 repro (1): two tracks 100 units apart, both starting
    # at frame 0 (insufficient history at the first transition), moving in
    # parallel.  No encounter/approach, so no identity candidate exists to
    # abstain on: no swap issue (the scoped silence documented in
    # README/LIMITATIONS), only per-tracklet UNASSESSED.
    tracks = {
        "10": _linear(range(10), (0.0, 0.0), (2.0, 0.0), noise=False),
        "11": _linear(range(10), (0.0, 100.0), (2.0, 0.0), noise=False),
    }
    issues = _issues(tracks)
    assert _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE) == []
    assert {issue.severity for issue in issues} == {Severity.UNASSESSED}


def test_insufficient_history_approach_abstains_beyond_close_gate() -> None:
    # Section 9.4 / FR-09: insufficient observations at a meet/approach
    # abstain even outside the 0.35 close-encounter gate.  Here the late
    # track starts 1.2 units away with mean step 2.0 (distance ratio 0.6,
    # within one mean step), so identity cannot be predicted or resolved.
    tracks = {
        "10": _linear(range(6), (0.0, 0.0), (2.0, 0.0), noise=False),
        "11": _linear(range(4, 10), (8.0, 1.2), (2.0, 0.0), noise=False),
    }
    swaps = _by_rule(_issues(tracks), RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert "insufficient_history" in swaps[0].evidence["reasons"]
    assert "insufficient_history_approach" in swaps[0].evidence["reasons"]
    assert swaps[0].evidence["distance_ratio"] == pytest.approx(0.6)
    assert swaps[0].evidence["approach_distance_ratio_threshold"] == 1.0


def _division_sibling_crossing() -> dict[str, list[tuple[Any, ...]]]:
    """Parent 1 (frames 0-4), children 2/3 (frames 5-14) crossing.

    The children cross between frames 10 and 11 with minimum distance
    ratio 1/sqrt(5) ~= 0.45 -- outside the 0.35 close-encounter gate, and
    their constant-velocity same-assignment cost is exact (no swap
    improvement), so only the division context can abstain.
    """
    return {
        "1": _linear(range(5), (10.0, 5.5), (2.0, 0.0), noise=False),
        "2": [(f, 10.0 + 2.0 * (f - 5), float(f - 5)) for f in range(5, 15)],
        "3": [(f, 10.0 + 2.0 * (f - 5), 11.0 - (f - 5)) for f in range(5, 15)],
    }


def test_review_repro_division_siblings_crossing_abstains() -> None:
    # T013 review P1-2 repro (2): division_complete parent 0-4, two child
    # tracks 5-14 crossing at distance ratio ~= 0.45.  Previously this
    # produced neither WARN nor UNDETERMINED; section 9.4 requires
    # abstention because the division event is not modelled.
    issues = _issues(
        _division_sibling_crossing(),
        parents={"2": "1", "3": "1"},
        events={("1", 4): "division_complete"},
    )
    swaps = _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert swaps[0].track_ids == ("2", "3")
    assert "division_or_fusion_context" in swaps[0].evidence["reasons"]
    assert swaps[0].evidence["lineage_context"] == "siblings"
    assert swaps[0].evidence["distance_ratio"] == pytest.approx(0.447, abs=0.01)
    # Control: identical geometry without the declared parentage is a
    # clean crossing above the close gate and stays silent -- the
    # abstention comes from the division context, not the geometry alone.
    control = _division_sibling_crossing()
    del control["1"]
    assert _by_rule(_issues(control), RULE_PAIRWISE_ID_SWAP_CANDIDATE) == []


def test_parent_child_coexisting_encounter_abstains() -> None:
    # Parent track kept alive alongside its child (adjacent-frame
    # coexistence), crossing at distance ratio ~= 0.45.
    tracks = {
        "1": [(f, 10.0 + 2.0 * f, float(f)) for f in range(15)],
        "2": [(f, 10.0 + 2.0 * f, 21.0 - f) for f in range(5, 15)],
    }
    swaps = _by_rule(
        _issues(tracks, parents={"2": "1"}), RULE_PAIRWISE_ID_SWAP_CANDIDATE
    )
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert swaps[0].track_ids == ("1", "2")
    assert swaps[0].evidence["lineage_context"] == "parent_child"
    assert "division_or_fusion_context" in swaps[0].evidence["reasons"]


def test_fusion_co_parents_encounter_abstains() -> None:
    # Tracks 1/2 are the two declared parents of multi-parent child 3
    # (unsupported fusion); their own encounter at ratio ~= 0.45 abstains.
    tracks = {
        "1": [(f, 10.0 + 2.0 * f, float(f)) for f in range(15)],
        "2": [(f, 10.0 + 2.0 * f, 21.0 - f) for f in range(15)],
        "3": _linear(range(5, 15), (0.0, 200.0), (2.0, 0.0), noise=False),
    }
    swaps = _by_rule(
        _issues(tracks, parents={"3": ["1", "2"]}),
        RULE_PAIRWISE_ID_SWAP_CANDIDATE,
    )
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert swaps[0].track_ids == ("1", "2")
    assert swaps[0].evidence["lineage_context"] == "fusion_co_parents"


def test_division_context_any_improvement_below_warn_gates_abstains() -> None:
    # Siblings far apart (distance ratio > 5) whose swapped assignment
    # improves with ratio ~= 0.68 -- above the 0.5 WARN/ambiguous ratio
    # gate, so an unrelated pair stays silent (control below), but in a
    # division context any improvement abstains.
    tracks: dict[str, list[tuple[Any, ...]]] = {
        "2": [(0, 0.0, 0.0), (1, 10.0, 0.0), (2, 10.5, 2.0)],
        "3": [(0, 30.0, 10.0), (1, 20.0, 10.0), (2, 19.5, 8.0)],
    }
    swaps = _by_rule(
        _issues(tracks, parents={"2": "1", "3": "1"}),
        RULE_PAIRWISE_ID_SWAP_CANDIDATE,
    )
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert "context_improvement_below_warn_gates" in swaps[0].evidence["reasons"]
    assert 0.5 < swaps[0].evidence["improvement_ratio"] < 1.0
    assert _by_rule(_issues(tracks), RULE_PAIRWISE_ID_SWAP_CANDIDATE) == []


def test_swap_candidates_can_be_disabled() -> None:
    issues = _issues(
        _pair((3.0, 2.5), (3.0, -2.5), swap_frame=8),
        AuditConfig(enable_swap_candidates=False),
    )
    assert _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE) == []


def test_user_margin_gate_demotes_warn_to_undetermined() -> None:
    issues = _issues(
        _pair((3.0, 2.5), (3.0, -2.5), swap_frame=8),
        AuditConfig(swap_min_margin=10000.0),
    )
    swaps = _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.UNDETERMINED
    assert "ambiguous_improvement_below_margin_gate" in swaps[0].evidence["reasons"]


def test_results_are_deterministic_and_sorted() -> None:
    tracks = _pair((3.0, 2.5), (3.0, -2.5), swap_frame=8)
    first = _issues(tracks)
    second = _issues(tracks)
    assert [issue.model_dump() for issue in first] == [
        issue.model_dump() for issue in second
    ]
    keys = [
        (issue.sequence_id, issue.rule_id, issue.track_ids, issue.frame_range)
        for issue in first
    ]
    assert keys == sorted(keys, key=lambda key: (key[0], key[1], key[2], key[3] or (-1, -1)))


def test_invalid_threshold_configuration_raises() -> None:
    with pytest.raises(ValueError, match="speed_ratio_gate"):
        MotionConfig(speed_ratio_gate=0.0)
    tracks = {"10": _linear(range(6), (0.0, 0.0), (1.0, 0.0))}
    with pytest.raises(ValueError, match="swap_improvement_ratio"):
        _issues(tracks, AuditConfig(swap_improvement_ratio=1.5))
    with pytest.raises(ValueError, match="absolute_speed_limit"):
        _issues(tracks, AuditConfig(absolute_speed_limit=-1.0))


# ---------------------------------------------------------------------------
# Candidate pruning equivalence (A6 performance fix, semantics unchanged)
#
# The production swap check prunes pair transitions that provably cannot
# classify (residual bound for margin, encounter bound for abstention)
# and computes the noise-floor quartile from per-tracklet residual
# components.  The brute-force reference below evaluates *every* pair at
# *every* common frame with the section 9.4 formulas and the same
# grouping/suppression rules, with no pruning; the pruned implementation
# must produce byte-identical swap evidence on every scene.
# ---------------------------------------------------------------------------


def _brute_force_swap_issues(
    tracks: dict[str, list[tuple[Any, ...]]],
    config: AuditConfig | None = None,
    motion_config: MotionConfig | None = None,
    parents: dict[str, str | list[str]] | None = None,
) -> list[tuple[Any, ...]]:
    config = config or AuditConfig()
    motion = motion_config or MotionConfig()
    if not config.enable_swap_candidates:
        return []
    dims = {
        tid: (3 if points and all(len(p) > 3 for p in points) else 2)
        for tid, points in tracks.items()
    }
    by_frame = {tid: {p[0]: p for p in points} for tid, points in tracks.items()}
    index_of = {
        tid: {p[0]: i for i, p in enumerate(points)} for tid, points in tracks.items()
    }

    def pos(point: tuple[Any, ...], dimensions: int) -> tuple[float, ...]:
        return tuple(point[1 : 1 + dimensions])

    def dist(a: tuple[float, ...], b: tuple[float, ...]) -> float:
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))

    def dist2(a: tuple[float, ...], b: tuple[float, ...]) -> float:
        return sum((x - y) ** 2 for x, y in zip(a, b, strict=True))

    # Declared division/fusion context, same definition as production:
    # parent_child > siblings > fusion_co_parents.
    parents_of: dict[str, set[str]] = {}
    for tid in tracks:
        declared = (parents or {}).get(tid)
        parents_of[tid] = (
            set(declared) if isinstance(declared, list) else ({declared} if declared else set())
        )

    def lineage_context(tid_a: str, tid_b: str) -> str | None:
        if tid_a in parents_of[tid_b] or tid_b in parents_of[tid_a]:
            return "parent_child"
        if parents_of[tid_a] & parents_of[tid_b]:
            return "siblings"
        if any(
            len(declared) >= 2 and tid_a in declared and tid_b in declared
            for declared in parents_of.values()
        ):
            return "fusion_co_parents"
        return None

    # transition: (frame, distance_ratio, same_cost, swap_cost, insufficient,
    #              lineage_context)
    transitions_by_pair: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    all_same: list[float] = []
    track_ids = sorted(tracks, key=lambda tid: (int(tid), tid))
    for i, tid_a in enumerate(track_ids):
        for tid_b in track_ids[i + 1 :]:
            context = lineage_context(tid_a, tid_b)
            dimensions = 3 if dims[tid_a] == 3 and dims[tid_b] == 3 else 2
            transitions: list[tuple[Any, ...]] = []
            for frame in sorted(set(by_frame[tid_a]) & set(by_frame[tid_b])):
                if frame + 1 not in by_frame[tid_a] or frame + 1 not in by_frame[tid_b]:
                    continue
                a_now, a_next = by_frame[tid_a][frame], by_frame[tid_a][frame + 1]
                b_now, b_next = by_frame[tid_b][frame], by_frame[tid_b][frame + 1]
                d_frame = dist(pos(a_now, dimensions), pos(b_now, dimensions))
                d_next = dist(pos(a_next, dimensions), pos(b_next, dimensions))
                mean_step = (
                    dist(pos(a_now, dimensions), pos(a_next, dimensions))
                    + dist(pos(b_now, dimensions), pos(b_next, dimensions))
                ) / 2.0
                min_distance = min(d_frame, d_next)
                if mean_step > 0:
                    ratio = min_distance / mean_step
                else:
                    ratio = 0.0 if min_distance == 0 else math.inf
                pos_a, pos_b = index_of[tid_a][frame], index_of[tid_b][frame]
                if pos_a == 0 or pos_b == 0:
                    transitions.append((frame, ratio, None, None, True, context))
                    continue
                a_prev = tracks[tid_a][pos_a - 1]
                b_prev = tracks[tid_b][pos_b - 1]
                dt_hist_a, dt_hist_b = frame - a_prev[0], frame - b_prev[0]
                if dt_hist_a <= 0 or dt_hist_b <= 0:
                    transitions.append((frame, ratio, None, None, True, context))
                    continue

                def predict(
                    prev: tuple[Any, ...],
                    now: tuple[Any, ...],
                    dt_hist: float,
                    dimensions: int = dimensions,
                ) -> tuple[float, ...]:
                    scale = 1.0 / dt_hist
                    return tuple(
                        n + scale * (n - p)
                        for p, n in zip(
                            pos(prev, dimensions), pos(now, dimensions), strict=True
                        )
                    )

                pred_a = predict(a_prev, a_now, dt_hist_a)
                pred_b = predict(b_prev, b_now, dt_hist_b)
                same = dist2(pred_a, pos(a_next, dimensions)) + dist2(
                    pred_b, pos(b_next, dimensions)
                )
                swap = dist2(pred_a, pos(b_next, dimensions)) + dist2(
                    pred_b, pos(a_next, dimensions)
                )
                transitions.append((frame, ratio, same, swap, False, context))
                all_same.append(same)
            if transitions:
                transitions_by_pair[(tid_a, tid_b)] = transitions

    if len(all_same) >= motion.swap_min_transitions_for_noise:
        ordered = sorted(all_same)
        quartile = ordered[len(ordered) // 4]
        noise_floor = (
            motion.swap_noise_factor * quartile if quartile > 0 else motion.swap_margin_floor
        )
    else:
        noise_floor = motion.swap_margin_floor
    margin_threshold = max(config.swap_min_margin, noise_floor)

    def classify(t: tuple[Any, ...]) -> str | None:
        _frame, ratio, same, swap, insufficient, context = t
        margin = None if same is None else same - swap
        improvement = None if same is None or same <= 0 else swap / same
        if (
            margin is not None
            and improvement is not None
            and improvement <= config.swap_improvement_ratio
            and margin >= margin_threshold
        ):
            return "warn"
        approach_gate = max(
            motion.encounter_distance_ratio, motion.approach_distance_ratio
        )
        approach = ratio <= approach_gate
        if (
            ratio <= motion.encounter_distance_ratio
            or (
                margin is not None
                and improvement is not None
                and margin > 0
                and improvement <= config.swap_improvement_ratio
            )
            or (insufficient and approach)
            or (
                context is not None
                and (
                    approach
                    or (
                        margin is not None
                        and improvement is not None
                        and margin > 0
                        and improvement < 1
                    )
                )
            )
        ):
            return "undetermined"
        return None

    expected: list[tuple[Any, ...]] = []
    for (tid_a, tid_b), transitions in transitions_by_pair.items():
        runs: list[tuple[str, list[tuple[Any, ...]]]] = []
        for transition in transitions:
            kind = classify(transition)
            if kind is None:
                continue
            if runs and runs[-1][0] == kind and transition[0] == runs[-1][1][-1][0] + 1:
                runs[-1][1].append(transition)
            else:
                runs.append((kind, [transition]))
        warn_spans = [(run[0][0], run[-1][0] + 1) for kind, run in runs if kind == "warn"]
        for kind, run in runs:
            if kind == "undetermined" and any(
                run[0][0] <= warn_end + 1 and warn_start - 1 <= run[-1][0] + 1
                for warn_start, warn_end in warn_spans
            ):
                continue
            evaluated = [t for t in run if t[2] is not None]
            if evaluated:
                representative = max(evaluated, key=lambda t: t[2] - t[3])
            else:
                representative = min(run, key=lambda t: t[1])
            frame, ratio, same, swap, _insufficient, _context = representative
            reasons: list[str] = []
            if kind == "warn":
                reasons.append("swapped_assignment_more_consistent")
            else:
                approach_gate = max(
                    motion.encounter_distance_ratio, motion.approach_distance_ratio
                )
                if any(t[4] for t in run):
                    reasons.append("insufficient_history")
                if any(
                    t[4] and motion.encounter_distance_ratio < t[1] <= approach_gate
                    for t in run
                ):
                    reasons.append("insufficient_history_approach")
                if any(t[1] <= motion.encounter_distance_ratio for t in run):
                    reasons.append("close_encounter")
                if any(t[5] is not None for t in run):
                    reasons.append("division_or_fusion_context")
                if any(
                    t[2] is not None
                    and t[2] - t[3] > 0
                    and t[2] > 0
                    and t[3] / t[2] <= config.swap_improvement_ratio
                    for t in run
                ):
                    reasons.append("ambiguous_improvement_below_margin_gate")
                elif any(
                    t[5] is not None
                    and t[2] is not None
                    and t[2] - t[3] > 0
                    and t[2] > 0
                    and t[3] / t[2] < 1
                    for t in run
                ):
                    reasons.append("context_improvement_below_warn_gates")
            expected.append(
                (
                    tid_a,
                    tid_b,
                    (frame, frame + 1),
                    "WARN" if kind == "warn" else "UNDETERMINED",
                    None if same is None else same - swap,
                    same,
                    swap,
                    margin_threshold,
                    tuple(reasons),
                    len(run),
                    (run[0][0], run[-1][0] + 1),
                    ratio if math.isfinite(ratio) else None,
                    next((t[5] for t in run if t[5] is not None), None),
                )
            )
    return sorted(expected)


def _actual_swap_issues(issues: list[Issue]) -> list[tuple[Any, ...]]:
    return sorted(
        (
            issue.track_ids[0],
            issue.track_ids[1],
            issue.frame_range,
            issue.severity.value,
            issue.evidence["margin"],
            issue.evidence["same_cost"],
            issue.evidence["swap_cost"],
            issue.evidence["margin_threshold"],
            tuple(issue.evidence["reasons"]),
            issue.evidence["run_transitions"],
            tuple(issue.evidence["run_frame_range"]),
            issue.evidence["distance_ratio"],
            issue.evidence["lineage_context"],
        )
        for issue in _by_rule(issues, RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    )


def _random_scene(
    seed: int,
    n_tracks: int,
    n_frames: int,
    field: float,
    swaps: list[tuple[int, int, int]],
    z_tracks: frozenset[int] = frozenset(),
    late_starts: dict[int, int] | None = None,
) -> dict[str, list[tuple[Any, ...]]]:
    rng = random.Random(seed)
    underlying: dict[int, dict[int, tuple[float, float, float]]] = {}
    for tid in range(n_tracks):
        start_frame = (late_starts or {}).get(tid, 0)
        x, y, z = rng.uniform(0, field), rng.uniform(0, field), rng.uniform(0, field)
        vx, vy, vz = (rng.uniform(-3, 3) for _ in range(3))
        underlying[tid] = {
            frame: (
                x + vx * (frame - start_frame) + rng.gauss(0, 0.05),
                y + vy * (frame - start_frame) + rng.gauss(0, 0.05),
                z + vz * (frame - start_frame) + rng.gauss(0, 0.05),
            )
            for frame in range(start_frame, n_frames)
        }
    labelled = {tid: dict(points) for tid, points in underlying.items()}
    for tid_a, tid_b, swap_frame in swaps:
        for frame in range(swap_frame, n_frames):
            if frame in labelled[tid_a] and frame in labelled[tid_b]:
                labelled[tid_a][frame], labelled[tid_b][frame] = (
                    labelled[tid_b][frame],
                    labelled[tid_a][frame],
                )
    tracks: dict[str, list[tuple[Any, ...]]] = {}
    for tid, points in labelled.items():
        if tid in z_tracks:
            tracks[str(tid)] = [
                (frame, x, y, z) for frame, (x, y, z) in sorted(points.items())
            ]
        else:
            tracks[str(tid)] = [
                (frame, x, y) for frame, (x, y, _z) in sorted(points.items())
            ]
    return tracks


@pytest.mark.parametrize(
    ("seed", "n_tracks", "n_frames", "field", "swaps", "z_tracks", "late_starts"),
    [
        # Mixed 2D/3D pairs, late starts (insufficient history), two swaps.
        (1, 14, 22, 60.0, [(0, 1, 11), (2, 3, 15)], frozenset({4, 5, 6}), {7: 5, 8: 9}),
        # Dense small field: many close encounters / abstentions.
        (2, 20, 18, 25.0, [(0, 1, 9)], frozenset(), {3: 4}),
        # All-3D scene.
        (3, 10, 16, 40.0, [(0, 1, 8)], frozenset(range(10)), {}),
        # 70 tracks x 20 frames = 43,470 evaluated pair transitions,
        # above the NumPy pair-sum threshold for the noise quartile.
        (4, 70, 20, 200.0, [(0, 1, 10), (2, 3, 12)], frozenset({5, 6, 7, 8}), {}),
    ],
)
def test_pruned_swap_check_matches_brute_force(
    seed: int,
    n_tracks: int,
    n_frames: int,
    field: float,
    swaps: list[tuple[int, int, int]],
    z_tracks: frozenset[int],
    late_starts: dict[int, int],
) -> None:
    tracks = _random_scene(seed, n_tracks, n_frames, field, swaps, z_tracks, late_starts)
    assert _actual_swap_issues(_issues(tracks)) == _brute_force_swap_issues(tracks)


def test_pruned_swap_check_matches_brute_force_custom_thresholds() -> None:
    tracks = _random_scene(
        5, 16, 20, 50.0, [(0, 1, 10)], frozenset({4, 5}), {6: 3}
    )
    config = AuditConfig(swap_min_margin=2.0, swap_improvement_ratio=0.8)
    motion = MotionConfig(encounter_distance_ratio=0.6, swap_noise_factor=5.0)
    assert _actual_swap_issues(_issues(tracks, config, motion)) == _brute_force_swap_issues(
        tracks, config, motion
    )


def test_parallel_lane_swap_far_apart_is_not_pruned() -> None:
    # Two lanes 50 units apart exchange labels: inter-track distance is
    # large at every frame, so distance-only pruning would drop the
    # pair; the residual bound retains it (residuals ~ lane separation).
    tracks: dict[str, list[tuple[Any, ...]]] = {"10": [], "11": []}
    for frame in range(16):
        lane_a, lane_b = (2.0 * frame, 0.0), (2.0 * frame, 50.0)
        labelled_a, labelled_b = (lane_b, lane_a) if frame >= 10 else (lane_a, lane_b)
        tracks["10"].append((frame, *labelled_a))
        tracks["11"].append((frame, *labelled_b))
    for filler in range(10):  # distant fillers: noise-floor sample volume
        tracks[str(20 + filler)] = [
            (frame, 3.0 * frame, 200.0 + 40.0 * filler) for frame in range(16)
        ]
    swaps = _by_rule(_issues(tracks), RULE_PAIRWISE_ID_SWAP_CANDIDATE)
    assert len(swaps) == 1
    assert swaps[0].severity is Severity.WARN
    assert swaps[0].track_ids == ("10", "11")
    assert swaps[0].frame_range == (9, 10)
    assert swaps[0].evidence["distance_at_next_frame"] == pytest.approx(50.0)
    assert _actual_swap_issues(_issues(tracks)) == _brute_force_swap_issues(tracks)


def test_pruned_swap_check_matches_brute_force_division_context() -> None:
    # Division/fusion-context and insufficient-history-approach abstentions
    # must survive candidate pruning exactly (approach radius included).
    tracks = _division_sibling_crossing()
    tracks["20"] = _linear(range(6), (0.0, 100.0), (2.0, 0.0), noise=False)
    tracks["21"] = _linear(range(4, 10), (8.0, 101.2), (2.0, 0.0), noise=False)
    parents: dict[str, str | list[str]] = {"2": "1", "3": "1"}
    assert _actual_swap_issues(_issues(tracks, parents=parents)) == (
        _brute_force_swap_issues(tracks, parents=parents)
    )
