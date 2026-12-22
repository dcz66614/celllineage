"""Lineage graph view: tracklet nodes layered by time, parent-child edges.

Spec anchors: PROJECT_BOOK.md FR-04 / section 6.2B (tracklet nodes,
parent-child directed edges, time left-to-right, anomalous edges coloured,
selecting an issue locates the corresponding edge/track) and section 6.1
(red ERROR, orange WARN, grey UNDETERMINED/UNASSESSED; colour is status,
never a biological conclusion).

Layout: one horizontal lane per tracklet; the lane segment spans the
tracklet's frame range, so time layering is literal -- a parent lane ends
before its child lane starts in a well-formed lineage, and a
PARENT_TIME_ORDER violation is visible as overlap. Issue location is via
the issue selector (selectbox linkage); the selected issue's tracks and
edges are drawn thicker and annotated. No plotly click event is required.
"""

from __future__ import annotations

from collections.abc import Sequence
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

__all__ = ["build_lineage_figure", "edge_severity", "render_lineage_view"]

_NEUTRAL_EDGE = "#b0b7bd"
_NEUTRAL_NODE = "#2e6f8e"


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
        if parent is None:
            # Declared parent absent from the table: draw a stub into the
            # child start so the dangling reference stays visible.
            figure.add_trace(
                go.Scatter(
                    x=[child.start_frame - 2, child.start_frame],
                    y=[child_lane, child_lane],
                    mode="lines+markers",
                    line={"color": colour, "width": 4 if highlighted else 2, "dash": "dot"},
                    marker={"symbol": "triangle-right", "size": 10, "color": colour},
                    name=f"{edge.parent_track_id} -> {edge.child_track_id} (parent absent)",
                    hovertext=(
                        f"parent {edge.parent_track_id} not in table -> "
                        f"child {edge.child_track_id}"
                    ),
                    showlegend=False,
                )
            )
            continue
        parent_lane = lanes[edge.parent_track_id]
        figure.add_trace(
            go.Scatter(
                x=[parent.end_frame, child.start_frame],
                y=[parent_lane, child_lane],
                mode="lines+markers",
                line={"color": colour, "width": 4 if highlighted else 2},
                marker={"symbol": "triangle-right", "size": 10, "color": colour},
                name=f"{edge.parent_track_id} -> {edge.child_track_id}",
                hovertext=(
                    f"{edge.parent_track_id} (ends frame {parent.end_frame}) -> "
                    f"{edge.child_track_id} (starts frame {child.start_frame})"
                    + (f"; worst issue: {severity.value}" if severity else "")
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
                x=[tracklet.start_frame, tracklet.end_frame],
                y=[lane, lane],
                mode="lines+markers+text",
                line={"color": colour, "width": 7 if highlighted else 4},
                marker={"size": 9 if highlighted else 6, "color": colour},
                text=[tracklet.track_id, ""],
                textposition="middle left",
                name=f"track {tracklet.track_id}",
                hovertext=(
                    f"track {tracklet.track_id}: frames "
                    f"{tracklet.start_frame}-{tracklet.end_frame}, "
                    f"{len(tracklet.detections)} detection(s), "
                    f"parent: {parent_label}"
                    + (f", worst issue: {severity.value}" if severity else "")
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
) -> str | None:
    """Render the lineage graph; returns the sequence being shown.

    Selecting an issue moves the graph to that issue's sequence (selectbox
    linkage); the user can still switch sequence manually afterwards.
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
    st.plotly_chart(
        build_lineage_figure(normalized, report, str(sequence_id), selected_issue),
        width="stretch",
    )
    st.caption(
        "Each lane is one tracklet spanning its observed frames; arrows are "
        "declared parent -> child edges. Red = ERROR, orange = WARN, grey = "
        "UNDETERMINED/UNASSESSED (abstention, not a pass). A dotted stub "
        "means the declared parent is absent from the table. Colour is "
        "audit status only, not a biological conclusion."
    )
    return str(sequence_id)
