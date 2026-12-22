"""Deterministic synthetic lineage fixtures for CellLineage (P061-T003).

Spec anchors: PROJECT_BOOK.md section 9.1/9.2 (normalized rows and hard
structural invariants), 9.3/9.4 (motion and pairwise ID-swap candidate,
including the unobservable-swap abstention boundary), 10.1 (CSV example
columns) and 12.1/12.2 (500 fixed-seed fixtures, four injected anomaly
classes, clean negatives, unobservable smooth swaps, dev/holdout split).

Design notes
------------
* Pure and deterministic: ``generate_fixtures(seed, count)`` depends only on
  its arguments.  The same seed produces byte-identical canonical JSON.
  Only the standard library is used (NumPy is allowed by the plan but not
  needed here), and nothing from the core rule implementation is imported,
  so the fixtures and their truth labels stay independent of the rules
  they will be used to evaluate.
* Each fixture is one sequence (``sequence_id`` == ``fixture_id``) with
  1-12 tracklets.  Rows carry the normalized columns of section 9.1/10.1:
  ``sequence_id, frame, track_id, x, y, z, timestamp, parent_track_id,
  event, confidence, area, mean_intensity``.
* Exactly one primary injection per non-clean fixture, recorded as a truth
  label with category, subtype, expected rule ids, track ids and frame
  range.  Clean fixtures carry a single ``clean`` label and no expected
  issue.  Unobservable swaps carry an ``unobservable_swap`` label whose
  expected outcome is abstention (``UNDETERMINED``), never a confirmed
  swap (section 9.4).
* Split rule: a fixture is ``holdout`` iff its numeric fixture id is a
  multiple of 5 (20% holdout, 80% dev).  Ids are assigned in stratified
  blocks of 50 (each block carries every category in proportion, shuffled
  within the block), so every category and subtype is represented in
  holdout in roughly its overall proportion.  Holdout truth is generated,
  never hand-edited (plan section 7.2).
* Gap semantics: ``MAX_GAP_FRAMES = 2`` missing frames are allowed
  (adjacent observed frame difference <= 3).  Injected time gaps miss
  4-9 frames (difference >= 5), i.e. beyond ``max_gap_frames + 1``
  (section 9.2).  The value is recorded in the manifest so rule
  configuration and fixture generation cannot silently drift apart.
* The ``time_gap`` category is the section 12.1 time-discontinuity class
  (time break / reversal, FR-05): besides the two gap subtypes it carries
  ``timestamp_reversal`` fixtures whose target tracklet timestamp rises
  to a peak frame and then strictly decreases to the end of the track
  (a full-track reversal is the peak-at-first-frame case), with no frame
  gap.  Every adjacent pair after the peak violates strict timestamp
  increase, so the expected issue set is exactly those pairs.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "BASE_CATEGORY_COUNTS",
    "CATEGORIES",
    "DEFAULT_FIXTURE_COUNT",
    "DEFAULT_SEED",
    "GENERATOR_VERSION",
    "HOLDOUT_MODULUS",
    "INJECTED_CATEGORIES",
    "MAX_GAP_FRAMES",
    "SUBTYPE_WEIGHTS",
    "Fixture",
    "TruthLabel",
    "build_manifest",
    "canonical_payload",
    "generate_fixtures",
    "is_holdout_id",
    "main",
    "payload_sha256",
    "write_fixtures_jsonl",
    "write_manifest",
]

GENERATOR_VERSION = "1.1.0"
DEFAULT_SEED = 20261129
DEFAULT_FIXTURE_COUNT = 500
MAX_GAP_FRAMES = 2
HOLDOUT_MODULUS = 5

# Category allocation for the frozen 500-fixture benchmark (section 12.1).
# Other counts scale these weights by largest remainder.
BASE_CATEGORY_COUNTS: dict[str, int] = {
    "clean": 140,
    "duplicate": 70,
    "parent_division": 90,
    "time_gap": 70,
    "observable_swap": 80,
    "unobservable_swap": 50,
}
CATEGORIES: tuple[str, ...] = tuple(BASE_CATEGORY_COUNTS)
# The four injected anomaly classes of section 12.1, in spec order.
INJECTED_CATEGORIES: tuple[str, ...] = (
    "duplicate",
    "parent_division",
    "time_gap",
    "observable_swap",
)

SUBTYPE_WEIGHTS: dict[str, dict[str, int]] = {
    "clean": {
        "fast_migration": 20,
        "local_acceleration": 20,
        "normal_division": 20,
        "enter_leave": 20,
        "allowed_gap": 20,
        "multi_scale": 20,
        "close_crossing_clean": 20,
    },
    "duplicate": {
        "exact_duplicate": 35,
        "same_frame_offset": 35,
    },
    "parent_division": {
        "parent_not_found": 18,
        "parent_time_order": 18,
        "division_count": 18,
        "lineage_cycle": 18,
        "multiple_parents": 18,
    },
    "time_gap": {
        "internal_gap": 23,
        "gap_after_division": 23,
        "timestamp_reversal": 24,
    },
    "observable_swap": {
        "crossing_turn": 40,
        "parallel_lane_jump": 20,
        "head_on_swap": 20,
    },
    "unobservable_swap": {
        "shallow_crossing": 30,
        "co_moving_tiny_offset": 20,
    },
}

RULE_DUPLICATE_NODE = "STRUCT.DUPLICATE_NODE"
RULE_DUPLICATE_TRACK_FRAME = "STRUCT.DUPLICATE_TRACK_FRAME"
RULE_INCONSISTENT_PARENT = "STRUCT.INCONSISTENT_PARENT"
RULE_PARENT_NOT_FOUND = "STRUCT.PARENT_NOT_FOUND"
RULE_PARENT_TIME_ORDER = "STRUCT.PARENT_TIME_ORDER"
RULE_MULTIPLE_PARENTS = "STRUCT.MULTIPLE_PARENTS"
RULE_LINEAGE_CYCLE = "STRUCT.LINEAGE_CYCLE"
RULE_DIVISION_COUNT = "STRUCT.DIVISION_COUNT"
RULE_GAP_EXCEEDED = "TIME.GAP_EXCEEDED"
RULE_TIMESTAMP_REVERSAL = "TIME.TIMESTAMP_REVERSAL"
RULE_SWAP_CANDIDATE = "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"

_MISSING_PARENT_ID = "999"


def is_holdout_id(fixture_id: str) -> bool:
    """Deterministic dev/holdout rule: numeric id multiple of 5 = holdout."""
    numeric = int(fixture_id.rsplit("-", 1)[-1])
    return numeric % HOLDOUT_MODULUS == 0


@dataclass(frozen=True)
class TruthLabel:
    """Ground-truth label for one fixture (one primary injection)."""

    category: str
    subtype: str
    rule_ids: tuple[str, ...]
    track_ids: tuple[str, ...]
    frame_range: tuple[int, int] | None
    expected_severity: str  # ERROR | WARN | UNDETERMINED | NONE (clean)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "subtype": self.subtype,
            "rule_ids": list(self.rule_ids),
            "track_ids": list(self.track_ids),
            "frame_range": list(self.frame_range) if self.frame_range else None,
            "expected_severity": self.expected_severity,
            "details": copy.deepcopy(self.details),
        }


@dataclass(frozen=True)
class Fixture:
    fixture_id: str
    sequence_id: str
    split: str  # "dev" | "holdout"
    category: str
    subtype: str
    rows: tuple[dict[str, Any], ...]
    truth: tuple[TruthLabel, ...]

    @property
    def track_ids(self) -> tuple[str, ...]:
        seen: list[str] = []
        for row in self.rows:
            if row["track_id"] not in seen:
                seen.append(row["track_id"])
        return tuple(sorted(seen, key=_track_sort_key))

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "sequence_id": self.sequence_id,
            "split": self.split,
            "category": self.category,
            "subtype": self.subtype,
            # Row values are immutable primitives, so a per-row shallow
            # copy is a full copy (and far faster than deepcopy).
            "rows": [dict(row) for row in self.rows],
            "truth": [label.to_dict() for label in self.truth],
        }


def _track_sort_key(track_id: str) -> tuple[int, str]:
    try:
        return (int(track_id), track_id)
    except ValueError:
        return (10**9, track_id)


def _round4(value: float) -> float:
    rounded = round(float(value), 4)
    return 0.0 if rounded == 0 else rounded


def _allocate(total: int, weights: dict[str, int]) -> dict[str, int]:
    """Largest-remainder allocation of ``total`` across ``weights``."""
    if total < 0:
        raise ValueError("total must be non-negative")
    weight_sum = sum(weights.values())
    exact = {k: total * w / weight_sum for k, w in weights.items()}
    result = {k: int(math.floor(v)) for k, v in exact.items()}
    remainder = total - sum(result.values())
    keys = list(weights)
    order = sorted(keys, key=lambda k: (-(exact[k] - result[k]), keys.index(k)))
    for key in order[:remainder]:
        result[key] += 1
    return result


# ---------------------------------------------------------------------------
# Track construction helpers
# ---------------------------------------------------------------------------


@dataclass
class _Track:
    track_id: str
    frames: list[int]
    positions: list[tuple[float, float]]
    # Either one parent for every row, None, or one value per frame
    # (the per-frame form is only used for the multiple-parents injection).
    parent: str | None | Sequence[str | None] = None
    event_last: str | None = None
    area_base: float = 26.0
    area_end: float | None = None
    z_base: float = 0.0
    z_vel: float = 0.0
    # Optional per-frame timestamps; None renders the default frame * 0.5.
    # Only the timestamp-reversal injection overrides them.
    timestamps: list[float] | None = None


class _Builder:
    """Collects tracks for one fixture and renders normalized rows."""

    def __init__(self, rng: random.Random, use_z: bool) -> None:
        self._rng = rng
        self._use_z = use_z
        self._next_id = 10
        self.tracks: list[_Track] = []
        # Duplicate-injection intents, materialized after rendering.
        self.extra_rows: list[dict[str, Any]] = []

    def add(
        self,
        frames: Sequence[int],
        positions: Sequence[tuple[float, float]],
        parent: str | None | Sequence[str | None] = None,
        event_last: str | None = None,
        area_base: float | None = None,
        area_end: float | None = None,
        z_base: float | None = None,
        z_vel: float = 0.0,
        timestamps: Sequence[float] | None = None,
    ) -> str:
        if len(frames) != len(positions) or not frames:
            raise ValueError("frames/positions length mismatch")
        if timestamps is not None and len(timestamps) != len(frames):
            raise ValueError("frames/timestamps length mismatch")
        track_id = str(self._next_id)
        self._next_id += 1
        self.tracks.append(
            _Track(
                track_id=track_id,
                frames=list(frames),
                positions=list(positions),
                parent=parent,
                event_last=event_last,
                area_base=area_base if area_base is not None else self._rng.uniform(20.0, 34.0),
                area_end=area_end,
                z_base=z_base if z_base is not None else self._rng.uniform(0.0, 12.0),
                z_vel=z_vel,
                timestamps=list(timestamps) if timestamps is not None else None,
            )
        )
        return track_id

    def rows(self, sequence_id: str) -> list[dict[str, Any]]:
        rng = self._rng
        rendered: list[tuple[tuple[int, int], dict[str, Any]]] = []
        for track in self.tracks:
            n = len(track.frames)
            for i, (frame, (x, y)) in enumerate(zip(track.frames, track.positions, strict=True)):
                if isinstance(track.parent, list):
                    parent = track.parent[i]
                else:
                    parent = track.parent
                if track.area_end is not None and n > 1:
                    area = track.area_base + (track.area_end - track.area_base) * i / (n - 1)
                else:
                    area = track.area_base
                area *= 1.0 + rng.gauss(0.0, 0.02)
                row = {
                    "sequence_id": sequence_id,
                    "frame": int(frame),
                    "track_id": track.track_id,
                    "x": _round4(x),
                    "y": _round4(y),
                    "z": _round4(track.z_base + track.z_vel * (frame - track.frames[0]))
                    if self._use_z
                    else None,
                    "timestamp": _round4(
                        track.timestamps[i]
                        if track.timestamps is not None
                        else frame * 0.5
                    ),
                    "parent_track_id": parent,
                    "event": track.event_last if i == n - 1 else None,
                    "confidence": _round4(min(0.99, max(0.80, rng.gauss(0.93, 0.03)))),
                    "area": _round4(area),
                    "mean_intensity": _round4(min(0.99, max(0.50, rng.gauss(0.80, 0.05)))),
                }
                rendered.append(((frame, int(track.track_id)), row))
        rendered.sort(key=lambda item: item[0])
        return [row for _, row in rendered]


def _linear_positions(
    rng: random.Random,
    start: tuple[float, float],
    velocity: tuple[float, float],
    rel_times: Sequence[float],
    sigma: float = 0.05,
) -> list[tuple[float, float]]:
    return [
        (
            start[0] + velocity[0] * t + rng.gauss(0.0, sigma),
            start[1] + velocity[1] * t + rng.gauss(0.0, sigma),
        )
        for t in rel_times
    ]


def _frames(start: int, count: int, missing: Iterable[int] = ()) -> list[int]:
    missing_set = set(missing)
    return [f for f in range(start, start + count) if f not in missing_set]


def _background_tracks(builder: _Builder, rng: random.Random, count: int) -> None:
    """Clean, spatially separated background tracklets.

    They live in y-bands far from the core tracks (core y is roughly
    60-170) so they cannot create accidental close encounters, motion
    outliers or parent relations.
    """
    for i in range(count):
        n = rng.randint(10, 20)
        start_frame = rng.randint(0, 5)
        start = (rng.uniform(15.0, 70.0), 235.0 + 30.0 * i + rng.uniform(-4.0, 4.0))
        velocity = (rng.uniform(0.5, 1.6), rng.uniform(-0.15, 0.15))
        frames = _frames(start_frame, n)
        positions = _linear_positions(
            rng, start, velocity, [f - start_frame for f in frames], sigma=0.05
        )
        builder.add(frames, positions)


def _background_count(rng: random.Random, core_tracks: int) -> int:
    choice = rng.choice([0, 0, 1, 1, 2, 2, 3, 3, 4, 5, 6])
    return max(0, min(choice, 12 - core_tracks))


def _division_tracks(
    builder: _Builder,
    rng: random.Random,
    *,
    child_count: int,
    event: str | None,
    parent_start_frame: int = 0,
    child_gap: tuple[int, int] | None = None,
) -> tuple[str, list[str], int]:
    """Add a parent tracklet plus ``child_count`` children.

    Returns (parent_id, child_ids, parent_end_frame).  Children start the
    frame after the parent ends (strict time order, section 9.2).
    ``child_gap`` is (child_index, missing_count) for the gap injection.
    """
    parent_n = rng.randint(8, 12)
    parent_frames = _frames(parent_start_frame, parent_n)
    parent_start = (rng.uniform(30.0, 55.0), rng.uniform(90.0, 120.0))
    parent_vel = (rng.uniform(1.2, 2.0), rng.uniform(-0.3, 0.3))
    parent_positions = _linear_positions(
        rng, parent_start, parent_vel, [f - parent_start_frame for f in parent_frames]
    )
    parent_id = builder.add(
        parent_frames,
        parent_positions,
        event_last=event,
        area_base=rng.uniform(24.0, 30.0),
        area_end=rng.uniform(44.0, 54.0),
    )
    parent_end = parent_frames[-1]
    end_pos = (
        parent_start[0] + parent_vel[0] * (parent_n - 1),
        parent_start[1] + parent_vel[1] * (parent_n - 1),
    )
    child_ids: list[str] = []
    if child_count == 1:
        spread = [0.0]
    elif child_count == 2:
        spread = [-1.0, 1.0]
    else:
        spread = [-1.4, 0.0, 1.4]
    for idx in range(child_count):
        child_n = rng.randint(11, 16)
        child_start_frame = parent_end + 1
        missing: list[int] = []
        if child_gap is not None and child_gap[0] == idx:
            gap_start = child_start_frame + rng.randint(3, 4)
            missing = list(range(gap_start, gap_start + child_gap[1]))
            child_n += child_gap[1]
        frames = _frames(child_start_frame, child_n, missing)
        child_vel = (
            parent_vel[0] + rng.uniform(-0.2, 0.4),
            parent_vel[1] + spread[idx] * rng.uniform(0.6, 1.1),
        )
        child_start = (
            end_pos[0] + child_vel[0] + rng.uniform(-0.5, 0.5),
            end_pos[1] + child_vel[1] + spread[idx] * rng.uniform(1.0, 2.0),
        )
        positions = _linear_positions(
            rng, child_start, child_vel, [f - child_start_frame for f in frames]
        )
        child_ids.append(
            builder.add(frames, positions, parent=parent_id, area_base=rng.uniform(20.0, 27.0))
        )
    return parent_id, child_ids, parent_end


def _swap_costs(
    positions: dict[str, dict[int, tuple[float, float]]],
    track_a: str,
    track_b: str,
    swap_frame: int,
) -> tuple[float, float]:
    """Constant-velocity same/swap costs at the swap transition (9.4)."""

    def predict(track: str) -> tuple[float, float]:
        prev = positions[track][swap_frame - 2]
        last = positions[track][swap_frame - 1]
        return (2.0 * last[0] - prev[0], 2.0 * last[1] - prev[1])

    def dist2(p: tuple[float, float], q: tuple[float, float]) -> float:
        return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2

    pred_a, pred_b = predict(track_a), predict(track_b)
    actual_a = positions[track_a][swap_frame]
    actual_b = positions[track_b][swap_frame]
    same = dist2(pred_a, actual_a) + dist2(pred_b, actual_b)
    swap = dist2(pred_a, actual_b) + dist2(pred_b, actual_a)
    return same, swap


def _pair_tracks(
    builder: _Builder,
    rng: random.Random,
    *,
    start_frame: int,
    half_span: int,
    center: tuple[float, float],
    vel_a: tuple[float, float],
    vel_b: tuple[float, float],
    offset_a: tuple[float, float] = (0.0, 0.0),
    offset_b: tuple[float, float] = (0.0, 0.0),
    swap: bool,
    sigma: float = 0.05,
) -> tuple[str, str, int, float, float]:
    """Add two underlying trajectories, optionally exchanging ids.

    The crossing point sits half a frame before ``swap_frame`` so the two
    tracks never occupy identical coordinates in the same frame.  When
    ``swap`` is true, labelled track A follows underlying B from
    ``swap_frame`` onward and vice versa.
    """
    swap_frame = start_frame + half_span
    frames = list(range(start_frame, start_frame + 2 * half_span))
    rel = [f - swap_frame + 0.5 for f in frames]
    under_a = _linear_positions(
        rng, (center[0] + offset_a[0], center[1] + offset_a[1]), vel_a, rel, sigma=sigma
    )
    under_b = _linear_positions(
        rng, (center[0] + offset_b[0], center[1] + offset_b[1]), vel_b, rel, sigma=sigma
    )
    labelled_a: list[tuple[float, float]] = []
    labelled_b: list[tuple[float, float]] = []
    for i, frame in enumerate(frames):
        if swap and frame >= swap_frame:
            labelled_a.append(under_b[i])
            labelled_b.append(under_a[i])
        else:
            labelled_a.append(under_a[i])
            labelled_b.append(under_b[i])
    z_base = rng.uniform(0.0, 12.0)
    id_a = builder.add(frames, labelled_a, z_base=z_base)
    id_b = builder.add(frames, labelled_b, z_base=z_base)
    positions = {
        id_a: dict(zip(frames, labelled_a, strict=True)),
        id_b: dict(zip(frames, labelled_b, strict=True)),
    }
    same, swap_cost = _swap_costs(positions, id_a, id_b, swap_frame)
    return id_a, id_b, swap_frame, same, swap_cost


# ---------------------------------------------------------------------------
# Per-category constructors.  Each returns (builder, truth label).
# ---------------------------------------------------------------------------


def _clean_label(subtype: str, builder: _Builder) -> TruthLabel:
    track_ids = tuple(t.track_id for t in builder.tracks)
    frames = [f for t in builder.tracks for f in t.frames]
    return TruthLabel(
        category="clean",
        subtype=subtype,
        rule_ids=(),
        track_ids=track_ids,
        frame_range=(min(frames), max(frames)),
        expected_severity="NONE",
        details={"note": "clean negative; no issue expected"},
    )


def _make_clean(subtype: str, rng: random.Random) -> tuple[_Builder, TruthLabel]:
    builder = _Builder(rng, use_z=rng.random() < 0.3)
    if subtype == "fast_migration":
        # Fast but constant velocity: speed alone is not an error (9.3).
        for i in range(rng.randint(1, 2)):
            n = rng.randint(14, 22)
            angle = rng.uniform(-0.35, 0.35)
            speed = rng.uniform(5.5, 8.5)
            velocity = (speed * math.cos(angle), speed * math.sin(angle))
            start = (rng.uniform(8.0, 25.0), 85.0 + 40.0 * i + rng.uniform(-6.0, 6.0))
            frames = _frames(0, n)
            builder.add(frames, _linear_positions(rng, start, velocity, range(n), sigma=0.06))
    elif subtype == "local_acceleration":
        # Smooth speed modulation and gentle turning; no abrupt jump.
        for i in range(rng.randint(1, 2)):
            n = rng.randint(20, 28)
            base_speed = rng.uniform(1.8, 2.8)
            period = rng.uniform(14.0, 22.0)
            phase = rng.uniform(0.0, 6.28)
            angle = rng.uniform(-0.3, 0.3)
            turn = rng.uniform(-0.02, 0.02)
            pos = [rng.uniform(15.0, 35.0), 85.0 + 45.0 * i]
            positions = []
            for t in range(n):
                positions.append((pos[0] + rng.gauss(0.0, 0.05), pos[1] + rng.gauss(0.0, 0.05)))
                speed = base_speed * (1.0 + 0.55 * math.sin(6.2832 * t / period + phase))
                pos[0] += speed * math.cos(angle)
                pos[1] += speed * math.sin(angle)
                angle += turn
            builder.add(_frames(0, n), positions)
    elif subtype == "normal_division":
        # division_complete with exactly two children, or division_partial
        # with one or two children: both are legal (9.2 rule 7).
        if rng.random() < 0.25:
            _division_tracks(builder, rng, child_count=rng.randint(1, 2), event="division_partial")
        else:
            _division_tracks(builder, rng, child_count=2, event="division_complete")
    elif subtype == "enter_leave":
        # Tracklets entering late / leaving early, without parents.
        for i in range(rng.randint(2, 4)):
            start_frame = rng.choice([0, 0, 5, 9, 13])
            n = rng.randint(9, 18)
            start = (rng.uniform(5.0, 60.0), 70.0 + 28.0 * i + rng.uniform(-5.0, 5.0))
            velocity = (rng.uniform(1.0, 3.0), rng.uniform(-0.5, 0.5))
            frames = _frames(start_frame, n)
            builder.add(
                frames,
                _linear_positions(rng, start, velocity, [f - start_frame for f in frames]),
            )
    elif subtype == "allowed_gap":
        # 1-2 missing frames: within max_gap_frames, motion continues at
        # the same velocity so per-dt speed stays normal.
        for i in range(rng.randint(1, 3)):
            n = rng.randint(16, 24)
            gap_len = rng.randint(1, MAX_GAP_FRAMES)
            gap_start = rng.randint(4, n - 6)
            frames = _frames(0, n, missing=range(gap_start, gap_start + gap_len))
            start = (rng.uniform(15.0, 40.0), 75.0 + 32.0 * i)
            velocity = (rng.uniform(1.2, 2.6), rng.uniform(-0.4, 0.4))
            builder.add(frames, _linear_positions(rng, start, velocity, frames))
    elif subtype == "multi_scale":
        # Very different constant speeds side by side (0.3 to ~5 px/frame).
        speeds = [0.3, 0.8, 1.6, 3.2, 4.8, 2.2]
        rng.shuffle(speeds)
        for i, speed in enumerate(speeds[: rng.randint(4, 6)]):
            n = rng.randint(16, 24)
            angle = rng.uniform(-0.25, 0.25)
            velocity = (speed * math.cos(angle), speed * math.sin(angle))
            start = (rng.uniform(10.0, 35.0), 60.0 + 24.0 * i)
            frames = _frames(0, n)
            builder.add(frames, _linear_positions(rng, start, velocity, range(n), sigma=0.04))
    elif subtype == "close_crossing_clean":
        # A true crossing (identities continue straight) or close parallel
        # tracks: same-assignment cost is far below swap cost, so no swap
        # candidate may be reported.
        if rng.random() < 0.7:
            vx = rng.uniform(2.4, 3.6)
            vy = rng.uniform(2.0, 3.2)
            _pair_tracks(
                builder,
                rng,
                start_frame=rng.randint(1, 4),
                half_span=8,
                center=(115.0, 110.0),
                vel_a=(vx, vy),
                vel_b=(vx, -vy),
                swap=False,
            )
        else:
            vx = rng.uniform(1.8, 3.0)
            _pair_tracks(
                builder,
                rng,
                start_frame=rng.randint(1, 4),
                half_span=8,
                center=(80.0, 110.0),
                vel_a=(vx, 0.0),
                vel_b=(vx, 0.0),
                offset_a=(0.0, -1.5),
                offset_b=(0.0, 1.5),
                swap=False,
            )
    else:  # pragma: no cover - guarded by SUBTYPE_WEIGHTS
        raise ValueError(f"unknown clean subtype {subtype}")
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    return builder, _clean_label(subtype, builder)


def _make_duplicate(subtype: str, rng: random.Random) -> tuple[_Builder, TruthLabel]:
    builder = _Builder(rng, use_z=rng.random() < 0.3)
    if rng.random() < 0.2:
        _division_tracks(builder, rng, child_count=2, event="division_complete")
    else:
        for i in range(rng.randint(1, 2)):
            n = rng.randint(14, 22)
            start = (rng.uniform(15.0, 40.0), 90.0 + 38.0 * i)
            velocity = (rng.uniform(1.2, 2.8), rng.uniform(-0.5, 0.5))
            frames = _frames(0, n)
            builder.add(frames, _linear_positions(rng, start, velocity, range(n)))
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    # Duplicate one interior observation of the first core track.  The
    # extra row is materialized from the rendered original in
    # _finalize_duplicate; here we only record the intent.
    target = builder.tracks[0]
    idx = rng.randint(3, len(target.frames) - 4)
    frame = target.frames[idx]
    label = TruthLabel(
        category="duplicate",
        subtype=subtype,
        rule_ids=(RULE_DUPLICATE_NODE, RULE_DUPLICATE_TRACK_FRAME),
        track_ids=(target.track_id,),
        frame_range=(frame, frame),
        expected_severity="ERROR",
        details={"duplicated_frame": frame},
    )
    builder.extra_rows.append({"_duplicate_of": (target.track_id, frame), "_subtype": subtype})
    return builder, label


def _finalize_duplicate(
    builder: _Builder, rows: list[dict[str, Any]], rng: random.Random
) -> list[dict[str, Any]]:
    """Materialize the duplicate extra row from the rendered original."""
    intents = [r for r in builder.extra_rows if "_duplicate_of" in r]
    if not intents:
        return rows
    for intent in intents:
        track_id, frame = intent["_duplicate_of"]
        original = next(r for r in rows if r["track_id"] == track_id and r["frame"] == frame)
        duplicate = dict(original)
        if intent["_subtype"] == "same_frame_offset":
            angle = rng.uniform(0.0, 6.2832)
            magnitude = rng.uniform(0.8, 2.0)
            duplicate["x"] = _round4(duplicate["x"] + magnitude * math.cos(angle))
            duplicate["y"] = _round4(duplicate["y"] + magnitude * math.sin(angle))
        rows.append(duplicate)
    # Stable sort keeps the original ahead of its duplicate.
    rows.sort(key=lambda r: (r["frame"], int(r["track_id"])))
    return rows


def _make_parent_division(subtype: str, rng: random.Random) -> tuple[_Builder, TruthLabel]:
    builder = _Builder(rng, use_z=rng.random() < 0.3)
    if subtype == "parent_not_found":
        n = rng.randint(10, 16)
        start_frame = rng.randint(4, 8)
        frames = _frames(start_frame, n)
        start = (rng.uniform(30.0, 60.0), rng.uniform(90.0, 120.0))
        velocity = (rng.uniform(1.2, 2.4), rng.uniform(-0.4, 0.4))
        child_id = builder.add(
            frames,
            _linear_positions(rng, start, velocity, [f - start_frame for f in frames]),
            parent=_MISSING_PARENT_ID,
        )
        label = TruthLabel(
            category="parent_division",
            subtype=subtype,
            rule_ids=(RULE_PARENT_NOT_FOUND,),
            track_ids=(child_id, _MISSING_PARENT_ID),
            frame_range=(start_frame, start_frame),
            expected_severity="ERROR",
            details={"missing_parent_id": _MISSING_PARENT_ID},
        )
    elif subtype == "parent_time_order":
        parent_n = rng.randint(10, 14)
        parent_frames = _frames(0, parent_n)
        parent_start = (rng.uniform(25.0, 45.0), rng.uniform(90.0, 115.0))
        parent_vel = (rng.uniform(1.2, 2.0), rng.uniform(-0.3, 0.3))
        parent_id = builder.add(
            parent_frames,
            _linear_positions(rng, parent_start, parent_vel, range(parent_n)),
        )
        parent_end = parent_frames[-1]
        # Child starts before (or exactly when) the parent ends: violates
        # parent.end_frame < child.start_frame (9.2 rule 4).
        child_start_frame = parent_end - rng.randint(0, 3)
        child_n = rng.randint(10, 15)
        child_frames = _frames(child_start_frame, child_n)
        child_start = (
            parent_start[0] + parent_vel[0] * child_start_frame + rng.uniform(-1.0, 1.0),
            parent_start[1] + parent_vel[1] * child_start_frame + rng.uniform(2.0, 4.0),
        )
        child_vel = (parent_vel[0] + rng.uniform(0.0, 0.5), rng.uniform(0.4, 1.0))
        child_id = builder.add(
            child_frames,
            _linear_positions(
                rng, child_start, child_vel, [f - child_start_frame for f in child_frames]
            ),
            parent=parent_id,
        )
        label = TruthLabel(
            category="parent_division",
            subtype=subtype,
            rule_ids=(RULE_PARENT_TIME_ORDER,),
            track_ids=(parent_id, child_id),
            frame_range=(child_start_frame, parent_end),
            expected_severity="ERROR",
            details={"parent_end_frame": parent_end, "child_start_frame": child_start_frame},
        )
    elif subtype == "division_count":
        child_count = rng.choice([0, 1, 1, 3, 3])
        parent_id, child_ids, parent_end = _division_tracks(
            builder, rng, child_count=child_count, event="division_complete"
        )
        label = TruthLabel(
            category="parent_division",
            subtype=subtype,
            rule_ids=(RULE_DIVISION_COUNT,),
            track_ids=tuple([parent_id, *child_ids]),
            frame_range=(parent_end, parent_end),
            expected_severity="ERROR",
            details={"declared_event": "division_complete", "child_count": child_count},
        )
    elif subtype == "lineage_cycle":
        cycle_len = rng.choice([2, 2, 3])
        spans: list[tuple[int, int]] = []
        frame_cursor = 0
        pending: list[tuple[list[int], list[tuple[float, float]]]] = []
        for i in range(cycle_len):
            n = rng.randint(6, 9)
            frames = _frames(frame_cursor, n)
            spans.append((frames[0], frames[-1]))
            start = (rng.uniform(30.0, 55.0), 80.0 + 30.0 * i)
            velocity = (rng.uniform(1.0, 2.0), rng.uniform(-0.3, 0.3))
            pending.append((frames, _linear_positions(rng, start, velocity, range(n))))
            frame_cursor = frames[-1] + 1
        # Parents form a ring: track i's parent is track i-1 (cyclically).
        # Ids are assigned in add order, so precompute them.
        base_id = builder._next_id
        ids = [str(base_id + i) for i in range(cycle_len)]
        for i, (frames, positions) in enumerate(pending):
            builder.add(frames, positions, parent=ids[i - 1])
        label = TruthLabel(
            category="parent_division",
            subtype=subtype,
            rule_ids=(RULE_LINEAGE_CYCLE,),
            track_ids=tuple(ids),
            frame_range=(spans[0][0], spans[-1][1]),
            expected_severity="ERROR",
            details={
                "cycle_length": cycle_len,
                "note": "the closing edge also violates parent time order",
            },
        )
    elif subtype == "multiple_parents":
        parent_ids: list[str] = []
        for i in range(2):
            n = rng.randint(8, 11)
            frames = _frames(0, n)
            start = (rng.uniform(25.0, 45.0), 85.0 + 40.0 * i)
            velocity = (rng.uniform(1.2, 2.0), rng.uniform(-0.3, 0.3))
            parent_ids.append(
                builder.add(frames, _linear_positions(rng, start, velocity, range(n)))
            )
        parent_end = max(t.frames[-1] for t in builder.tracks)
        child_start_frame = parent_end + 1
        child_n = rng.randint(11, 15)
        child_frames = _frames(child_start_frame, child_n)
        # Alternate the declared parent between the two candidates: the
        # child claims two parents (unsupported fusion, 9.2 rule 5) and
        # its parent value is inconsistent within the tracklet (rule 2).
        parents = [parent_ids[i % 2] for i in range(child_n)]
        child_start = (rng.uniform(55.0, 75.0), rng.uniform(95.0, 115.0))
        child_vel = (rng.uniform(1.2, 2.2), rng.uniform(-0.4, 0.4))
        child_id = builder.add(
            child_frames,
            _linear_positions(
                rng, child_start, child_vel, [f - child_start_frame for f in child_frames]
            ),
            parent=parents,
        )
        label = TruthLabel(
            category="parent_division",
            subtype=subtype,
            rule_ids=(RULE_MULTIPLE_PARENTS, RULE_INCONSISTENT_PARENT),
            track_ids=tuple([child_id, *parent_ids]),
            frame_range=(child_start_frame, child_frames[-1]),
            expected_severity="ERROR",
            details={"parent_ids": parent_ids},
        )
    else:  # pragma: no cover
        raise ValueError(f"unknown parent_division subtype {subtype}")
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    return builder, label


def _make_timestamp_reversal(
    rng: random.Random,
) -> tuple[_Builder, TruthLabel]:
    """FR-05 injection: timestamp peaks, then strictly decreases.

    Frames are contiguous (no gap) and positions keep moving with frame;
    only the timestamp column runs backwards after the peak.  A peak at
    the first frame is a full-track reversal.  Because the decrease runs
    to the end of the track, no later segment has a distorted positive
    timestamp step.
    """
    builder = _Builder(rng, use_z=rng.random() < 0.3)
    n = rng.randint(14, 22)
    frames = _frames(0, n)
    peak = 0 if rng.random() < 0.4 else rng.randint(4, n - 6)
    step = 0.5
    base = n * step  # keep every rendered timestamp non-negative
    timestamps = [
        base + (i if i <= peak else 2 * peak - i) * step for i in range(n)
    ]
    start = (rng.uniform(15.0, 40.0), rng.uniform(85.0, 125.0))
    velocity = (rng.uniform(1.4, 2.8), rng.uniform(-0.5, 0.5))
    target_id = builder.add(
        frames,
        _linear_positions(rng, start, velocity, frames),
        timestamps=timestamps,
    )
    if rng.random() < 0.5:
        n2 = rng.randint(14, 20)
        frames2 = _frames(0, n2)
        start2 = (rng.uniform(15.0, 40.0), rng.uniform(140.0, 165.0))
        vel2 = (rng.uniform(1.0, 2.2), rng.uniform(-0.4, 0.4))
        builder.add(frames2, _linear_positions(rng, start2, vel2, range(n2)))
    violating = [[frames[i], frames[i + 1]] for i in range(peak, n - 1)]
    label = TruthLabel(
        category="time_gap",
        subtype="timestamp_reversal",
        rule_ids=(RULE_TIMESTAMP_REVERSAL,),
        track_ids=(target_id,),
        frame_range=(frames[peak], frames[-1]),
        expected_severity="ERROR",
        details={
            "peak_frame": frames[peak],
            "violating_frame_pairs": violating,
            "timestamps": [_round4(t) for t in timestamps],
        },
    )
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    return builder, label


def _make_time_gap(subtype: str, rng: random.Random) -> tuple[_Builder, TruthLabel]:
    if subtype == "timestamp_reversal":
        return _make_timestamp_reversal(rng)
    builder = _Builder(rng, use_z=rng.random() < 0.3)
    missing_count = rng.randint(4, 9)  # frame difference 5-10 > max_gap+1
    if subtype == "gap_after_division":
        gap_child = rng.randint(0, 1)
        _, child_ids, _ = _division_tracks(
            builder,
            rng,
            child_count=2,
            event="division_complete",
            child_gap=(gap_child, missing_count),
        )
        target_id = child_ids[gap_child]
        target = next(t for t in builder.tracks if t.track_id == target_id)
    elif rng.random() < 0.3:
        # internal_gap in a division parent, before it divides.
        parent_n = rng.randint(18, 24)
        gap_start = rng.randint(4, 7)
        frames = _frames(0, parent_n, missing=range(gap_start, gap_start + missing_count))
        start = (rng.uniform(20.0, 40.0), rng.uniform(90.0, 115.0))
        velocity = (rng.uniform(1.2, 2.2), rng.uniform(-0.3, 0.3))
        target_id = builder.add(
            frames,
            _linear_positions(rng, start, velocity, frames),
            event_last="division_complete",
            area_base=rng.uniform(24.0, 30.0),
            area_end=rng.uniform(44.0, 54.0),
        )
        parent_end = frames[-1]
        end_pos = (
            start[0] + velocity[0] * parent_end,
            start[1] + velocity[1] * parent_end,
        )
        for spread in (-1.0, 1.0):
            child_frames = _frames(parent_end + 1, rng.randint(10, 14))
            child_vel = (velocity[0], velocity[1] + spread * rng.uniform(0.6, 1.0))
            child_start = (end_pos[0] + child_vel[0], end_pos[1] + child_vel[1] + spread)
            builder.add(
                child_frames,
                _linear_positions(
                    rng,
                    child_start,
                    child_vel,
                    [f - child_frames[0] for f in child_frames],
                ),
                parent=target_id,
            )
        target = builder.tracks[0]
    else:
        span = rng.randint(22, 30)
        gap_start = rng.randint(5, span - missing_count - 6)
        frames = _frames(0, span, missing=range(gap_start, gap_start + missing_count))
        start = (rng.uniform(15.0, 40.0), rng.uniform(85.0, 125.0))
        velocity = (rng.uniform(1.4, 2.8), rng.uniform(-0.5, 0.5))
        target_id = builder.add(frames, _linear_positions(rng, start, velocity, frames))
        target = builder.tracks[0]
        if rng.random() < 0.5:
            n2 = rng.randint(14, 20)
            frames2 = _frames(0, n2)
            start2 = (rng.uniform(15.0, 40.0), rng.uniform(140.0, 165.0))
            vel2 = (rng.uniform(1.0, 2.2), rng.uniform(-0.4, 0.4))
            builder.add(frames2, _linear_positions(rng, start2, vel2, range(n2)))
    # Locate the injected gap from the target track's observed frames.
    gap_pair = next(
        (a, b)
        for a, b in zip(target.frames, target.frames[1:], strict=False)
        if b - a > MAX_GAP_FRAMES + 1
    )
    label = TruthLabel(
        category="time_gap",
        subtype=subtype,
        rule_ids=(RULE_GAP_EXCEEDED,),
        track_ids=(target_id,),
        frame_range=gap_pair,
        expected_severity="WARN",
        details={
            "missing_frames": gap_pair[1] - gap_pair[0] - 1,
            "max_gap_frames": MAX_GAP_FRAMES,
        },
    )
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    return builder, label


def _make_observable_swap(subtype: str, rng: random.Random) -> tuple[_Builder, TruthLabel]:
    builder = _Builder(rng, use_z=rng.random() < 0.25)
    if subtype == "crossing_turn":
        # Steep crossing; after the swap each labelled track turns sharply
        # while the swapped assignment stays straight (9.4).
        vx = rng.uniform(2.4, 3.6)
        vy = rng.uniform(2.2, 3.4)
        id_a, id_b, swap_frame, same, swap_cost = _pair_tracks(
            builder,
            rng,
            start_frame=rng.randint(1, 4),
            half_span=8,
            center=(115.0, 110.0),
            vel_a=(vx, vy),
            vel_b=(vx, -vy),
            swap=True,
        )
    elif subtype == "parallel_lane_jump":
        offset = rng.uniform(8.0, 16.0)
        vx = rng.uniform(2.0, 3.5)
        id_a, id_b, swap_frame, same, swap_cost = _pair_tracks(
            builder,
            rng,
            start_frame=rng.randint(1, 4),
            half_span=8,
            center=(80.0, 110.0),
            vel_a=(vx, 0.0),
            vel_b=(vx, 0.0),
            offset_a=(0.0, -offset / 2.0),
            offset_b=(0.0, offset / 2.0),
            swap=True,
        )
    elif subtype == "head_on_swap":
        offset = rng.uniform(3.0, 6.0)
        vx = rng.uniform(2.5, 3.5)
        id_a, id_b, swap_frame, same, swap_cost = _pair_tracks(
            builder,
            rng,
            start_frame=rng.randint(1, 4),
            half_span=8,
            center=(120.0, 110.0),
            vel_a=(vx, 0.0),
            vel_b=(-vx, 0.0),
            offset_a=(0.0, -offset / 2.0),
            offset_b=(0.0, offset / 2.0),
            swap=True,
        )
    else:  # pragma: no cover
        raise ValueError(f"unknown observable_swap subtype {subtype}")
    label = TruthLabel(
        category="observable_swap",
        subtype=subtype,
        rule_ids=(RULE_SWAP_CANDIDATE,),
        track_ids=tuple(sorted([id_a, id_b], key=_track_sort_key)),
        frame_range=(swap_frame - 1, swap_frame),
        expected_severity="WARN",
        details={
            "swap_frame": swap_frame,
            "same_cost": _round4(same),
            "swap_cost": _round4(swap_cost),
        },
    )
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    return builder, label


def _make_unobservable_swap(subtype: str, rng: random.Random) -> tuple[_Builder, TruthLabel]:
    builder = _Builder(rng, use_z=rng.random() < 0.25)
    if subtype == "shallow_crossing":
        # Velocities differ by far less than the observation noise: the
        # swapped assignment is not measurably better, so a coordinate-
        # only auditor must abstain (9.4 unidentifiability boundary).
        vx = rng.uniform(2.2, 3.2)
        vy = rng.uniform(0.03, 0.08)
        id_a, id_b, swap_frame, same, swap_cost = _pair_tracks(
            builder,
            rng,
            start_frame=rng.randint(1, 4),
            half_span=8,
            center=(115.0, 110.0),
            vel_a=(vx, vy),
            vel_b=(vx, -vy),
            swap=True,
            sigma=0.07,
        )
    elif subtype == "co_moving_tiny_offset":
        offset = rng.uniform(0.08, 0.20)
        vx = rng.uniform(1.8, 3.0)
        id_a, id_b, swap_frame, same, swap_cost = _pair_tracks(
            builder,
            rng,
            start_frame=rng.randint(1, 4),
            half_span=8,
            center=(85.0, 110.0),
            vel_a=(vx, 0.0),
            vel_b=(vx, 0.0),
            offset_a=(0.0, -offset / 2.0),
            offset_b=(0.0, offset / 2.0),
            swap=True,
            sigma=0.06,
        )
    else:  # pragma: no cover
        raise ValueError(f"unknown unobservable_swap subtype {subtype}")
    label = TruthLabel(
        category="unobservable_swap",
        subtype=subtype,
        rule_ids=(RULE_SWAP_CANDIDATE,),
        track_ids=tuple(sorted([id_a, id_b], key=_track_sort_key)),
        frame_range=(swap_frame - 1, swap_frame),
        expected_severity="UNDETERMINED",
        details={
            "swap_frame": swap_frame,
            "same_cost": _round4(same),
            "swap_cost": _round4(swap_cost),
            "note": "smooth swap; expected abstention, not detection",
        },
    )
    _background_tracks(builder, rng, _background_count(rng, len(builder.tracks)))
    return builder, label


_CONSTRUCTORS = {
    "clean": _make_clean,
    "duplicate": _make_duplicate,
    "parent_division": _make_parent_division,
    "time_gap": _make_time_gap,
    "observable_swap": _make_observable_swap,
    "unobservable_swap": _make_unobservable_swap,
}


def _plan(count: int) -> list[tuple[str, str]]:
    """Ordered (category, subtype) plan with stratified id assignment.

    The id range is cut into blocks of 50.  Each category contributes an
    as-even-as-possible share to every block (exactly proportional for
    the frozen 500), and items are shuffled within a block with a fixed
    plan seed that is independent of the fixture seed.  This keeps every
    category and subtype represented among the holdout ids (numeric id
    multiple of 5) in roughly its overall proportion; a plain quantile
    interleave would align periodically with the holdout modulus and
    could leave a whole category out of holdout.
    """
    category_counts = _allocate(count, BASE_CATEGORY_COUNTS)
    per_category: dict[str, list[str]] = {}
    for category in CATEGORIES:
        total = category_counts[category]
        subtype_counts = _allocate(total, SUBTYPE_WEIGHTS[category])
        # Round-robin subtypes so each block slice mixes subtypes.
        ordered: list[str] = []
        buckets = dict(subtype_counts)
        while len(ordered) < total:
            for subtype in SUBTYPE_WEIGHTS[category]:
                if buckets[subtype] > 0:
                    ordered.append(subtype)
                    buckets[subtype] -= 1
        per_category[category] = ordered
    block_size = 50 if count >= 50 else count
    block_count = math.ceil(count / block_size)
    plan: list[tuple[str, str]] = []
    for block in range(block_count):
        block_items: list[tuple[str, str]] = []
        for category in CATEGORIES:
            subtypes = per_category[category]
            total = len(subtypes)
            start = round(block * total / block_count)
            end = round((block + 1) * total / block_count)
            block_items.extend((category, s) for s in subtypes[start:end])
        random.Random(f"p061-plan:{count}:{block}").shuffle(block_items)
        plan.extend(block_items)
    return plan


def generate_fixtures(
    seed: int = DEFAULT_SEED, count: int = DEFAULT_FIXTURE_COUNT
) -> list[Fixture]:
    """Generate ``count`` deterministic synthetic fixtures.

    Pure function of (seed, count): repeated calls return fixtures whose
    canonical payload is byte-identical.
    """
    if count <= 0:
        raise ValueError("count must be positive")
    fixtures: list[Fixture] = []
    for position, (category, subtype) in enumerate(_plan(count), start=1):
        fixture_id = f"SYN-{position:04d}"
        rng = random.Random(f"p061:{seed}:{fixture_id}:{category}:{subtype}")
        builder, label = _CONSTRUCTORS[category](subtype, rng)
        rows = builder.rows(fixture_id)
        if category == "duplicate":
            rows = _finalize_duplicate(builder, rows, rng)
        track_count = len({row["track_id"] for row in rows})
        if not 1 <= track_count <= 12:
            raise AssertionError(f"{fixture_id}: tracklet count {track_count} outside 1-12")
        fixtures.append(
            Fixture(
                fixture_id=fixture_id,
                sequence_id=fixture_id,
                split="holdout" if is_holdout_id(fixture_id) else "dev",
                category=category,
                subtype=subtype,
                rows=tuple(rows),
                truth=(label,),
            )
        )
    return fixtures


def canonical_payload(fixtures: Sequence[Fixture], seed: int = DEFAULT_SEED) -> bytes:
    """Canonical JSON bytes for a fixture set (stable key order/spacing)."""
    payload = {
        "seed": seed,
        "generator_version": GENERATOR_VERSION,
        "fixtures": [fixture.to_dict() for fixture in fixtures],
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def payload_sha256(fixtures: Sequence[Fixture], seed: int = DEFAULT_SEED) -> str:
    return hashlib.sha256(canonical_payload(fixtures, seed)).hexdigest()


def build_manifest(fixtures: Sequence[Fixture], seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Manifest describing a generated fixture set (plan T003 evidence)."""
    by_category: dict[str, int] = {c: 0 for c in CATEGORIES}
    by_subtype: dict[str, int] = {}
    by_split_category: dict[str, dict[str, int]] = {
        "dev": {c: 0 for c in CATEGORIES},
        "holdout": {c: 0 for c in CATEGORIES},
    }
    for fixture in fixtures:
        by_category[fixture.category] += 1
        key = f"{fixture.category}/{fixture.subtype}"
        by_subtype[key] = by_subtype.get(key, 0) + 1
        by_split_category[fixture.split][fixture.category] += 1
    holdout_ids = [f.fixture_id for f in fixtures if f.split == "holdout"]
    dev_ids = [f.fixture_id for f in fixtures if f.split == "dev"]
    return {
        "schema": "celllineage.synthetic_manifest/1",
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "fixture_count": len(fixtures),
        "max_gap_frames": MAX_GAP_FRAMES,
        "split_rule": (
            "holdout iff numeric fixture id % 5 == 0 (20% holdout, 80% dev); "
            "ids assigned in stratified blocks of 50, shuffled within block"
        ),
        "dev_count": len(dev_ids),
        "holdout_count": len(holdout_ids),
        "dev_ids": dev_ids,
        "holdout_ids": holdout_ids,
        "counts_by_category": by_category,
        "injected_counts": {c: by_category[c] for c in INJECTED_CATEGORIES},
        "clean_count": by_category["clean"],
        "unobservable_count": by_category["unobservable_swap"],
        "counts_by_subtype": dict(sorted(by_subtype.items())),
        "counts_by_split_category": by_split_category,
        "total_detections": sum(len(f.rows) for f in fixtures),
        "sha256": payload_sha256(fixtures, seed),
        "sha256_scope": "canonical JSON payload of {seed, generator_version, fixtures}",
    }


def write_manifest(
    path: str | Path,
    seed: int = DEFAULT_SEED,
    count: int = DEFAULT_FIXTURE_COUNT,
) -> dict[str, Any]:
    fixtures = generate_fixtures(seed=seed, count=count)
    manifest = build_manifest(fixtures, seed=seed)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def write_fixtures_jsonl(
    path: str | Path,
    seed: int = DEFAULT_SEED,
    count: int = DEFAULT_FIXTURE_COUNT,
) -> dict[str, Any]:
    """Write one canonical JSON fixture per line; return the manifest."""
    fixtures = generate_fixtures(seed=seed, count=count)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for fixture in fixtures:
            handle.write(
                json.dumps(fixture.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
            )
    return build_manifest(fixtures, seed=seed)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate P061 synthetic fixtures")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--fixtures", type=int, default=DEFAULT_FIXTURE_COUNT)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="write synthetic_manifest.json to this path",
    )
    parser.add_argument(
        "--output-jsonl",
        type=Path,
        default=None,
        help="write fixtures as JSON lines to this path",
    )
    args = parser.parse_args(argv)
    fixtures = generate_fixtures(seed=args.seed, count=args.fixtures)
    manifest = build_manifest(fixtures, seed=args.seed)
    if args.manifest is not None:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(
            json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    if args.output_jsonl is not None:
        args.output_jsonl.parent.mkdir(parents=True, exist_ok=True)
        with args.output_jsonl.open("w", encoding="utf-8") as handle:
            for fixture in fixtures:
                handle.write(
                    json.dumps(fixture.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
                )
    print(
        json.dumps(
            {
                "seed": manifest["seed"],
                "fixture_count": manifest["fixture_count"],
                "dev_count": manifest["dev_count"],
                "holdout_count": manifest["holdout_count"],
                "counts_by_category": manifest["counts_by_category"],
                "sha256": manifest["sha256"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
