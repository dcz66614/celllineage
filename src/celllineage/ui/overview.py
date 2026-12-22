"""Audit overview: KPI tiles, rule-category counts, severity filter (T009).

Spec anchors: PROJECT_BOOK.md section 6.2B (KPI: detections, tracklets,
lineage components, ERROR/WARN/UNDETERMINED; rule-category chart; severity
filter) and section 6.1 (colour expresses status only -- red ERROR, orange
WARN, grey UNDETERMINED/UNASSESSED -- and every chart is backed by numbers
in a table). UNDETERMINED and UNASSESSED are abstentions, not passes, and
the overview says so next to their counts.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

import plotly.graph_objects as go  # type: ignore[import-untyped]
import streamlit as st

from celllineage.core.types import AuditReport, Issue, Severity

__all__ = [
    "SEVERITY_COLORS",
    "SEVERITY_ORDER",
    "filter_issues",
    "issue_rows",
    "kpi_values",
    "render_overview",
    "rule_category_counts",
    "worst_severity",
]

SEVERITY_ORDER: tuple[Severity, ...] = (
    Severity.ERROR,
    Severity.WARN,
    Severity.UNDETERMINED,
    Severity.UNASSESSED,
    Severity.INFO,
)

SEVERITY_COLORS: dict[Severity, str] = {
    Severity.ERROR: "#c0392b",
    Severity.WARN: "#e67e22",
    Severity.UNDETERMINED: "#7f8c8d",
    Severity.UNASSESSED: "#95a5a6",
    Severity.INFO: "#5d6d7e",
}

_SEVERITY_RANK = {severity: rank for rank, severity in enumerate(SEVERITY_ORDER)}


def worst_severity(issues: Iterable[Issue]) -> Severity | None:
    """Most severe severity among ``issues`` (ERROR first), or ``None``."""
    severities = [issue.severity for issue in issues]
    if not severities:
        return None
    return min(severities, key=lambda severity: _SEVERITY_RANK[severity])


def kpi_values(report: AuditReport) -> dict[str, int]:
    """KPI counts for the overview tiles, straight from the report summary.

    ``undetermined`` in the summary counts UNDETERMINED + UNASSESSED (both
    abstentions); the two are also broken out separately here so the UI
    never merges them silently.
    """
    counts = Counter(issue.severity for issue in report.issues)
    summary = report.summary
    return {
        "detections": summary.detections,
        "tracklets": summary.tracklets,
        "lineage_components": summary.lineage_components,
        "sequences": summary.sequences,
        "error": counts[Severity.ERROR],
        "warn": counts[Severity.WARN],
        "undetermined": counts[Severity.UNDETERMINED],
        "unassessed": counts[Severity.UNASSESSED],
        "info": counts[Severity.INFO],
        "issues_total": len(report.issues),
    }


def rule_category(rule_id: str) -> str:
    """Rule category: the prefix before the first dot (STRUCT, TIME, ...)."""
    return rule_id.split(".", 1)[0] if "." in rule_id else rule_id


def rule_category_counts(issues: Sequence[Issue]) -> list[dict[str, Any]]:
    """Issue counts per rule category, split by severity, category-sorted."""
    grouped: dict[str, Counter[Severity]] = {}
    for issue in issues:
        grouped.setdefault(rule_category(issue.rule_id), Counter())[issue.severity] += 1
    rows: list[dict[str, Any]] = []
    for category in sorted(grouped):
        counts = grouped[category]
        row: dict[str, Any] = {"category": category, "total": sum(counts.values())}
        for severity in SEVERITY_ORDER:
            row[severity.value] = counts[severity]
        rows.append(row)
    return rows


def filter_issues(
    issues: Sequence[Issue], severities: Iterable[Severity]
) -> tuple[Issue, ...]:
    """Issues whose severity is in ``severities``, order preserved."""
    wanted = set(severities)
    return tuple(issue for issue in issues if issue.severity in wanted)


def issue_rows(issues: Sequence[Issue]) -> list[dict[str, Any]]:
    """Flat table rows for the issue list (section 6.2D columns)."""
    rows: list[dict[str, Any]] = []
    for issue in issues:
        frame_range = (
            f"{issue.frame_range[0]}-{issue.frame_range[1]}"
            if issue.frame_range is not None
            else ""
        )
        rows.append(
            {
                "severity": issue.severity.value,
                "rule_id": issue.rule_id,
                "sequence_id": issue.sequence_id,
                "track_ids": ", ".join(issue.track_ids),
                "frame_range": frame_range,
                "summary": issue.explanation,
                "issue_id": issue.issue_id,
            }
        )
    return rows


def _category_figure(rows: list[dict[str, Any]]) -> Any:
    """Stacked bar of issue counts per rule category, coloured by severity."""
    figure = go.Figure()
    for severity in SEVERITY_ORDER:
        values = [int(row[severity.value]) for row in rows]
        if not any(values):
            continue
        figure.add_trace(
            go.Bar(
                x=[str(row["category"]) for row in rows],
                y=values,
                name=severity.value,
                marker_color=SEVERITY_COLORS[severity],
            )
        )
    figure.update_layout(
        barmode="stack",
        xaxis_title="Rule category",
        yaxis_title="Issues",
        height=320,
        margin={"l": 40, "r": 20, "t": 30, "b": 40},
        legend={"orientation": "h"},
    )
    return figure


def render_overview(report: AuditReport) -> tuple[Issue, ...]:
    """Render KPI tiles, category chart/table and the severity filter.

    Returns the issues passing the severity filter, so the caller can offer
    exactly those in the issue selector (clearing the filter returns to the
    global view, section 6.3).
    """
    st.subheader("Audit overview")
    kpis = kpi_values(report)
    tiles = st.columns(6)
    tiles[0].metric("Detections", kpis["detections"])
    tiles[1].metric("Tracklets", kpis["tracklets"])
    tiles[2].metric("Lineage components", kpis["lineage_components"])
    tiles[3].metric("ERROR", kpis["error"])
    tiles[4].metric("WARN", kpis["warn"])
    tiles[5].metric(
        "UNDETERMINED + UNASSESSED",
        kpis["undetermined"] + kpis["unassessed"],
        help=(
            f"UNDETERMINED: {kpis['undetermined']}, UNASSESSED: "
            f"{kpis['unassessed']}. Both are abstentions (not enough "
            "evidence to judge), not passes."
        ),
    )
    st.caption(
        f"{kpis['sequences']} sequence(s), {kpis['issues_total']} issue(s) total. "
        "UNDETERMINED means the evidence cannot decide the question from "
        "coordinates and IDs alone; UNASSESSED means a rule lacked the "
        "samples it needs. Neither is a pass."
    )

    rows = rule_category_counts(report.issues)
    if rows:
        st.plotly_chart(_category_figure(rows), width="stretch")
        st.dataframe(rows, width="stretch", hide_index=True)
    else:
        st.success("No issues: every rule that could be assessed passed.")

    present = [severity for severity in SEVERITY_ORDER if kpis[severity.value.lower()]]
    selected_labels = st.multiselect(
        "Severity filter",
        options=[severity.value for severity in SEVERITY_ORDER],
        default=[severity.value for severity in present],
        key="severity_filter",
        help="Clear the filter to return to the global issue list.",
    )
    filtered = filter_issues(
        report.issues, [Severity(label) for label in selected_labels]
    )
    st.caption(f"Showing {len(filtered)} of {len(report.issues)} issue(s).")
    if filtered:
        st.dataframe(issue_rows(filtered), width="stretch", hide_index=True)
    return filtered
