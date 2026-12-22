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
) -> Any:
    """Build a NormalizedSequenceSet from {track_id: [(frame, x, y[, z]), ...]}."""
    rows: list[dict[str, Any]] = []
    has_z = any(len(point) > 3 for points in tracks.values() for point in points)
    for track_id, points in tracks.items():
        for point in points:
            frame, x, y = point[0], point[1], point[2]
            row: dict[str, Any] = {
                "frame": frame,
                "track_id": track_id,
                "x": x,
                "y": y,
                "z": point[3] if len(point) > 3 else None,
                "timestamp": (timestamps or {}).get((track_id, frame)),
            }
            rows.append(row)
    column_map = ColumnMap(
        frame="frame",
        track_id="track_id",
        x="x",
        y="y",
        z="z" if has_z else None,
        timestamp="timestamp" if timestamps else None,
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
) -> list[Issue]:
    return run_motion_rules(
        _normalized(tracks, timestamps=timestamps), config, motion_config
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
