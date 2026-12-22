"""Lineage graph view: tracklet nodes layered by time, parent-child edges.

Spec anchors: PROJECT_BOOK.md FR-04 / section 6.2B (tracklet nodes,
parent-child directed edges, time left-to-right, anomalous edges coloured,
clicking a node or edge locates the corresponding issue, and selecting an
issue locates the corresponding edge/track) and section 6.1 (red ERROR,
orange WARN, grey UNDETERMINED/UNASSESSED; colour is status, never a
biological conclusion). Acceptance anchor A9: import -> map -> audit ->
click the anomalous edge -> export.

Layout: one horizontal lane per tracklet; the lane segment spans the
tracklet's frame range, so time layering is literal -- a parent lane ends
before its child lane starts in a well-formed lineage, and a
PARENT_TIME_ORDER violation is visible as overlap.

Click location (FR-04/A9, T013 review P1-3): every node/edge trace
carries ``customdata`` identifying it (``["node", sequence, track]`` /
``["edge", sequence, parent, child]``) and a midpoint marker, and the
chart is rendered with ``on_select="rerun"`` / ``selection_mode=
"points"`` (streamlit 1.69). :func:`resolve_plotly_selection` maps the
clicked point to the worst issue touching that node/edge (or to the
track itself when no issue touches it); the app then moves the issue
selector and the track inspector to it. The selectbox linkage (select
an issue -> graph/inspector jump to it) is retained alongside.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import plotly.graph_objects as go  # type: ignore[import-untyped]
import streamlit as st

from celllineage.core.types import (
    AuditReport,
    Issue,
    NormalizedSequenceSet,
    Severity,
    Tracklet,
)
from celllineage.ui.overview import SEVERITY_COLORS, worst_severity

__all__ = [
    "LineageSelection",
    "build_lineage_figure",
    "edge_severity",
    "render_lineage_view",
    "resolve_plotly_selection",
    "selection_signature",
]

_NEUTRAL_EDGE = "#b0b7bd"
_NEUTRAL_NODE = "#2e6f8e"

_SEVERITY_RANK = {
    Severity.ERROR: 0,
    Severity.WARN: 1,
    Severity.UNDETERMINED: 2,
    Severity.UNASSESSED: 3,
    Severity.INFO: 4,
}


@dataclass(frozen=True)
class LineageSelection:
    """A clicked lineage node/edge resolved against the report.

    ``issue_id`` is the worst issue touching the clicked node/edge, or
    ``None`` when no issue touches it (the inspector then shows the
    clicked track itself). ``focus_track_id`` is the track the
    inspector should show: the node itself, or an edge's child (the
    parent may be absent from the table). ``signature`` identifies the
    raw selection event so the app can tell a new click from the same
    selection persisting across reruns.
    """

    kind: str  # "node" or "edge"
    sequence_id: str
    track_ids: tuple[str, ...]
    focus_track_id: str
    issue_id: str | None
    signature: str

    @property
    def label(self) -> str:
        if self.kind == "edge" and len(self.track_ids) == 2:
            return f"edge {self.track_ids[0]} -> {self.track_ids[1]}"
        return f"track {self.focus_track_id}"


def _track_sort_key(track_id: str) -> tuple[int, str]:
    try:
        return (int(track_id), track_id)
    except ValueError:
        return (10**9, track_id)


def _issues_for_track(issues: Sequence[Issue], sequence_id: str, track_id: str) -> list[Issue]:
    return [
        issue
        for issue in issues
        if issue.sequence_id == sequence_id and track_id in issue.track_ids
    ]


def edge_severity(
    issues: Sequence[Issue], sequence_id: str, parent_id: str, child_id: str
) -> Severity | None:
    """Worst severity touching either end of a parent-child edge.

    An issue naming both ends (division count, parent time order, cycle)
    colours the edge directly; an issue naming only the child or only the
    parent (duplicate node, gap) still marks the edge so selecting that
    issue locates it in the graph.
    """
    touching = [
        issue
        for issue in issues
        if issue.sequence_id == sequence_id
        and (parent_id in issue.track_ids or child_id in issue.track_ids)
    ]
    return worst_severity(touching)


def _selection_points(event: Any) -> list[Mapping[str, Any]]:
    """Selected points from a plotly chart event, however it is shaped.

    Streamlit 1.69 returns a ``PlotlyState`` (a dict with a
    ``"selection"`` mapping holding ``"points"``); AppTest injection and
    older shapes may hand over plain dicts. Anything unrecognised means
    "no selection", never an exception in the page.
    """
    selection: Any = None
    if isinstance(event, Mapping):
        selection = event.get("selection", event)
    elif event is not None:
        selection = getattr(event, "selection", None)
    if not isinstance(selection, Mapping):
        return []
    points = selection.get("points")
    if not isinstance(points, (list, tuple)):
        return []
    return [point for point in points if isinstance(point, Mapping)]


def selection_signature(event: Any) -> str:
    """Stable identity of a raw selection event (``""`` when empty)."""
    points = _selection_points(event)
    if not points:
        return ""
    identity = [
        {
            "curve_number": point.get("curve_number"),
            "point_number": point.get("point_number", point.get("point_index")),
            "customdata": point.get("customdata"),
        }
        for point in points
    ]
    return json.dumps(identity, sort_keys=True, default=str)


def _worst_issue(candidates: Sequence[Issue]) -> Issue | None:
    """Deterministic worst issue: severity, then earliest frame, then id."""
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda issue: (
            _SEVERITY_RANK[issue.severity],
            issue.frame_range[0] if issue.frame_range is not None else 10**9,
            issue.rule_id,
            issue.issue_id,
        ),
    )


def resolve_plotly_selection(event: Any, report: AuditReport) -> LineageSelection | None:
    """Map a plotly click selection to the issue/track it locates.

    Node click: the worst issue naming that track in that sequence.
    Edge click: the worst issue naming both ends (division count,
    parent time order, cycle); failing that, the worst issue touching
    either end, matching the edge colouring. When no issue touches the
    clicked node/edge, ``issue_id`` is ``None`` and the caller locates
    the track in the inspector instead. Malformed or empty selections
    resolve to ``None``.
    """
    signature = selection_signature(event)
    for point in _selection_points(event):
        customdata = point.get("customdata")
        if not isinstance(customdata, (list, tuple)) or not customdata:
            continue
        parts = [str(part) for part in customdata]
        if parts[0] == "node" and len(parts) == 3:
            _, sequence_id, track_id = parts
            issue = _worst_issue(
                _issues_for_track(report.issues, sequence_id, track_id)
            )
            return LineageSelection(
                kind="node",
                sequence_id=sequence_id,
                track_ids=(track_id,),
                focus_track_id=track_id,
                issue_id=issue.issue_id if issue is not None else None,
                signature=signature,
            )
        if parts[0] == "edge" and len(parts) == 4:
            _, sequence_id, parent_id, child_id = parts
            both_ends = [
                issue
                for issue in report.issues
                if issue.sequence_id == sequence_id
                and parent_id in issue.track_ids
                and child_id in issue.track_ids
            ]
            touching = [
                issue
                for issue in report.issues
                if issue.sequence_id == sequence_id
                and (parent_id in issue.track_ids or child_id in issue.track_ids)
            ]
            issue = _worst_issue(both_ends) or _worst_issue(touching)
            return LineageSelection(
                kind="edge",
                sequence_id=sequence_id,
                track_ids=(parent_id, child_id),
                focus_track_id=child_id,
                issue_id=issue.issue_id if issue is not None else None,
                signature=signature,
            )
    return None


def build_lineage_figure(
    normalized: NormalizedSequenceSet,
    report: AuditReport,
    sequence_id: str,
    selected_issue: Issue | None = None,
) -> Any:
    """Plotly figure of one sequence's lineage graph (pure, testable)."""
    tracklets = sorted(
        normalized.tracklets_for(sequence_id),
        key=lambda t: (t.start_frame, _track_sort_key(t.track_id)),
    )
    lanes: dict[str, int] = {
        tracklet.track_id: len(tracklets) - index
        for index, tracklet in enumerate(tracklets)
    }
    by_id: dict[str, Tracklet] = {t.track_id: t for t in tracklets}
    selected_tracks = (
        set(selected_issue.track_ids)
        if selected_issue is not None and selected_issue.sequence_id == sequence_id
        else set()
    )

    figure = go.Figure()

    # Parent-child edges first, so node segments draw on top.
    for edge in report.graph.edges:
        if edge.sequence_id != sequence_id:
            continue
        parent = by_id.get(edge.parent_track_id)
        child = by_id.get(edge.child_track_id)
        if child is None:
            continue
        severity = edge_severity(
            report.issues, sequence_id, edge.parent_track_id, edge.child_track_id
        )
        colour = SEVERITY_COLORS[severity] if severity is not None else _NEUTRAL_EDGE
        highlighted = bool({edge.parent_track_id, edge.child_track_id} & selected_tracks)
        child_lane = lanes[edge.child_track_id]
        # customdata identifies the edge to the click handler; the
        # midpoint marker (on the segment, so the line is unchanged)
        # gives the edge a clickable point between its ends.
        edge_customdata = [
            ["edge", sequence_id, edge.parent_track_id, edge.child_track_id]
        ] * 3
        if parent is None:
            # Declared parent absent from the table: draw a stub into the
            # child start so the dangling reference stays visible.
            figure.add_trace(
                go.Scatter(
                    x=[child.start_frame - 2, child.start_frame - 1, child.start_frame],
                    y=[child_lane, child_lane, child_lane],
                    mode="lines+markers",
                    line={"color": colour, "width": 4 if highlighted else 2, "dash": "dot"},
                    marker={"symbol": "triangle-right", "size": 10, "color": colour},
                    customdata=edge_customdata,
                    name=f"{edge.parent_track_id} -> {edge.child_track_id} (parent absent)",
                    hovertext=(
                        f"parent {edge.parent_track_id} not in table -> "
                        f"child {edge.child_track_id} (click to locate its issue)"
                    ),
                    showlegend=False,
                )
            )
            continue
        parent_lane = lanes[edge.parent_track_id]
        figure.add_trace(
            go.Scatter(
                x=[
                    parent.end_frame,
                    (parent.end_frame + child.start_frame) / 2,
                    child.start_frame,
                ],
                y=[parent_lane, (parent_lane + child_lane) / 2, child_lane],
                mode="lines+markers",
                line={"color": colour, "width": 4 if highlighted else 2},
                marker={"symbol": "triangle-right", "size": 10, "color": colour},
                customdata=edge_customdata,
                name=f"{edge.parent_track_id} -> {edge.child_track_id}",
                hovertext=(
                    f"{edge.parent_track_id} (ends frame {parent.end_frame}) -> "
                    f"{edge.child_track_id} (starts frame {child.start_frame})"
                    + (f"; worst issue: {severity.value}" if severity else "")
                    + " (click to locate its issue)"
                ),
                showlegend=False,
            )
        )

    # Tracklet lanes: segment = observed frame span, marker = first frame.
    for tracklet in tracklets:
        lane = lanes[tracklet.track_id]
        severity = worst_severity(
            _issues_for_track(report.issues, sequence_id, tracklet.track_id)
        )
        colour = SEVERITY_COLORS[severity] if severity is not None else _NEUTRAL_NODE
        highlighted = tracklet.track_id in selected_tracks
        parent_label = tracklet.parent_track_id or "none declared"
        figure.add_trace(
            go.Scatter(
                x=[
                    tracklet.start_frame,
                    (tracklet.start_frame + tracklet.end_frame) / 2,
                    tracklet.end_frame,
                ],
                y=[lane, lane, lane],
                mode="lines+markers+text",
                line={"color": colour, "width": 7 if highlighted else 4},
                marker={"size": 9 if highlighted else 6, "color": colour},
                customdata=[["node", sequence_id, tracklet.track_id]] * 3,
                text=[tracklet.track_id, "", ""],
                textposition="middle left",
                name=f"track {tracklet.track_id}",
                hovertext=(
                    f"track {tracklet.track_id}: frames "
                    f"{tracklet.start_frame}-{tracklet.end_frame}, "
                    f"{len(tracklet.detections)} detection(s), "
                    f"parent: {parent_label}"
                    + (f", worst issue: {severity.value}" if severity else "")
                    + " (click to locate its issue)"
                ),
                showlegend=False,
            )
        )

    if selected_issue is not None and selected_issue.sequence_id == sequence_id:
        label = f"{selected_issue.severity.value} {selected_issue.rule_id}"
        if selected_issue.frame_range is not None:
            figure.add_vrect(
                x0=selected_issue.frame_range[0],
                x1=selected_issue.frame_range[1],
                fillcolor=SEVERITY_COLORS[selected_issue.severity],
                opacity=0.12,
                line_width=0,
                annotation_text=label,
                annotation_position="top left",
            )

    figure.update_layout(
        title=f"Lineage graph -- {sequence_id} (time left to right)",
        xaxis_title="Frame",
        yaxis_title="Tracklet lane",
        yaxis={"showticklabels": False},
        height=max(320, 44 * len(tracklets) + 120),
        margin={"l": 50, "r": 20, "t": 50, "b": 40},
    )
    return figure


def render_lineage_view(
    normalized: NormalizedSequenceSet,
    report: AuditReport,
    selected_issue: Issue | None = None,
) -> LineageSelection | None:
    """Render the lineage graph; return the clicked node/edge, if any.

    Selecting an issue moves the graph to that issue's sequence (selectbox
    linkage); the user can still switch sequence manually afterwards.
    Clicking a node lane or an edge (FR-04/A9) reruns the app with the
    plotly selection, which is resolved here against the report; the
    caller applies it to the issue selector and track inspector. A
    stale selection from another sequence (left over after a manual
    sequence switch) is ignored.
    """
    st.subheader("Lineage graph")
    sequences = list(normalized.sequence_ids)
    if not sequences:
        st.info("No tracklets to draw.")
        return None
    if selected_issue is not None:
        marker = st.session_state.get("_lineage_located_issue")
        if marker != selected_issue.issue_id:
            st.session_state["_lineage_located_issue"] = selected_issue.issue_id
            if selected_issue.sequence_id in sequences:
                st.session_state["lineage_sequence"] = selected_issue.sequence_id
    if st.session_state.get("lineage_sequence") not in sequences:
        st.session_state["lineage_sequence"] = sequences[0]
    sequence_id = st.selectbox("Sequence (lineage graph)", sequences, key="lineage_sequence")
    event = st.plotly_chart(
        build_lineage_figure(normalized, report, str(sequence_id), selected_issue),
        width="stretch",
        key="lineage_chart",
        on_select="rerun",
        selection_mode="points",
    )
    st.caption(
        "Click a tracklet lane or a parent -> child edge to locate its "
        "worst issue in the selector and inspector below. Each lane is "
        "one tracklet spanning its observed frames; arrows are declared "
        "parent -> child edges. Red = ERROR, orange = WARN, grey = "
        "UNDETERMINED/UNASSESSED (abstention, not a pass). A dotted stub "
        "means the declared parent is absent from the table. Colour is "
        "audit status only, not a biological conclusion."
    )
    selection = resolve_plotly_selection(event, report)
    if selection is None or selection.sequence_id != str(sequence_id):
        return None
    return selection
