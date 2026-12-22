"""Hard structural and lineage-graph rules (P061-T004).

Spec anchors: PROJECT_BOOK.md section 9.2 (hard invariants), section 9.5
(minimal evidence witness), FR-03..FR-07, and the rule-id / severity table
in IMPLEMENTATION_PLAN.md section 4.2.

Entry point for T006 orchestration::

    run_structural_rules(normalized, config=None) -> list[Issue]

``normalized`` is a :class:`~celllineage.core.types.NormalizedSequenceSet`;
``config`` is an :class:`~celllineage.core.types.AuditConfig` (defaults
when omitted). Relevant config fields:

- ``max_gap_frames``: missing frames allowed between two observations of
  one tracklet. ``TIME.GAP_EXCEEDED`` fires when the frame difference is
  greater than ``max_gap_frames + 1``.
- ``strict_continuity``: upgrade ``TIME.GAP_EXCEEDED`` from WARN to ERROR.
- ``allow_external_parents``: downgrade ``STRUCT.PARENT_NOT_FOUND`` from
  ERROR to INFO (parents may legitimately live outside the exported table).

Rules (severity per plan section 4.2, plus FR-05 time order):
``STRUCT.DUPLICATE_NODE``,
``STRUCT.DUPLICATE_TRACK_FRAME``, ``STRUCT.INCONSISTENT_PARENT``,
``STRUCT.PARENT_NOT_FOUND``, ``STRUCT.PARENT_TIME_ORDER``
(``parent.end_frame >= child.start_frame``), ``STRUCT.MULTIPLE_PARENTS``
(unsupported fusion: reported as ``UNSUPPORTED_FUSION`` in the explanation
and evidence, edges never dropped), ``STRUCT.LINEAGE_CYCLE``,
``STRUCT.DIVISION_COUNT`` (``division_complete`` requires exactly two
children; ``division_partial`` allows one or two; an undeclared division
is never reported), ``TIME.GAP_EXCEEDED`` and
``TIME.TIMESTAMP_REVERSAL`` (FR-05: within one tracklet the timestamp must
strictly increase with frame; a decrease between successive timestamped
observations is an ERROR, an equal timestamp across two distinct frames
is a WARN -- repeated time. Rows without a timestamp are skipped, so a
tracklet with no timestamps at all is never reported, and duplicate
detections in one frame are left to the duplicate rules: per frame only
the earliest-source-row timestamped detection represents the frame).

Conventions shared with the independent oracle
(``tests/property/oracle_fixtures.py``): a duplicate node key yields both
duplicate rule ids (sequence viewpoint and tracklet viewpoint); a lineage
cycle also yields ``STRUCT.PARENT_TIME_ORDER`` on its closing edge; a
multiple-parents child also yields ``STRUCT.INCONSISTENT_PARENT``. A
division declaration is recognised wherever it appears in the tracklet's
declared events (exporters place it on the parent's last row; if both
division events are declared, ``division_complete`` wins). Children are
counted from declared parent references, so a multiple-parents child
counts toward each declared parent.

Every issue carries the section 9.5 minimal witness: ``track_ids``,
``frame_range``, and ``evidence`` with ``source_rows`` (1-based input
lines, minimal rows sufficient to recheck), ``observed`` and ``threshold``
values, plus rule-specific fields and ``edges`` where a parent-child edge
is involved; ``explanation`` and non-empty ``limitations`` are always set.
``issue_id`` is deterministic (``sequence:rule:tracks:frames`` style, as
in the section 13 example) and the returned list is sorted by
``(sequence_id, rule_id, track_ids, frame_range, issue_id)``, so the same
input and config always produce the same list.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from celllineage.core.graph import (
    build_graphs,
    children_by_parent,
    cycle_path,
    find_cycles,
    track_sort_key,
)
from celllineage.core.types import (
    AuditConfig,
    Detection,
    Issue,
    LineageGraph,
    NormalizedSequenceSet,
    Severity,
    Tracklet,
)

__all__ = [
    "RULE_DIVISION_COUNT",
    "RULE_DUPLICATE_NODE",
    "RULE_DUPLICATE_TRACK_FRAME",
    "RULE_GAP_EXCEEDED",
    "RULE_INCONSISTENT_PARENT",
    "RULE_LINEAGE_CYCLE",
    "RULE_MULTIPLE_PARENTS",
    "RULE_PARENT_NOT_FOUND",
    "RULE_PARENT_TIME_ORDER",
    "RULE_TIMESTAMP_REVERSAL",
    "STRUCTURAL_RULE_IDS",
    "run_structural_rules",
]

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

STRUCTURAL_RULE_IDS: tuple[str, ...] = (
    RULE_DUPLICATE_NODE,
    RULE_DUPLICATE_TRACK_FRAME,
    RULE_INCONSISTENT_PARENT,
    RULE_PARENT_NOT_FOUND,
    RULE_PARENT_TIME_ORDER,
    RULE_MULTIPLE_PARENTS,
    RULE_LINEAGE_CYCLE,
    RULE_DIVISION_COUNT,
    RULE_GAP_EXCEEDED,
    RULE_TIMESTAMP_REVERSAL,
)

DIVISION_COMPLETE = "division_complete"
DIVISION_PARTIAL = "division_partial"


def _sorted_ids(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(ids), key=track_sort_key))


def _issue(
    *,
    rule_id: str,
    severity: Severity,
    sequence_id: str,
    track_ids: tuple[str, ...],
    frame_range: tuple[int, int],
    source_rows: Iterable[int],
    observed: Any,
    threshold: Any,
    explanation: str,
    limitations: tuple[str, ...],
    discriminator: str | None = None,
    extra_evidence: dict[str, Any] | None = None,
) -> Issue:
    evidence: dict[str, Any] = {
        "source_rows": sorted(set(source_rows)),
        "observed": observed,
        "threshold": threshold,
    }
    if extra_evidence:
        evidence.update(extra_evidence)
    tracks_part = discriminator if discriminator is not None else "-".join(track_ids)
    return Issue(
        issue_id=(
            f"{sequence_id}:{rule_id}:{tracks_part}:"
            f"{frame_range[0]}-{frame_range[1]}"
        ),
        rule_id=rule_id,
        severity=severity,
        sequence_id=sequence_id,
        track_ids=track_ids,
        frame_range=frame_range,
        evidence=evidence,
        explanation=explanation,
        limitations=limitations,
    )


def _first_row_at_frame(tracklet: Tracklet, frame: int) -> int:
    rows = [d.source_row for d in tracklet.detections if d.frame == frame]
    return min(rows) if rows else tracklet.detections[0].source_row


def _first_declaration_row(tracklet: Tracklet, parent: str) -> int:
    rows = [
        d.source_row for d in tracklet.detections if d.parent_track_id == parent
    ]
    return min(rows) if rows else tracklet.detections[0].source_row


def _duplicate_issues(normalized: NormalizedSequenceSet) -> list[Issue]:
    by_key: dict[tuple[str, int, str], list[Detection]] = {}
    for detection in normalized.detections:
        by_key.setdefault(detection.node_key, []).append(detection)
    issues: list[Issue] = []
    for (sequence_id, frame, track_id), group in sorted(by_key.items()):
        if len(group) < 2:
            continue
        rows = sorted(d.source_row for d in group)
        common: dict[str, Any] = {
            "severity": Severity.ERROR,
            "sequence_id": sequence_id,
            "track_ids": (track_id,),
            "frame_range": (frame, frame),
            "source_rows": rows,
            "observed": len(group),
            "threshold": 1,
            "limitations": (
                "The audit cannot tell which of the duplicate rows is correct; "
                "no row was dropped or merged.",
            ),
            "extra_evidence": {"node_key": [sequence_id, frame, track_id]},
        }
        issues.append(
            _issue(
                rule_id=RULE_DUPLICATE_NODE,
                explanation=(
                    f"Node key (sequence_id={sequence_id!r}, frame={frame}, "
                    f"track_id={track_id!r}) appears {len(group)} times; "
                    "exactly one detection per node key is allowed."
                ),
                **common,
            )
        )
        issues.append(
            _issue(
                rule_id=RULE_DUPLICATE_TRACK_FRAME,
                explanation=(
                    f"Tracklet {track_id!r} has {len(group)} detections in "
                    f"frame {frame}; a tracklet can be observed at most once "
                    "per frame."
                ),
                **common,
            )
        )
    return issues


def _parent_issues(graph: LineageGraph, config: AuditConfig) -> list[Issue]:
    sequence_id = graph.sequence_id
    by_id = {node.track_id: node for node in graph.nodes}
    issues: list[Issue] = []
    for child in graph.nodes:
        parents = _sorted_ids(child.parent_track_ids)
        if len(parents) > 1:
            declaration_rows = {
                parent: _first_declaration_row(child, parent)
                for parent in parents
            }
            declarations: list[dict[str, Any]] = [
                {"parent_track_id": parent, "source_row": declaration_rows[parent]}
                for parent in parents
            ]
            rows = [declaration_rows[parent] for parent in parents]
            edges = [[parent, child.track_id] for parent in parents]
            issues.append(
                _issue(
                    rule_id=RULE_INCONSISTENT_PARENT,
                    severity=Severity.ERROR,
                    sequence_id=sequence_id,
                    track_ids=(child.track_id,),
                    frame_range=(child.start_frame, child.end_frame),
                    source_rows=rows,
                    observed=list(parents),
                    threshold=1,
                    explanation=(
                        f"Tracklet {child.track_id!r} declares inconsistent "
                        f"parents {list(parents)!r} within one tracklet; a "
                        "tracklet has at most one parent."
                    ),
                    limitations=(
                        "Blank parent cells are ignored; only distinct "
                        "declared parents count as inconsistency.",
                    ),
                    extra_evidence={
                        "parent_track_ids": list(parents),
                        "parent_declarations": declarations,
                        "edges": edges,
                    },
                )
            )
            issues.append(
                _issue(
                    rule_id=RULE_MULTIPLE_PARENTS,
                    severity=Severity.ERROR,
                    sequence_id=sequence_id,
                    track_ids=_sorted_ids([child.track_id, *parents]),
                    frame_range=(child.start_frame, child.end_frame),
                    source_rows=rows,
                    observed=len(parents),
                    threshold=1,
                    explanation=(
                        f"UNSUPPORTED_FUSION: tracklet {child.track_id!r} "
                        f"declares {len(parents)} parents {list(parents)!r}. "
                        "Fusion (multiple parents) is not supported by this "
                        "auditor; every declared edge is kept and reported "
                        "instead of silently dropping one."
                    ),
                    limitations=(
                        "A genuine cell-fusion event would need a fusion-aware "
                        "model; this audit only flags it as unsupported.",
                    ),
                    discriminator=f"{child.track_id}<-{'+'.join(parents)}",
                    extra_evidence={
                        "child_track_id": child.track_id,
                        "parent_track_ids": list(parents),
                        "parent_declarations": declarations,
                        "edges": edges,
                        "fusion_semantics": "UNSUPPORTED_FUSION",
                    },
                )
            )
        for parent_id in parents:
            parent = by_id.get(parent_id)
            if parent is None:
                external = config.allow_external_parents
                issues.append(
                    _issue(
                        rule_id=RULE_PARENT_NOT_FOUND,
                        severity=Severity.INFO if external else Severity.ERROR,
                        sequence_id=sequence_id,
                        track_ids=_sorted_ids([child.track_id, parent_id]),
                        frame_range=(child.start_frame, child.start_frame),
                        source_rows=[_first_declaration_row(child, parent_id)],
                        observed=parent_id,
                        threshold="parent tracklet present in the same sequence",
                        explanation=(
                            f"Tracklet {child.track_id!r} declares parent "
                            f"{parent_id!r}, which does not exist in sequence "
                            f"{sequence_id!r}."
                            + (
                                " External parents are allowed by configuration, "
                                "so this is informational."
                                if external
                                else ""
                            )
                        ),
                        limitations=(
                            "The parent may exist outside the exported table; "
                            "enable allow_external_parents if that is expected.",
                        ),
                        discriminator=f"{parent_id}->{child.track_id}",
                        extra_evidence={
                            "child_track_id": child.track_id,
                            "parent_track_id": parent_id,
                            "edges": [[parent_id, child.track_id]],
                            "allow_external_parents": external,
                        },
                    )
                )
            elif parent.end_frame >= child.start_frame:
                issues.append(
                    _issue(
                        rule_id=RULE_PARENT_TIME_ORDER,
                        severity=Severity.ERROR,
                        sequence_id=sequence_id,
                        track_ids=_sorted_ids([parent_id, child.track_id]),
                        frame_range=(child.start_frame, parent.end_frame),
                        source_rows=[
                            _first_row_at_frame(parent, parent.end_frame),
                            _first_row_at_frame(child, child.start_frame),
                        ],
                        observed={
                            "parent_end_frame": parent.end_frame,
                            "child_start_frame": child.start_frame,
                        },
                        threshold="parent_end_frame < child_start_frame",
                        explanation=(
                            f"Parent {parent_id!r} ends at frame "
                            f"{parent.end_frame}, which is not before child "
                            f"{child.track_id!r} starts at frame "
                            f"{child.start_frame}; a parent must end strictly "
                            "before its child starts."
                        ),
                        limitations=(
                            "Frame numbers are compared as exported; a "
                            "misaligned frame offset between exports would "
                            "look the same.",
                        ),
                        discriminator=f"{parent_id}->{child.track_id}",
                        extra_evidence={
                            "parent_track_id": parent_id,
                            "child_track_id": child.track_id,
                            "parent_end_frame": parent.end_frame,
                            "child_start_frame": child.start_frame,
                            "edges": [[parent_id, child.track_id]],
                        },
                    )
                )
    return issues


def _cycle_issues(graph: LineageGraph) -> list[Issue]:
    by_id = {node.track_id: node for node in graph.nodes}
    issues: list[Issue] = []
    for component in find_cycles(graph):
        member_set = set(component)
        path = cycle_path(graph, component)
        edges = [
            [edge.parent_track_id, edge.child_track_id]
            for edge in graph.edges
            if edge.parent_track_id in member_set
            and edge.child_track_id in member_set
        ]
        rows = []
        for track_id in component:
            node = by_id[track_id]
            declared_inside = [
                p for p in node.parent_track_ids if p in member_set
            ]
            if declared_inside:
                rows.append(
                    min(
                        _first_declaration_row(node, p) for p in declared_inside
                    )
                )
        frame_range = (
            min(by_id[t].start_frame for t in component),
            max(by_id[t].end_frame for t in component),
        )
        issues.append(
            _issue(
                rule_id=RULE_LINEAGE_CYCLE,
                severity=Severity.ERROR,
                sequence_id=graph.sequence_id,
                track_ids=component,
                frame_range=frame_range,
                source_rows=rows,
                observed=list(path),
                threshold="acyclic parent-child graph",
                explanation=(
                    "Lineage cycle detected: "
                    + " -> ".join(path)
                    + ". A tracklet cannot be its own ancestor."
                ),
                limitations=(
                    "One concrete cycle is shown; the component may contain "
                    "further cyclic edges, all listed in the evidence.",
                ),
                extra_evidence={
                    "cycle_path": list(path),
                    "component_track_ids": list(component),
                    "edges": edges,
                },
            )
        )
    return issues


def _division_issues(graph: LineageGraph) -> list[Issue]:
    children = children_by_parent(graph)
    by_id = {node.track_id: node for node in graph.nodes}
    issues: list[Issue] = []
    for node in graph.nodes:
        declared: str
        allowed: tuple[int, ...]
        if DIVISION_COMPLETE in node.events:
            declared, allowed = DIVISION_COMPLETE, (2,)
        elif DIVISION_PARTIAL in node.events:
            declared, allowed = DIVISION_PARTIAL, (1, 2)
        else:
            # Undeclared division: a single (or any number of) children is
            # not a hard error (section 9.2 rule 7).
            continue
        child_ids = children.get(node.track_id, ())
        if len(child_ids) in allowed:
            continue
        event_rows = [
            d.source_row for d in node.detections if d.event == declared
        ]
        rows = [min(event_rows)] if event_rows else []
        rows.extend(
            _first_row_at_frame(by_id[c], by_id[c].start_frame)
            for c in child_ids
            if c in by_id
        )
        allowed_text = (
            "exactly 2 children"
            if declared == DIVISION_COMPLETE
            else "1 or 2 children"
        )
        issues.append(
            _issue(
                rule_id=RULE_DIVISION_COUNT,
                severity=Severity.ERROR,
                sequence_id=graph.sequence_id,
                track_ids=_sorted_ids([node.track_id, *child_ids]),
                frame_range=(node.end_frame, node.end_frame),
                source_rows=rows,
                observed=len(child_ids),
                threshold=list(allowed),
                explanation=(
                    f"Tracklet {node.track_id!r} declares {declared}, which "
                    f"requires {allowed_text}, but {len(child_ids)} "
                    f"child tracklet(s) declare it as parent: "
                    f"{list(child_ids)!r}."
                ),
                limitations=(
                    "Children are counted from declared parent references in "
                    "this table only; children exported elsewhere are not "
                    "visible to the audit.",
                ),
                discriminator=node.track_id,
                extra_evidence={
                    "parent_track_id": node.track_id,
                    "declared_event": declared,
                    "child_track_ids": list(child_ids),
                    "edges": [[node.track_id, c] for c in child_ids],
                },
            )
        )
    return issues


def _gap_issues(graph: LineageGraph, config: AuditConfig) -> list[Issue]:
    severity = Severity.ERROR if config.strict_continuity else Severity.WARN
    max_difference = config.max_gap_frames + 1
    issues: list[Issue] = []
    for node in graph.nodes:
        frames = sorted({d.frame for d in node.detections})
        for previous, current in zip(frames, frames[1:], strict=False):
            difference = current - previous
            if difference <= max_difference:
                continue
            missing = difference - 1
            issues.append(
                _issue(
                    rule_id=RULE_GAP_EXCEEDED,
                    severity=severity,
                    sequence_id=graph.sequence_id,
                    track_ids=(node.track_id,),
                    frame_range=(previous, current),
                    source_rows=[
                        _first_row_at_frame(node, previous),
                        _first_row_at_frame(node, current),
                    ],
                    observed=missing,
                    threshold=config.max_gap_frames,
                    explanation=(
                        f"Tracklet {node.track_id!r} is unobserved for "
                        f"{missing} frame(s) between frames {previous} and "
                        f"{current} (frame difference {difference}), exceeding "
                        f"max_gap_frames={config.max_gap_frames}."
                        + (
                            " Strict continuity is enabled, so this is an error."
                            if config.strict_continuity
                            else ""
                        )
                    ),
                    limitations=(
                        "Entering/leaving the field of view, occlusion and "
                        "dropped frames can cause legitimate gaps; a gap is "
                        "not by itself proof of a tracking error.",
                    ),
                    extra_evidence={
                        "previous_frame": previous,
                        "next_frame": current,
                        "frame_difference": difference,
                        "missing_frames": missing,
                        "max_gap_frames": config.max_gap_frames,
                        "strict_continuity": config.strict_continuity,
                    },
                )
            )
    return issues


def _timestamp_issues(graph: LineageGraph) -> list[Issue]:
    """FR-05 time order: timestamp must strictly increase with frame.

    Successive *timestamped* observations of one tracklet are compared in
    frame order (rows without a timestamp are skipped, never imputed).
    A decrease is ``TIME.TIMESTAMP_REVERSAL`` ERROR; an equal timestamp on
    two distinct frames is the same rule at WARN (repeated time may be a
    coarse timestamp resolution). Duplicate detections within one frame
    are represented by their earliest source row only -- the duplicate
    rules already report that violation.
    """
    issues: list[Issue] = []
    for node in graph.nodes:
        representative: dict[int, Detection] = {}
        for detection in sorted(
            node.detections, key=lambda d: (d.frame, d.source_row)
        ):
            if detection.timestamp is None:
                continue
            representative.setdefault(detection.frame, detection)
        ordered = [representative[frame] for frame in sorted(representative)]
        for previous, current in zip(ordered, ordered[1:], strict=False):
            assert previous.timestamp is not None
            assert current.timestamp is not None
            delta = current.timestamp - previous.timestamp
            if delta > 0:
                continue
            reversed_time = delta < 0
            issues.append(
                _issue(
                    rule_id=RULE_TIMESTAMP_REVERSAL,
                    severity=Severity.ERROR if reversed_time else Severity.WARN,
                    sequence_id=graph.sequence_id,
                    track_ids=(node.track_id,),
                    frame_range=(previous.frame, current.frame),
                    source_rows=[previous.source_row, current.source_row],
                    observed={
                        "previous_frame": previous.frame,
                        "frame": current.frame,
                        "previous_timestamp": previous.timestamp,
                        "timestamp": current.timestamp,
                        "timestamp_delta": delta,
                    },
                    threshold=(
                        "timestamp strictly increasing with frame "
                        "(timestamp_delta > 0)"
                    ),
                    explanation=(
                        f"Tracklet {node.track_id!r} timestamp "
                        + (
                            f"decreases from {previous.timestamp} at frame "
                            f"{previous.frame} to {current.timestamp} at "
                            f"frame {current.frame}; time runs backwards "
                            "inside one tracklet."
                            if reversed_time
                            else f"repeats {current.timestamp} at frames "
                            f"{previous.frame} and {current.frame}; two "
                            "distinct frames carry the same timestamp."
                        )
                    ),
                    limitations=(
                        (
                            "Timestamps are compared as exported; a clock "
                            "reset, a descending sort, or merged exports "
                            "with different time origins look the same. "
                            "Rows without a timestamp are skipped."
                        )
                        if reversed_time
                        else (
                            "A coarse timestamp resolution can legitimately "
                            "stamp two frames alike; this is a warning, "
                            "not proof of an export error."
                        ),
                    ),
                    extra_evidence={
                        "previous_frame": previous.frame,
                        "frame": current.frame,
                        "previous_timestamp": previous.timestamp,
                        "timestamp": current.timestamp,
                        "timestamp_delta": delta,
                    },
                )
            )
    return issues


def run_structural_rules(
    normalized: NormalizedSequenceSet,
    config: AuditConfig | None = None,
) -> list[Issue]:
    """Run all hard structural rules; see the module docstring.

    Raises ``ValueError`` for a negative ``max_gap_frames``. Validation
    issues already present on ``normalized`` are not repeated here; T006
    merges rule outputs.
    """
    cfg = config if config is not None else AuditConfig()
    if cfg.max_gap_frames < 0:
        raise ValueError("max_gap_frames must be non-negative")
    issues = _duplicate_issues(normalized)
    for graph in build_graphs(normalized):
        issues.extend(_parent_issues(graph, cfg))
        issues.extend(_cycle_issues(graph))
        issues.extend(_division_issues(graph))
        issues.extend(_gap_issues(graph, cfg))
        issues.extend(_timestamp_issues(graph))
    issues.sort(
        key=lambda i: (
            i.sequence_id,
            i.rule_id,
            tuple(track_sort_key(t) for t in i.track_ids),
            i.frame_range or (0, 0),
            i.issue_id,
        )
    )
    return issues
