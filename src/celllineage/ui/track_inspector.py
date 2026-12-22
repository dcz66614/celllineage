"""Track inspector and issue detail (T010).

Spec anchors: PROJECT_BOOK.md section 6.2C (XY trajectory plot coloured by
tracklet, frame range, per-track frame/x/y/z, delta-t, speed, acceleration
and optional area/intensity), section 6.2D (issue detail: minimal evidence,
observed values against thresholds, limitations; no automatic repair
control anywhere) and section 9.4 (a pairwise ID-swap candidate shows the
same-assignment and swapped-assignment costs side by side; it only means
the swapped assignment fits constant-velocity motion better and does not
prove the identities were exchanged).

ERROR, WARN, UNDETERMINED and UNASSESSED are rendered distinctly, and the
two abstentions are labelled as such -- never as passes.
"""

from __future__ import annotations

import json
import math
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
from celllineage.ui.overview import SEVERITY_COLORS

__all__ = [
    "build_track_figure",
    "render_issue_detail",
    "render_track_inspector",
    "track_table",
]

_TRACK_COLOURS = (
    "#2e6f8e", "#c0392b", "#27ae60", "#8e44ad", "#d35400",
    "#16a085", "#b7950b", "#6e5100", "#1a5276", "#922b21",
)

_SEVERITY_BLURB: dict[Severity, str] = {
    Severity.ERROR: "ERROR -- a hard invariant is violated; the evidence below is decisive.",
    Severity.WARN: "WARN -- a risk flag under the stated assumptions; review manually.",
    Severity.UNDETERMINED: (
        "UNDETERMINED -- abstention: coordinates and IDs alone cannot decide "
        "this case. It is not a pass and not a finding."
    ),
    Severity.UNASSESSED: (
        "UNASSESSED -- abstention: the rule lacked the samples it needs. "
        "It is not a pass."
    ),
    Severity.INFO: "INFO -- contextual note, not a finding.",
}


def _track_sort_key(track_id: str) -> tuple[int, str]:
    try:
        return (int(track_id), track_id)
    except ValueError:
        return (10**9, track_id)


def track_table(tracklet: Tracklet) -> list[dict[str, Any]]:
    """Per-detection rows with delta-t, speed and acceleration (section 9.3).

    Speed is Euclidean distance per frame step (coordinate unit / frame);
    acceleration is the change of the velocity vector over the mean step,
    matching the motion-rule definition. Duplicate-frame detections keep
    their row with ``None`` speed rather than dividing by zero.
    """
    rows: list[dict[str, Any]] = []
    previous_velocity: tuple[float, ...] | None = None
    previous_dt: float | None = None
    detections = tracklet.detections
    for index, detection in enumerate(detections):
        row: dict[str, Any] = {
            "frame": detection.frame,
            "x": detection.x,
            "y": detection.y,
            "z": detection.z,
            "delta_frames": None,
            "speed_per_frame": None,
            "acceleration_per_frame2": None,
            "area": detection.area,
            "mean_intensity": detection.mean_intensity,
            "source_row": detection.source_row,
        }
        if index > 0:
            earlier = detections[index - 1]
            dt = detection.frame - earlier.frame
            row["delta_frames"] = dt
            if dt > 0:
                delta = tuple(
                    b - a
                    for a, b in zip(earlier.position, detection.position, strict=False)
                )
                velocity = tuple(component / dt for component in delta)
                row["speed_per_frame"] = math.sqrt(sum(v * v for v in velocity))
                if previous_velocity is not None and previous_dt is not None:
                    mean_dt = (dt + previous_dt) / 2.0
                    accel = tuple(
                        (v - u) / mean_dt
                        for u, v in zip(previous_velocity, velocity, strict=False)
                    )
                    row["acceleration_per_frame2"] = math.sqrt(
                        sum(a * a for a in accel)
                    )
                previous_velocity = velocity
                previous_dt = float(dt)
        rows.append(row)
    return rows


def build_track_figure(
    normalized: NormalizedSequenceSet,
    sequence_id: str,
    selected_track_ids: Sequence[str] = (),
    selected_issue: Issue | None = None,
    frame_range: tuple[int, int] | None = None,
) -> Any:
    """XY trajectory plot for one sequence, selected tracks emphasised."""
    tracklets = sorted(
        normalized.tracklets_for(sequence_id),
        key=lambda t: _track_sort_key(t.track_id),
    )
    selected = set(selected_track_ids)
    figure = go.Figure()
    for index, tracklet in enumerate(tracklets):
        detections = [
            d
            for d in tracklet.detections
            if frame_range is None or frame_range[0] <= d.frame <= frame_range[1]
        ]
        if not detections:
            continue
        emphasised = tracklet.track_id in selected
        colour = _TRACK_COLOURS[index % len(_TRACK_COLOURS)]
        figure.add_trace(
            go.Scatter(
                x=[d.x for d in detections],
                y=[d.y for d in detections],
                mode="lines+markers",
                line={"color": colour, "width": 3.5 if emphasised else 1.2},
                marker={"size": 7 if emphasised else 4, "color": colour},
                opacity=1.0 if emphasised or not selected else 0.35,
                name=f"track {tracklet.track_id}",
                hovertext=[
                    f"track {tracklet.track_id} frame {d.frame} "
                    f"({d.x:g}, {d.y:g}) source row {d.source_row}"
                    for d in detections
                ],
            )
        )
    if (
        selected_issue is not None
        and selected_issue.sequence_id == sequence_id
        and selected_issue.frame_range is not None
    ):
        low, high = selected_issue.frame_range
        points = [
            d
            for tracklet in tracklets
            if tracklet.track_id in selected_issue.track_ids
            for d in tracklet.detections
            if low <= d.frame <= high
        ]
        if points:
            figure.add_trace(
                go.Scatter(
                    x=[d.x for d in points],
                    y=[d.y for d in points],
                    mode="markers",
                    marker={
                        "symbol": "star",
                        "size": 16,
                        "color": SEVERITY_COLORS[selected_issue.severity],
                        "line": {"width": 1, "color": "#1a1a1a"},
                    },
                    name=f"issue frames {low}-{high}",
                    hovertext=[
                        f"track {d.track_id} frame {d.frame} (issue range)"
                        for d in points
                    ],
                )
            )
    unit = normalized.coordinate_unit
    figure.update_layout(
        title=f"XY trajectories -- {sequence_id}",
        xaxis_title=f"x ({unit})",
        yaxis_title=f"y ({unit})",
        yaxis={"scaleanchor": "x"},
        height=460,
        margin={"l": 50, "r": 20, "t": 50, "b": 40},
        legend={"orientation": "h"},
    )
    return figure


def _evidence_rows(issue: Issue) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for key in sorted(issue.evidence):
        value = issue.evidence[key]
        if isinstance(value, float):
            rendered = f"{value:.6g}"
        elif isinstance(value, (list, dict)):
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
        else:
            rendered = str(value)
        rows.append({"evidence": key, "value": rendered})
    return rows


def _render_swap_costs(issue: Issue) -> None:
    """Same- vs swapped-assignment cost contrast for swap candidates."""
    evidence = issue.evidence
    same_cost = evidence.get("same_cost")
    swap_cost = evidence.get("swap_cost")
    if not isinstance(same_cost, (int, float)) or not isinstance(swap_cost, (int, float)):
        return
    st.markdown("**Assignment cost contrast (constant-velocity model)**")
    columns = st.columns(3)
    columns[0].metric("Same-assignment cost C_same", f"{float(same_cost):.6g}")
    columns[1].metric("Swapped-assignment cost C_swap", f"{float(swap_cost):.6g}")
    ratio = evidence.get("improvement_ratio")
    columns[2].metric(
        "Ratio C_swap / C_same",
        f"{float(ratio):.6g}" if isinstance(ratio, (int, float)) else "n/a",
    )
    figure = go.Figure(
        go.Bar(
            x=["same assignment", "swapped assignment"],
            y=[float(same_cost), float(swap_cost)],
            marker_color=["#5d6d7e", "#e67e22"],
        )
    )
    figure.update_layout(
        yaxis_title="Squared-residual cost (coordinate unit^2)",
        height=260,
        margin={"l": 50, "r": 20, "t": 20, "b": 40},
    )
    st.plotly_chart(figure, width="stretch")
    st.caption(
        "A lower swapped-assignment cost only means that assignment fits "
        "constant-velocity motion better for this transition. It does not "
        "prove the identities were exchanged; appearance or ground-truth "
        "information would be needed for that, and this audit has neither."
    )


def render_issue_detail(issue: Issue) -> None:
    """Evidence, explanation and limitations for one issue (section 6.2D)."""
    st.subheader("Issue detail")
    blurb = _SEVERITY_BLURB[issue.severity]
    if issue.severity is Severity.ERROR:
        st.error(blurb)
    elif issue.severity is Severity.WARN:
        st.warning(blurb)
    else:
        st.info(blurb)
    frame_label = (
        f"{issue.frame_range[0]}-{issue.frame_range[1]}"
        if issue.frame_range is not None
        else "n/a"
    )
    st.markdown(
        f"**Rule:** `{issue.rule_id}`  \n"
        f"**Issue ID:** `{issue.issue_id}`  \n"
        f"**Sequence:** {issue.sequence_id} · "
        f"**Tracks:** {', '.join(issue.track_ids) or 'n/a'} · "
        f"**Frames:** {frame_label}"
    )
    if issue.explanation:
        st.markdown(f"**Explanation:** {issue.explanation}")
    _render_swap_costs(issue)
    rows = _evidence_rows(issue)
    if rows:
        st.markdown("**Evidence (observed values and thresholds)**")
        st.dataframe(rows, width="stretch", hide_index=True)
    if issue.limitations:
        st.markdown("**Limitations**")
        for limitation in issue.limitations:
            st.markdown(f"- {limitation}")
    st.caption(
        "This audit only reports evidence for manual review; it never "
        "edits, reconnects or renames trajectories."
    )


def render_track_inspector(
    normalized: NormalizedSequenceSet,
    report: AuditReport,
    selected_issue: Issue | None = None,
) -> None:
    """XY plot, per-track table and issue detail, linked to the selector."""
    st.subheader("Track inspector")
    sequences = list(normalized.sequence_ids)
    if not sequences:
        st.info("No tracklets to inspect.")
        return
    if selected_issue is not None:
        marker = st.session_state.get("_inspector_located_issue")
        if marker != selected_issue.issue_id:
            st.session_state["_inspector_located_issue"] = selected_issue.issue_id
            if selected_issue.sequence_id in sequences:
                st.session_state["inspector_sequence"] = selected_issue.sequence_id
            if selected_issue.track_ids:
                st.session_state["inspector_track"] = selected_issue.track_ids[0]
    if st.session_state.get("inspector_sequence") not in sequences:
        st.session_state["inspector_sequence"] = sequences[0]
    sequence_id = str(
        st.selectbox("Sequence (track inspector)", sequences, key="inspector_sequence")
    )
    tracklets = sorted(
        normalized.tracklets_for(sequence_id),
        key=lambda t: _track_sort_key(t.track_id),
    )
    track_ids = [t.track_id for t in tracklets]
    if st.session_state.get("inspector_track") not in track_ids:
        st.session_state["inspector_track"] = track_ids[0] if track_ids else None
    track_id = st.selectbox("Track", track_ids, key="inspector_track")

    frames = [d.frame for t in tracklets for d in t.detections]
    frame_range: tuple[int, int] | None = None
    if frames and min(frames) < max(frames):
        chosen = st.slider(
            "Frame range",
            min_value=min(frames),
            max_value=max(frames),
            value=(min(frames), max(frames)),
            key=f"inspector_frames_{sequence_id}",
        )
        frame_range = (int(chosen[0]), int(chosen[1]))

    emphasised: list[str] = [str(track_id)] if track_id is not None else []
    if selected_issue is not None and selected_issue.sequence_id == sequence_id:
        for issue_track in selected_issue.track_ids:
            if issue_track not in emphasised:
                emphasised.append(issue_track)
    st.plotly_chart(
        build_track_figure(
            normalized, sequence_id, emphasised, selected_issue, frame_range
        ),
        width="stretch",
    )
    st.caption(
        "Colour distinguishes tracklets only. Stars mark the selected "
        "issue's frame range on its tracks."
    )

    chosen_tracklet = next((t for t in tracklets if t.track_id == track_id), None)
    if chosen_tracklet is not None:
        st.markdown(
            f"**Track {chosen_tracklet.track_id}** -- frames "
            f"{chosen_tracklet.start_frame}-{chosen_tracklet.end_frame}, "
            f"parent: {chosen_tracklet.parent_track_id or 'none declared'}, "
            f"speed in {normalized.coordinate_unit}/frame."
        )
        st.dataframe(
            track_table(chosen_tracklet), width="stretch", hide_index=True
        )

    if selected_issue is not None:
        render_issue_detail(selected_issue)
    else:
        st.info("Select an issue above to see its evidence and limitations.")
