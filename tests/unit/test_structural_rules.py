"""Unit tests for hard structural rules and the lineage graph (P061-T004).

Spec anchors: PROJECT_BOOK.md 9.2/9.5, FR-03..FR-07, plan 4.2 severity
table. Every rule gets a positive, a negative and, where the spec has a
boundary, a boundary case.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from typing import Any

import pytest

from celllineage.core.graph import (
    build_graph,
    build_graphs,
    children_by_parent,
    cycle_path,
    find_cycles,
    lineage_component_count,
    parents_by_child,
    strongly_connected_components,
    topological_order,
    weakly_connected_components,
)
from celllineage.core.normalize import normalize_table
from celllineage.core.rules_structural import (
    RULE_DIVISION_COUNT,
    RULE_DUPLICATE_NODE,
    RULE_DUPLICATE_TRACK_FRAME,
    RULE_GAP_EXCEEDED,
    RULE_INCONSISTENT_PARENT,
    RULE_LINEAGE_CYCLE,
    RULE_MULTIPLE_PARENTS,
    RULE_PARENT_NOT_FOUND,
    RULE_PARENT_TIME_ORDER,
    RULE_TIMESTAMP_REVERSAL,
    run_structural_rules,
)
from celllineage.core.types import AuditConfig, ColumnMap, Issue, Severity

COLUMN_MAP = ColumnMap(
    sequence_id="sequence_id",
    frame="frame",
    track_id="track_id",
    x="x",
    y="y",
    timestamp="timestamp",
    parent_track_id="parent_track_id",
    event="event",
)


def track(
    track_id: str,
    frames: Sequence[int],
    *,
    parent: str | Sequence[str | None] | None = None,
    event_last: str | None = None,
    sequence_id: str = "S1",
) -> list[dict[str, Any]]:
    parents: list[str | None]
    if parent is None or isinstance(parent, str):
        parents = [parent] * len(frames)
    else:
        parents = list(parent)
        assert len(parents) == len(frames)
    return [
        {
            "sequence_id": sequence_id,
            "frame": frame,
            "track_id": track_id,
            "x": float(frame),
            "y": 0.0,
            "parent_track_id": parents[i],
            "event": event_last if i == len(frames) - 1 else None,
        }
        for i, frame in enumerate(frames)
    ]


def audit(
    rows: Iterable[dict[str, Any]], config: AuditConfig | None = None
) -> list[Issue]:
    normalized = normalize_table(list(rows), COLUMN_MAP)
    return run_structural_rules(normalized, config)


def by_rule(issues: Iterable[Issue], rule_id: str) -> list[Issue]:
    return [i for i in issues if i.rule_id == rule_id]


def clean_division() -> list[dict[str, Any]]:
    return [
        *track("1", [0, 1, 2], event_last="division_complete"),
        *track("2", [3, 4, 5], parent="1"),
        *track("3", [3, 4, 5], parent="1"),
    ]


# ---------------------------------------------------------------- clean base


def test_clean_lineage_has_no_issues() -> None:
    assert audit(clean_division()) == []


def test_empty_input_has_no_issues() -> None:
    assert audit([]) == []


# ---------------------------------------------------------------- duplicates


def test_duplicate_node_key_reports_both_duplicate_rules() -> None:
    rows = track("1", [0, 1, 1, 2])
    issues = audit(rows)
    for rule in (RULE_DUPLICATE_NODE, RULE_DUPLICATE_TRACK_FRAME):
        found = by_rule(issues, rule)
        assert len(found) == 1
        issue = found[0]
        assert issue.severity is Severity.ERROR
        assert issue.track_ids == ("1",)
        assert issue.frame_range == (1, 1)
        assert issue.evidence["observed"] == 2
        assert issue.evidence["threshold"] == 1
        # Rows are 1-based with header = 1: the duplicated frame-1 rows.
        assert issue.evidence["source_rows"] == [3, 4]


def test_same_frame_different_tracks_is_not_a_duplicate() -> None:
    rows = [*track("1", [0, 1]), *track("2", [0, 1])]
    assert audit(rows) == []


def test_same_node_key_in_different_sequences_is_not_a_duplicate() -> None:
    rows = [
        *track("1", [0, 1], sequence_id="S1"),
        *track("1", [0, 1], sequence_id="S2"),
    ]
    assert audit(rows) == []


# ------------------------------------------------------- inconsistent parents


def test_multiple_parents_reports_inconsistent_and_unsupported_fusion() -> None:
    rows = [
        *track("1", [0, 1, 2]),
        *track("2", [0, 1, 2]),
        *track("3", [3, 4, 5, 6], parent=["1", "2", "1", "2"]),
    ]
    issues = audit(rows)
    inconsistent = by_rule(issues, RULE_INCONSISTENT_PARENT)
    assert len(inconsistent) == 1
    assert inconsistent[0].severity is Severity.ERROR
    assert inconsistent[0].track_ids == ("3",)
    assert inconsistent[0].frame_range == (3, 6)
    assert inconsistent[0].evidence["observed"] == ["1", "2"]

    multiple = by_rule(issues, RULE_MULTIPLE_PARENTS)
    assert len(multiple) == 1
    assert multiple[0].severity is Severity.ERROR
    assert multiple[0].track_ids == ("1", "2", "3")
    assert "UNSUPPORTED_FUSION" in multiple[0].explanation
    assert multiple[0].evidence["fusion_semantics"] == "UNSUPPORTED_FUSION"
    assert multiple[0].evidence["edges"] == [["1", "3"], ["2", "3"]]
    # No edge silently dropped and no cycle invented.
    assert by_rule(issues, RULE_LINEAGE_CYCLE) == []


def test_single_parent_repeated_or_with_blanks_is_consistent() -> None:
    rows = [
        *track("1", [0, 1, 2]),
        *track("2", [3, 4, 5], parent=["1", None, "1"]),
    ]
    assert audit(rows) == []


# ------------------------------------------------------------ parent missing


def test_parent_not_found_is_error_by_default() -> None:
    issues = audit(track("2", [3, 4], parent="999"))
    found = by_rule(issues, RULE_PARENT_NOT_FOUND)
    assert len(found) == 1
    assert found[0].severity is Severity.ERROR
    assert found[0].track_ids == ("2", "999")
    assert found[0].frame_range == (3, 3)
    assert found[0].evidence["parent_track_id"] == "999"
    assert found[0].evidence["source_rows"]


def test_parent_not_found_downgrades_to_info_for_external_parents() -> None:
    issues = audit(
        track("2", [3, 4], parent="999"),
        AuditConfig(allow_external_parents=True),
    )
    found = by_rule(issues, RULE_PARENT_NOT_FOUND)
    assert len(found) == 1
    assert found[0].severity is Severity.INFO


def test_parent_in_another_sequence_does_not_count() -> None:
    rows = [
        *track("1", [0, 1], sequence_id="S1"),
        *track("2", [2, 3], parent="1", sequence_id="S2"),
    ]
    found = by_rule(audit(rows), RULE_PARENT_NOT_FOUND)
    assert len(found) == 1
    assert found[0].sequence_id == "S2"


# --------------------------------------------------------- parent time order


def test_parent_ending_immediately_before_child_is_ok() -> None:
    rows = [*track("1", [0, 1, 2]), *track("2", [3, 4], parent="1")]
    assert by_rule(audit(rows), RULE_PARENT_TIME_ORDER) == []


@pytest.mark.parametrize("child_start", [2, 1, 0])
def test_parent_end_not_before_child_start_is_error(child_start: int) -> None:
    rows = [
        *track("1", [0, 1, 2]),
        *track("2", [child_start, child_start + 1], parent="1"),
    ]
    found = by_rule(audit(rows), RULE_PARENT_TIME_ORDER)
    assert len(found) == 1
    assert found[0].severity is Severity.ERROR
    assert found[0].track_ids == ("1", "2")
    assert found[0].frame_range == (child_start, 2)
    assert found[0].evidence["parent_end_frame"] == 2
    assert found[0].evidence["child_start_frame"] == child_start


# --------------------------------------------------------------------- cycle


def test_three_track_cycle_also_reports_closing_edge_time_order() -> None:
    rows = [
        *track("1", [0, 1, 2], parent="3"),
        *track("2", [3, 4, 5], parent="1"),
        *track("3", [6, 7, 8], parent="2"),
    ]
    issues = audit(rows)
    cycles = by_rule(issues, RULE_LINEAGE_CYCLE)
    assert len(cycles) == 1
    assert cycles[0].severity is Severity.ERROR
    assert cycles[0].track_ids == ("1", "2", "3")
    assert cycles[0].frame_range == (0, 8)
    assert cycles[0].evidence["cycle_path"] == ["1", "2", "3", "1"]
    time_order = by_rule(issues, RULE_PARENT_TIME_ORDER)
    assert len(time_order) == 1
    assert time_order[0].evidence["parent_track_id"] == "3"
    assert time_order[0].evidence["child_track_id"] == "1"


def test_self_parent_is_a_cycle() -> None:
    issues = audit(track("1", [0, 1, 2], parent="1"))
    cycles = by_rule(issues, RULE_LINEAGE_CYCLE)
    assert len(cycles) == 1
    assert cycles[0].track_ids == ("1",)
    assert cycles[0].evidence["cycle_path"] == ["1", "1"]


def test_acyclic_chain_has_no_cycle() -> None:
    rows = [
        *track("1", [0, 1]),
        *track("2", [2, 3], parent="1"),
        *track("3", [4, 5], parent="2"),
    ]
    assert audit(rows) == []


# ------------------------------------------------------------------ division


@pytest.mark.parametrize("child_count", [0, 1, 3])
def test_division_complete_requires_exactly_two_children(
    child_count: int,
) -> None:
    rows = track("1", [0, 1, 2], event_last="division_complete")
    for index in range(child_count):
        rows += track(str(2 + index), [3, 4], parent="1")
    found = by_rule(audit(rows), RULE_DIVISION_COUNT)
    assert len(found) == 1
    assert found[0].severity is Severity.ERROR
    assert found[0].frame_range == (2, 2)
    assert found[0].evidence["observed"] == child_count
    assert found[0].evidence["threshold"] == [2]
    assert found[0].evidence["declared_event"] == "division_complete"


@pytest.mark.parametrize("child_count", [1, 2])
def test_division_partial_allows_one_or_two_children(child_count: int) -> None:
    rows = track("1", [0, 1, 2], event_last="division_partial")
    for index in range(child_count):
        rows += track(str(2 + index), [3, 4], parent="1")
    assert audit(rows) == []


@pytest.mark.parametrize("child_count", [0, 3])
def test_division_partial_outside_one_to_two_is_error(child_count: int) -> None:
    rows = track("1", [0, 1, 2], event_last="division_partial")
    for index in range(child_count):
        rows += track(str(2 + index), [3, 4], parent="1")
    found = by_rule(audit(rows), RULE_DIVISION_COUNT)
    assert len(found) == 1
    assert found[0].evidence["threshold"] == [1, 2]
    assert found[0].evidence["declared_event"] == "division_partial"


@pytest.mark.parametrize("child_count", [1, 3])
def test_undeclared_division_is_never_reported(child_count: int) -> None:
    rows = track("1", [0, 1, 2])
    for index in range(child_count):
        rows += track(str(2 + index), [3, 4], parent="1")
    assert by_rule(audit(rows), RULE_DIVISION_COUNT) == []


def test_division_complete_wins_when_both_events_declared() -> None:
    rows = track("1", [0, 1, 2], event_last="division_complete")
    rows[0]["event"] = "division_partial"
    rows += track("2", [3, 4], parent="1")
    found = by_rule(audit(rows), RULE_DIVISION_COUNT)
    assert len(found) == 1
    assert found[0].evidence["declared_event"] == "division_complete"


# ----------------------------------------------------------------------- gap


def test_gap_at_allowed_boundary_is_not_reported() -> None:
    # max_gap_frames=2 allows 2 missing frames: difference 3 is allowed.
    assert audit(track("1", [0, 3, 4])) == []


def test_gap_beyond_max_is_warn_by_default() -> None:
    found = by_rule(audit(track("1", [0, 1, 5, 6])), RULE_GAP_EXCEEDED)
    assert len(found) == 1
    assert found[0].severity is Severity.WARN
    assert found[0].track_ids == ("1",)
    assert found[0].frame_range == (1, 5)
    assert found[0].evidence["observed"] == 3  # missing frames
    assert found[0].evidence["threshold"] == 2  # max_gap_frames
    assert found[0].evidence["frame_difference"] == 4


def test_gap_is_error_under_strict_continuity() -> None:
    found = by_rule(
        audit(track("1", [0, 5]), AuditConfig(strict_continuity=True)),
        RULE_GAP_EXCEEDED,
    )
    assert len(found) == 1
    assert found[0].severity is Severity.ERROR


def test_gap_respects_configured_max_gap_frames() -> None:
    rows = track("1", [0, 2])
    assert by_rule(audit(rows), RULE_GAP_EXCEEDED) == []
    found = by_rule(
        audit(rows, AuditConfig(max_gap_frames=0)), RULE_GAP_EXCEEDED
    )
    assert len(found) == 1
    assert found[0].evidence["observed"] == 1


def test_negative_max_gap_frames_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_gap_frames"):
        audit(track("1", [0, 1]), AuditConfig(max_gap_frames=-1))


def test_duplicate_frames_do_not_create_a_gap() -> None:
    issues = audit(track("1", [0, 1, 1, 2]))
    assert by_rule(issues, RULE_GAP_EXCEEDED) == []


# ------------------------------------------------------- timestamp reversal


def stamped_track(
    track_id: str, timestamps: Sequence[float | None]
) -> list[dict[str, Any]]:
    return [
        {
            "sequence_id": "S1",
            "frame": frame,
            "track_id": track_id,
            "x": float(frame),
            "y": 0.0,
            "timestamp": stamp,
            "parent_track_id": None,
            "event": None,
        }
        for frame, stamp in enumerate(timestamps)
    ]


def test_full_timestamp_reversal_is_error_per_pair() -> None:
    # Reviewer probe shape: frames 0-9, timestamps 9 -> 0.
    found = by_rule(
        audit(stamped_track("1", [float(9 - f) for f in range(10)])),
        RULE_TIMESTAMP_REVERSAL,
    )
    assert len(found) == 9
    assert all(i.severity is Severity.ERROR for i in found)
    assert [i.frame_range for i in found] == [(f, f + 1) for f in range(9)]
    first = found[0]
    assert first.track_ids == ("1",)
    assert first.evidence["source_rows"] == [2, 3]
    assert first.evidence["observed"]["previous_timestamp"] == 9.0
    assert first.evidence["observed"]["timestamp"] == 8.0
    assert first.evidence["timestamp_delta"] == -1.0
    assert first.evidence["threshold"]
    assert first.limitations


def test_mid_track_timestamp_dip_is_one_error() -> None:
    found = by_rule(
        audit(stamped_track("1", [0.0, 1.0, 2.0, 3.0, 2.0, 5.0, 6.0])),
        RULE_TIMESTAMP_REVERSAL,
    )
    assert len(found) == 1
    assert found[0].severity is Severity.ERROR
    assert found[0].frame_range == (3, 4)


def test_increasing_and_missing_timestamps_are_not_reported() -> None:
    assert audit(stamped_track("1", [0.0, 0.5, 1.0, 2.0])) == []
    # No timestamp column values at all: nothing to check, no issue.
    assert audit(track("1", [0, 1, 2, 3])) == []
    assert audit(stamped_track("1", [None, None, None])) == []


def test_missing_timestamp_rows_are_skipped_not_imputed() -> None:
    # The stamped observations still decrease across the unstamped row.
    found = by_rule(
        audit(stamped_track("1", [2.0, None, 1.0])),
        RULE_TIMESTAMP_REVERSAL,
    )
    assert len(found) == 1
    assert found[0].frame_range == (0, 2)
    assert found[0].evidence["source_rows"] == [2, 4]


def test_repeated_timestamp_across_frames_is_warn() -> None:
    found = by_rule(
        audit(stamped_track("1", [0.0, 1.0, 1.0, 2.0])),
        RULE_TIMESTAMP_REVERSAL,
    )
    assert len(found) == 1
    assert found[0].severity is Severity.WARN
    assert found[0].frame_range == (1, 2)
    assert found[0].evidence["timestamp_delta"] == 0.0


def test_same_frame_duplicate_timestamp_is_not_a_reversal() -> None:
    rows = stamped_track("1", [0.0, 1.0, 2.0])
    rows.append(dict(rows[1]))  # duplicate frame 1, same timestamp
    issues = audit(rows)
    assert by_rule(issues, RULE_TIMESTAMP_REVERSAL) == []
    assert by_rule(issues, RULE_DUPLICATE_TRACK_FRAME)


# ------------------------------------------------------- witness / determinism


def messy_rows() -> list[dict[str, Any]]:
    return [
        *track("1", [0, 1, 1, 2], event_last="division_complete"),
        *track("2", [3, 9], parent="1"),
        *track("3", [3, 4], parent="999"),
        *stamped_track("4", [3.0, 2.0, 1.0]),
    ]


def test_every_issue_carries_minimal_witness() -> None:
    issues = audit(messy_rows())
    assert len(issues) >= 4
    for issue in issues:
        assert issue.issue_id
        assert issue.track_ids
        assert issue.frame_range is not None
        assert issue.frame_range[0] <= issue.frame_range[1]
        assert issue.evidence["source_rows"]
        assert all(isinstance(r, int) and r >= 2 for r in issue.evidence["source_rows"])
        assert "observed" in issue.evidence
        assert "threshold" in issue.evidence
        assert issue.explanation
        assert issue.limitations
    assert len({i.issue_id for i in issues}) == len(issues)


def test_output_is_deterministic_and_sorted() -> None:
    first = audit(messy_rows())
    second = audit(messy_rows())
    assert [i.model_dump() for i in first] == [i.model_dump() for i in second]
    keys = [(i.sequence_id, i.rule_id, i.issue_id) for i in first]
    assert keys == sorted(keys)


# --------------------------------------------------------------------- graph


def normalized(rows: Iterable[dict[str, Any]]) -> Any:
    return normalize_table(list(rows), COLUMN_MAP)


def test_graph_keeps_multiple_and_missing_parent_edges() -> None:
    rows = [
        *track("1", [0, 1]),
        *track("2", [0, 1]),
        *track("3", [2, 3], parent=["1", "2"]),
        *track("4", [2, 3], parent="999"),
    ]
    graphs = build_graphs(normalized(rows))
    assert len(graphs) == 1
    graph = graphs[0]
    edges = {(e.parent_track_id, e.child_track_id) for e in graph.edges}
    assert edges == {("1", "3"), ("2", "3"), ("999", "4")}
    assert children_by_parent(graph)["999"] == ("4",)
    assert parents_by_child(graph)["3"] == ("1", "2")
    assert parents_by_child(graph)["1"] == ()


def test_graph_topological_order_and_components() -> None:
    graph = build_graph("S1", normalized(clean_division()).tracklets)
    order = topological_order(graph)
    assert order is not None
    assert order.index("1") < order.index("2")
    assert order.index("1") < order.index("3")
    assert find_cycles(graph) == ()
    assert weakly_connected_components(graph) == (("1", "2", "3"),)
    assert lineage_component_count(graph) == 1


def test_graph_topological_order_is_none_on_cycle() -> None:
    rows = [
        *track("1", [0, 1], parent="2"),
        *track("2", [2, 3], parent="1"),
        *track("3", [0, 1]),
    ]
    graph = build_graphs(normalized(rows))[0]
    assert topological_order(graph) is None
    assert find_cycles(graph) == (("1", "2"),)
    assert cycle_path(graph, ("1", "2")) == ("1", "2", "1")
    assert lineage_component_count(graph) == 2


def test_scc_matches_brute_force_reachability() -> None:
    rng = random.Random(20261129)
    for _ in range(60):
        ids = [str(i) for i in range(1, 9)]
        parents: dict[str, str | None] = {
            tid: rng.choice([None, *ids]) for tid in ids
        }
        rows: list[dict[str, Any]] = []
        for tid in ids:
            rows += track(tid, [0], parent=parents[tid])
        graph = build_graphs(normalized(rows))[0]
        adjacency = {
            tid: {c for c in children_by_parent(graph).get(tid, ()) if c in ids}
            for tid in ids
        }

        def reachable(
            start: str, adjacency: dict[str, set[str]] = adjacency
        ) -> set[str]:
            seen, frontier = {start}, [start]
            while frontier:
                node = frontier.pop()
                for nxt in adjacency[node]:
                    if nxt not in seen:
                        seen.add(nxt)
                        frontier.append(nxt)
            return seen

        reach = {tid: reachable(tid) for tid in ids}
        expected: set[frozenset[str]] = set()
        assigned: set[str] = set()
        for tid in ids:
            if tid in assigned:
                continue
            component = frozenset(
                other
                for other in ids
                if other in reach[tid] and tid in reach[other]
            )
            expected.add(component)
            assigned |= component
        actual = {frozenset(c) for c in strongly_connected_components(graph)}
        assert actual == expected
