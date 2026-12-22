"""Independent oracle for the P061 synthetic fixtures (P061-T003).

This module derives the expected issue set for a fixture from its truth
labels plus an independent re-scan of the fixture rows.  It deliberately
does not import the audit implementation: the structural scan below is a
small, separate implementation of the PROJECT_BOOK section 9.2 hard
invariants and the section 9.2 gap rule, written only from the spec, so
that agreement between the oracle and the product rules is meaningful
evidence rather than the same code agreeing with itself (plan 7.2).

Expected-set conventions
------------------------
* Duplicate injection expects both duplicate rule ids from the plan
  section 4.2 table (they describe the same node-key violation from the
  sequence and tracklet viewpoints).  Category-level scoring de-duplicates
  them, so emitting one or both counts once for the duplicate class.
* A lineage cycle necessarily also violates parent time order on its
  closing edge, and a multiple-parents child necessarily has an
  inconsistent parent value; the row scan surfaces those secondary issues
  so a correct auditor is not penalised for reporting them.
* Time order (FR-05): within one tracklet the timestamp must strictly
  increase with frame.  The scan compares successive timestamped frames
  (rows without a timestamp are skipped; a frame with duplicate rows is
  represented by its first timestamped row).  A decrease expects
  ``TIME.TIMESTAMP_REVERSAL`` ERROR and an equal timestamp across two
  distinct frames expects the same rule at WARN, both scored in the
  ``time_gap`` class (the section 12.1 time break / reversal class).
* Observable swap expects one ``MOTION.PAIRWISE_ID_SWAP_CANDIDATE`` WARN.
  Unobservable swap expects no issue and one abstention
  (``UNDETERMINED``): confirming a swap there is a failure, while an
  abstention on a clean fixture is neutral (close encounters may
  legitimately be reported as undetermined).
* Clean fixtures expect the empty set.  The scan must agree: if it ever
  finds a structural/time issue in a clean fixture, the generator (not
  the auditor) is wrong.

Scoring (``score_predictions``) is fixture-level per injected category,
matching PROJECT_BOOK 12.2: macro-F1 over the four injected classes,
clean false-positive rate over clean fixtures, and abstention rate over
unobservable swaps.  A predicted issue matches a category when its rule
maps to that category and its track ids overlap the expected track ids
for that category (frame ranges are not required to match exactly, since
detectors may legitimately report the transition frame or the following
frame).  ``MOTION.OUTLIER`` on an observable-swap fixture counts toward
the swap class (the jump is real motion evidence); anywhere else it is
an extra issue and, on clean fixtures, a false positive.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "INJECTED_CATEGORIES",
    "MAX_GAP_FRAMES",
    "RULE_CATEGORY",
    "ExpectedIssue",
    "category_of_rule",
    "expected_abstentions",
    "expected_issues",
    "score_predictions",
    "swap_costs",
]

# Must match the generator manifest; duplicated here on purpose so the
# oracle does not import the generator either.  test_generator asserts
# the two values agree.
MAX_GAP_FRAMES = 2

INJECTED_CATEGORIES = (
    "duplicate",
    "parent_division",
    "time_gap",
    "observable_swap",
)

RULE_CATEGORY: dict[str, str] = {
    "STRUCT.DUPLICATE_NODE": "duplicate",
    "STRUCT.DUPLICATE_TRACK_FRAME": "duplicate",
    "STRUCT.INCONSISTENT_PARENT": "parent_division",
    "STRUCT.PARENT_NOT_FOUND": "parent_division",
    "STRUCT.PARENT_TIME_ORDER": "parent_division",
    "STRUCT.MULTIPLE_PARENTS": "parent_division",
    "STRUCT.LINEAGE_CYCLE": "parent_division",
    "STRUCT.DIVISION_COUNT": "parent_division",
    "TIME.GAP_EXCEEDED": "time_gap",
    "TIME.TIMESTAMP_REVERSAL": "time_gap",
    "MOTION.PAIRWISE_ID_SWAP_CANDIDATE": "observable_swap",
    "MOTION.OUTLIER": "motion_outlier",
}

_RULE_SEVERITY: dict[str, str] = {
    "STRUCT.DUPLICATE_NODE": "ERROR",
    "STRUCT.DUPLICATE_TRACK_FRAME": "ERROR",
    "STRUCT.INCONSISTENT_PARENT": "ERROR",
    "STRUCT.PARENT_NOT_FOUND": "ERROR",
    "STRUCT.PARENT_TIME_ORDER": "ERROR",
    "STRUCT.MULTIPLE_PARENTS": "ERROR",
    "STRUCT.LINEAGE_CYCLE": "ERROR",
    "STRUCT.DIVISION_COUNT": "ERROR",
    "TIME.GAP_EXCEEDED": "WARN",
    "TIME.TIMESTAMP_REVERSAL": "ERROR",
    "MOTION.PAIRWISE_ID_SWAP_CANDIDATE": "WARN",
}


def category_of_rule(rule_id: str) -> str:
    return RULE_CATEGORY.get(rule_id, "other")


@dataclass(frozen=True)
class ExpectedIssue:
    rule_id: str
    category: str
    track_ids: tuple[str, ...]
    frame_range: tuple[int, int]
    severity: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "track_ids": list(self.track_ids),
            "frame_range": list(self.frame_range),
            "severity": self.severity,
        }


def _rows(fixture: Any) -> list[Mapping[str, Any]]:
    if isinstance(fixture, Mapping):
        return list(fixture["rows"])
    return list(fixture.rows)


def _truth(fixture: Any) -> list[Mapping[str, Any]]:
    if isinstance(fixture, Mapping):
        return list(fixture["truth"])
    return [label.to_dict() for label in fixture.truth]


def _category(fixture: Any) -> str:
    if isinstance(fixture, Mapping):
        return str(fixture["category"])
    return str(fixture.category)


def _fixture_id(fixture: Any) -> str:
    if isinstance(fixture, Mapping):
        return str(fixture["fixture_id"])
    return str(fixture.fixture_id)


def _sort_key(track_id: str) -> tuple[int, str]:
    try:
        return (int(track_id), track_id)
    except ValueError:
        return (10**9, track_id)


def _sorted_ids(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(ids), key=_sort_key))


def _issue(
    rule_id: str,
    track_ids: Iterable[str],
    frame_range: tuple[int, int],
    severity: str | None = None,
) -> ExpectedIssue:
    return ExpectedIssue(
        rule_id=rule_id,
        category=category_of_rule(rule_id),
        track_ids=_sorted_ids(track_ids),
        frame_range=(int(frame_range[0]), int(frame_range[1])),
        severity=severity if severity is not None else _RULE_SEVERITY[rule_id],
    )


def _scan_rows(rows: Sequence[Mapping[str, Any]]) -> set[ExpectedIssue]:
    """Independent structural/time scan of one fixture's rows (spec 9.2)."""
    issues: set[ExpectedIssue] = set()
    by_track: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    node_counts: dict[tuple[str, int, str], int] = defaultdict(int)
    for row in rows:
        by_track[str(row["track_id"])].append(row)
        node_counts[(str(row["sequence_id"]), int(row["frame"]), str(row["track_id"]))] += 1

    # Duplicate node key / duplicate track frame (same violation, two ids).
    for (_sequence, frame, track_id), count in node_counts.items():
        if count > 1:
            issues.add(_issue("STRUCT.DUPLICATE_NODE", [track_id], (frame, frame)))
            issues.add(_issue("STRUCT.DUPLICATE_TRACK_FRAME", [track_id], (frame, frame)))

    start = {t: min(int(r["frame"]) for r in rs) for t, rs in by_track.items()}
    end = {t: max(int(r["frame"]) for r in rs) for t, rs in by_track.items()}
    parents: dict[str, set[str]] = {
        t: {str(r["parent_track_id"]) for r in rs if r.get("parent_track_id")}
        for t, rs in by_track.items()
    }
    children: dict[str, set[str]] = defaultdict(set)
    for child, parent_set in parents.items():
        for parent in parent_set:
            children[parent].add(child)

    for child, parent_set in parents.items():
        if len(parent_set) > 1:
            issues.add(
                _issue(
                    "STRUCT.MULTIPLE_PARENTS",
                    [child, *parent_set],
                    (start[child], end[child]),
                )
            )
            issues.add(
                _issue(
                    "STRUCT.INCONSISTENT_PARENT",
                    [child],
                    (start[child], end[child]),
                )
            )
        for parent in parent_set:
            if parent not in by_track:
                issues.add(
                    _issue(
                        "STRUCT.PARENT_NOT_FOUND",
                        [child, parent],
                        (start[child], start[child]),
                    )
                )
            elif end[parent] >= start[child]:
                issues.add(
                    _issue(
                        "STRUCT.PARENT_TIME_ORDER",
                        [parent, child],
                        (start[child], end[parent]),
                    )
                )

    # Division count: only an explicit division_complete declaration
    # requires exactly two children (spec 9.2 rule 7).
    for track_id, track_rows in by_track.items():
        events = {r.get("event") for r in track_rows}
        if "division_complete" in events:
            child_set = children.get(track_id, set())
            if len(child_set) != 2:
                issues.add(
                    _issue(
                        "STRUCT.DIVISION_COUNT",
                        [track_id, *child_set],
                        (end[track_id], end[track_id]),
                    )
                )

    # Lineage cycles: strongly connected components of the parent->child
    # graph with more than one node, plus self-loops (Tarjan).
    graph: dict[str, list[str]] = {
        t: sorted(children.get(t, set()) & set(by_track), key=_sort_key) for t in by_track
    }
    index_counter = [0]
    stack: list[str] = []
    lowlink: dict[str, int] = {}
    index: dict[str, int] = {}
    on_stack: set[str] = set()
    components: list[list[str]] = []

    def strongconnect(node: str) -> None:
        index[node] = index_counter[0]
        lowlink[node] = index_counter[0]
        index_counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for neighbour in graph[node]:
            if neighbour not in index:
                strongconnect(neighbour)
                lowlink[node] = min(lowlink[node], lowlink[neighbour])
            elif neighbour in on_stack:
                lowlink[node] = min(lowlink[node], index[neighbour])
        if lowlink[node] == index[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            components.append(component)

    for node in sorted(by_track, key=_sort_key):
        if node not in index:
            strongconnect(node)
    for component in components:
        is_cycle = len(component) > 1 or component[0] in graph[component[0]]
        if is_cycle:
            issues.add(
                _issue(
                    "STRUCT.LINEAGE_CYCLE",
                    component,
                    (min(start[t] for t in component), max(end[t] for t in component)),
                )
            )

    # Time gaps beyond the allowed missing-frame budget (spec 9.2).
    for track_id, track_rows in by_track.items():
        frames = sorted({int(r["frame"]) for r in track_rows})
        for prev, curr in zip(frames, frames[1:], strict=False):
            if curr - prev > MAX_GAP_FRAMES + 1:
                issues.add(_issue("TIME.GAP_EXCEEDED", [track_id], (prev, curr)))

    # Time order (FR-05): timestamp strictly increasing with frame.
    # Successive timestamped frames are compared; untimestamped rows are
    # skipped and a duplicated frame keeps its first timestamped row.
    for track_id, track_rows in by_track.items():
        stamp_by_frame: dict[int, float] = {}
        for row in track_rows:
            stamp = row.get("timestamp")
            if stamp is None:
                continue
            stamp_by_frame.setdefault(int(row["frame"]), float(stamp))
        stamped = sorted(stamp_by_frame.items())
        for (prev_frame, prev_stamp), (curr_frame, curr_stamp) in zip(
            stamped, stamped[1:], strict=False
        ):
            if curr_stamp < prev_stamp:
                issues.add(
                    _issue(
                        "TIME.TIMESTAMP_REVERSAL",
                        [track_id],
                        (prev_frame, curr_frame),
                    )
                )
            elif curr_stamp == prev_stamp:
                issues.add(
                    _issue(
                        "TIME.TIMESTAMP_REVERSAL",
                        [track_id],
                        (prev_frame, curr_frame),
                        severity="WARN",
                    )
                )

    return issues


def expected_issues(fixture: Any) -> tuple[ExpectedIssue, ...]:
    """Expected ERROR/WARN issue set for one fixture.

    Structural/time expectations come from the independent row scan;
    the observable-swap expectation comes from the truth label (a swap
    cannot be re-derived from rows without re-implementing the motion
    rule, which is exactly what the oracle must stay independent of).
    Clean and unobservable fixtures expect no issues.
    """
    issues = _scan_rows(_rows(fixture))
    for label in _truth(fixture):
        if label["category"] == "observable_swap":
            frame_range = label["frame_range"]
            issues.add(
                _issue(
                    "MOTION.PAIRWISE_ID_SWAP_CANDIDATE",
                    label["track_ids"],
                    (int(frame_range[0]), int(frame_range[1])),
                )
            )
    return tuple(sorted(issues, key=lambda i: (i.rule_id, i.track_ids, i.frame_range)))


def expected_abstentions(fixture: Any) -> tuple[ExpectedIssue, ...]:
    """Expected UNDETERMINED abstentions (unobservable swaps only)."""
    abstentions: list[ExpectedIssue] = []
    for label in _truth(fixture):
        if label["category"] == "unobservable_swap":
            frame_range = label["frame_range"]
            abstentions.append(
                ExpectedIssue(
                    rule_id="MOTION.PAIRWISE_ID_SWAP_CANDIDATE",
                    category="unobservable_swap",
                    track_ids=_sorted_ids(label["track_ids"]),
                    frame_range=(int(frame_range[0]), int(frame_range[1])),
                    severity="UNDETERMINED",
                )
            )
    return tuple(abstentions)


def swap_costs(fixture: Any) -> tuple[float, float] | None:
    """Recompute constant-velocity same/swap costs at the labelled swap.

    Returns None for fixtures without a swap label.  Used by tests to
    verify that observable swaps really are observable and unobservable
    ones really are within noise, independently of the values the
    generator recorded in the truth label.
    """
    label = next(
        (
            item
            for item in _truth(fixture)
            if item["category"] in ("observable_swap", "unobservable_swap")
        ),
        None,
    )
    if label is None:
        return None
    track_a, track_b = (str(t) for t in label["track_ids"][:2])
    swap_frame = int(label["details"]["swap_frame"])
    positions: dict[str, dict[int, tuple[float, float]]] = {track_a: {}, track_b: {}}
    for row in _rows(fixture):
        track_id = str(row["track_id"])
        if track_id in positions:
            positions[track_id][int(row["frame"])] = (float(row["x"]), float(row["y"]))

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


def _predicted_fields(issue: Any) -> tuple[str, tuple[str, ...], str]:
    if isinstance(issue, Mapping):
        rule_id = str(issue["rule_id"])
        track_ids = tuple(str(t) for t in issue.get("track_ids", ()))
        severity = str(issue.get("severity", "WARN"))
    else:
        rule_id = str(issue.rule_id)
        track_ids = tuple(str(t) for t in getattr(issue, "track_ids", ()))
        severity = str(getattr(issue, "severity", "WARN"))
    return rule_id, track_ids, severity


def score_predictions(
    fixtures: Sequence[Any],
    predicted_by_fixture: Mapping[str, Iterable[Any]],
) -> dict[str, Any]:
    """Fixture-level benchmark scoring (PROJECT_BOOK 12.2 gates).

    ``predicted_by_fixture`` maps fixture_id to predicted issues (dicts
    or objects with rule_id/track_ids/severity).  Returns per-category
    precision/recall/F1 for the four injected classes, their macro-F1,
    the clean false-positive rate and the unobservable abstention rate.
    """
    stats = {category: {"tp": 0, "fp": 0, "fn": 0} for category in INJECTED_CATEGORIES}
    clean_total = 0
    clean_false_positive = 0
    unobservable_total = 0
    unobservable_abstained = 0
    extra_issues = 0

    for fixture in fixtures:
        fixture_id = _fixture_id(fixture)
        category = _category(fixture)
        predicted = [_predicted_fields(i) for i in predicted_by_fixture.get(fixture_id, ())]
        flagged = [p for p in predicted if p[2] in ("ERROR", "WARN")]
        abstained = [p for p in predicted if p[2] == "UNDETERMINED"]
        expected = expected_issues(fixture)
        expected_tracks: dict[str, set[str]] = defaultdict(set)
        for issue in expected:
            expected_tracks[issue.category].update(issue.track_ids)

        matched_categories: set[str] = set()
        for rule_id, track_ids, _severity in flagged:
            pred_category = category_of_rule(rule_id)
            if (
                pred_category == "motion_outlier"
                and category == "observable_swap"
                and set(track_ids) & expected_tracks.get("observable_swap", set())
            ):
                pred_category = "observable_swap"
            if pred_category in INJECTED_CATEGORIES:
                overlaps = bool(set(track_ids) & expected_tracks.get(pred_category, set()))
                if category == pred_category and overlaps:
                    matched_categories.add(pred_category)
                elif category != pred_category:
                    # Counted once per fixture below via fp_categories.
                    matched_categories.add(f"fp:{pred_category}")
                else:
                    extra_issues += 1
            else:
                extra_issues += 1

        for injected in INJECTED_CATEGORIES:
            if category == injected:
                if injected in matched_categories:
                    stats[injected]["tp"] += 1
                else:
                    stats[injected]["fn"] += 1
            elif f"fp:{injected}" in matched_categories:
                stats[injected]["fp"] += 1

        if category == "clean":
            clean_total += 1
            if flagged:
                clean_false_positive += 1
        if category == "unobservable_swap":
            unobservable_total += 1
            confirmed = any(
                rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE" for rule_id, _, _ in flagged
            )
            abstention = any(
                rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE" for rule_id, _, _ in abstained
            )
            if abstention and not confirmed:
                unobservable_abstained += 1

    per_category: dict[str, dict[str, float]] = {}
    for injected in INJECTED_CATEGORIES:
        tp, fp, fn = (stats[injected][k] for k in ("tp", "fp", "fn"))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2.0 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_category[injected] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    macro_f1 = sum(v["f1"] for v in per_category.values()) / len(INJECTED_CATEGORIES)
    return {
        "per_category": per_category,
        "macro_f1": macro_f1,
        "clean_total": clean_total,
        "clean_false_positive": clean_false_positive,
        "clean_false_positive_rate": (clean_false_positive / clean_total if clean_total else 0.0),
        "unobservable_total": unobservable_total,
        "unobservable_abstained": unobservable_abstained,
        "unobservable_abstention_rate": (
            unobservable_abstained / unobservable_total if unobservable_total else 0.0
        ),
        "extra_issues": extra_issues,
    }
