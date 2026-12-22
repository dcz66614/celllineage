"""Streamlit entry point: import, mapping, config, audit, export (T009/T010).

Run locally with::

    streamlit run src/celllineage/ui/app.py --server.address 127.0.0.1

Spec anchors: PROJECT_BOOK.md section 4 (user flow), section 6.2A (import
and configuration page: file name/bytes/rows/SHA-256, guessed mapping the
user must confirm, coordinate unit, max_gap_frames, division semantics,
motion thresholds, pairwise swap toggle), section 6.3 (the synthetic demo
shows a hard ERROR, a soft WARN and an UNDETERMINED case; selecting an
issue locates it in the lineage graph and track inspector, and clicking
a lineage node/edge locates its issue the other way, FR-04/A9; export
JSON/CSV/HTML) and section 11 (local only: usage stats off and the
127.0.0.1 bind live in .streamlit/config.toml; this module loads no
remote fonts, scripts or styles and opens no network connection -- data
stays in this local process and the original file is never modified).

The demo dataset is assembled from the deterministic synthetic generator:
one duplicate-injection fixture (ERROR), one observable-swap fixture
(WARN candidate), one unobservable-swap fixture (UNDETERMINED abstention)
and one clean normal-division fixture, each as its own sequence.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

# Allow `streamlit run src/celllineage/ui/app.py` from a source checkout
# without an installed package; a no-op when celllineage is installed.
_SRC_DIR = Path(__file__).resolve().parents[2]
if (_SRC_DIR / "celllineage").is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

import streamlit as st  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from celllineage.core.audit import run_audit  # noqa: E402
from celllineage.core.normalize import SOURCE_ROW_KEY, normalize_table  # noqa: E402
from celllineage.core.report import export_report  # noqa: E402
from celllineage.core.types import (  # noqa: E402
    AuditConfig,
    AuditReport,
    ColumnMap,
    Issue,
    Severity,
)
from celllineage.io.csv import (  # noqa: E402
    MAX_CSV_BYTES,
    CsvInputError,
    guess_column_map,
    read_csv_table,
)
from celllineage.synthetic.generator import generate_fixtures  # noqa: E402
from celllineage.ui.lineage_view import LineageSelection, render_lineage_view  # noqa: E402
from celllineage.ui.overview import render_overview  # noqa: E402
from celllineage.ui.track_inspector import render_track_inspector  # noqa: E402

__all__ = ["build_demo_table", "export_bytes", "main", "parse_uploaded_bytes"]

_NONE_OPTION = "(none)"
_REQUIRED_FIELDS = ("frame", "track_id", "x", "y")
_OPTIONAL_FIELDS = (
    "sequence_id",
    "z",
    "timestamp",
    "parent_track_id",
    "event",
    "confidence",
    "area",
    "mean_intensity",
    "source_node_id",
)
_FIELD_LABELS = {
    "sequence_id": "sequence_id (optional; single sequence if unmapped)",
    "frame": "frame *",
    "track_id": "track_id *",
    "x": "x *",
    "y": "y *",
    "z": "z (optional, 3D)",
    "timestamp": "timestamp (optional)",
    "parent_track_id": "parent_track_id (optional; never guessed)",
    "event": "event (optional; division_complete / division_partial)",
    "confidence": "confidence (optional)",
    "area": "area (optional)",
    "mean_intensity": "mean_intensity (optional)",
    "source_node_id": "source_node_id (optional)",
}

# (category, subtype or None, demo sequence id) -- one fixture each.
_DEMO_PICKS: tuple[tuple[str, str | None, str], ...] = (
    ("duplicate", None, "DEMO-duplicate"),
    ("observable_swap", None, "DEMO-observable-swap"),
    ("unobservable_swap", None, "DEMO-unobservable-swap"),
    ("clean", "normal_division", "DEMO-clean-division"),
)


def build_demo_table() -> dict[str, Any]:
    """Assemble the synthetic demo table (ERROR + WARN + UNDETERMINED).

    Deterministic: the generator is fixed-seed, so every load produces the
    same rows, the same SHA-256 and the same audit result.
    """
    fixtures = generate_fixtures(count=100)
    rows: list[dict[str, Any]] = []
    picked: list[str] = []
    for category, subtype, sequence_id in _DEMO_PICKS:
        fixture = next(
            f
            for f in fixtures
            if f.category == category and (subtype is None or f.subtype == subtype)
        )
        picked.append(f"{sequence_id} ({fixture.fixture_id}, {fixture.subtype})")
        for row in fixture.rows:
            copied = dict(row)
            copied["sequence_id"] = sequence_id
            rows.append(copied)
    for index, row in enumerate(rows):
        row[SOURCE_ROW_KEY] = index + 2  # as if under a header line
    columns = tuple(key for key in rows[0] if key != SOURCE_ROW_KEY)
    payload = json.dumps(rows, sort_keys=True, default=str).encode("utf-8")
    return {
        "columns": columns,
        "rows": tuple(rows),
        "file_name": "synthetic-demo (generated locally)",
        "size_bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "source": "Synthetic demo sequences: " + "; ".join(picked),
    }


def parse_uploaded_bytes(file_name: str, data: bytes) -> dict[str, Any]:
    """Parse an uploaded CSV/TSV through the frozen CSV reader (FR-01).

    The bytes are staged in a temporary directory (honouring TMPDIR) only
    so the same size/delimiter/header checks as the CLI path apply; the
    staging file is deleted immediately and nothing leaves this machine.
    """
    if len(data) > MAX_CSV_BYTES:
        raise CsvInputError(
            f"File is {len(data)} bytes, above the 50 MiB "
            f"({MAX_CSV_BYTES} bytes) limit."
        )
    safe_name = Path(file_name).name or "upload.csv"
    with tempfile.TemporaryDirectory(prefix="celllineage-ui-") as staging:
        staged = Path(staging) / safe_name
        staged.write_bytes(data)
        table = read_csv_table(staged)
    return {
        "columns": table.columns,
        "rows": table.rows,
        "file_name": table.file_name,
        "size_bytes": table.size_bytes,
        "sha256": table.sha256,
        "source": f"Uploaded file, delimiter {table.delimiter!r}",
    }


def export_bytes(report: AuditReport) -> dict[str, bytes]:
    """Render report.json / issues.csv / report.html as download bytes.

    Uses the frozen ``export_report`` into a temporary directory (TMPDIR
    honoured) and reads the files back, so the UI export is byte-identical
    to the CLI export for the same report.
    """
    with tempfile.TemporaryDirectory(prefix="celllineage-export-") as staging:
        manifest = export_report(report, staging, formats=("json", "csv", "html"))
        return {
            format_name: path.read_bytes()
            for format_name, path in manifest.files.items()
        }


def _store_table(table: dict[str, Any]) -> None:
    st.session_state["cl_table"] = table
    st.session_state.pop("cl_report", None)
    st.session_state.pop("cl_normalized", None)
    st.session_state.pop("cl_exports", None)
    st.session_state.pop("selected_issue_id", None)
    st.session_state.pop("_pending_lineage_click", None)
    st.session_state.pop("_handled_lineage_click", None)
    st.session_state.pop("cl_clicked", None)
    # Reset mapping widgets to the guessed mapping for the new table; the
    # user still confirms (and can change) every field before running.
    guessed = guess_column_map(list(table["columns"]))
    for field in _REQUIRED_FIELDS:
        st.session_state[f"map_{field}"] = guessed.get(field, table["columns"][0])
    for field in _OPTIONAL_FIELDS:
        st.session_state[f"map_{field}"] = guessed.get(field, _NONE_OPTION)


def _render_sidebar() -> None:
    st.sidebar.header("Data source")
    source = st.sidebar.radio(
        "Source",
        ["Synthetic demo", "Upload CSV"],
        key="data_source",
        help="The demo is generated locally from fixed-seed synthetic fixtures.",
    )
    if source == "Synthetic demo":
        if st.sidebar.button("Load synthetic demo", key="load_demo"):
            _store_table(build_demo_table())
        st.sidebar.caption(
            "One click loads four synthetic sequences: a duplicate-node "
            "ERROR, an observable ID-swap WARN candidate, an unobservable "
            "swap that must stay UNDETERMINED, and a clean division."
        )
    else:
        uploaded = st.sidebar.file_uploader(
            "Trajectory CSV/TSV (max 50 MiB, UTF-8)",
            type=["csv", "tsv", "txt"],
            key="csv_upload",
        )
        if uploaded is not None:
            signature = (uploaded.name, uploaded.size)
            if st.session_state.get("_upload_signature") != signature:
                st.session_state["_upload_signature"] = signature
                try:
                    _store_table(parse_uploaded_bytes(uploaded.name, uploaded.getvalue()))
                except CsvInputError as exc:
                    st.sidebar.error(str(exc))
    st.sidebar.caption(
        "Local and offline: the table is processed in this process only, "
        "the original file is never modified, and telemetry is off."
    )


def _render_mapping(table: dict[str, Any]) -> ColumnMap | None:
    st.subheader("Column mapping (confirm before running)")
    st.caption(
        "Mapping is guessed from known header aliases (including the "
        "TrackMate spots-in-tracks columns) and must be confirmed here. "
        "Parent links are never guessed from proximity: leave "
        "parent_track_id unmapped if the export has no parent column."
    )
    columns = list(table["columns"])
    chosen: dict[str, str | None] = {}
    widget_columns = st.columns(3)
    fields = _REQUIRED_FIELDS + _OPTIONAL_FIELDS
    for index, field in enumerate(fields):
        options = columns if field in _REQUIRED_FIELDS else [_NONE_OPTION, *columns]
        if st.session_state.get(f"map_{field}") not in options:
            st.session_state[f"map_{field}"] = options[0]
        value = widget_columns[index % 3].selectbox(
            _FIELD_LABELS[field], options, key=f"map_{field}"
        )
        chosen[field] = None if value == _NONE_OPTION else str(value)
    mapped = [column for column in chosen.values() if column is not None]
    if len(mapped) != len(set(mapped)):
        st.error(
            "Each source column may be mapped to only one field; "
            "the current mapping reuses a column."
        )
        return None
    try:
        return ColumnMap.model_validate(chosen)
    except ValidationError as exc:
        st.error(f"Invalid column mapping: {exc}")
        return None


def _render_config() -> tuple[AuditConfig, str, float | None]:
    st.subheader("Audit configuration")
    left, middle, right = st.columns(3)
    unit_choice = left.selectbox(
        "Coordinate unit", ["px", "µm", "custom"], key="cfg_unit_choice"
    )
    if unit_choice == "custom":
        unit = left.text_input("Custom coordinate unit", value="unit", key="cfg_unit_custom")
        unit = unit.strip() or "unit"
    else:
        unit = str(unit_choice)
    frame_interval_value = left.number_input(
        "Frame interval (time units per frame; 0 = per-frame)",
        min_value=0.0,
        value=0.0,
        step=0.1,
        key="cfg_frame_interval",
    )
    frame_interval = float(frame_interval_value) or None
    max_gap = middle.number_input(
        "max_gap_frames (missing frames allowed before a gap warning)",
        min_value=0,
        value=2,
        step=1,
        key="cfg_max_gap",
    )
    strict = middle.checkbox(
        "Strict continuity (gap warning becomes ERROR)", key="cfg_strict"
    )
    allow_external = middle.checkbox(
        "Allow external parents (parent outside the exported table)",
        key="cfg_allow_external",
    )
    robust_z = right.number_input(
        "Motion outlier robust-z threshold (WARN only)",
        min_value=0.1,
        value=5.0,
        step=0.5,
        key="cfg_robust_z",
    )
    use_speed_limit = right.checkbox(
        f"Set an absolute speed limit ({unit}/frame)", key="cfg_use_speed_limit"
    )
    speed_limit = right.number_input(
        f"Absolute speed limit ({unit}/frame)",
        min_value=0.0,
        value=50.0,
        step=1.0,
        key="cfg_speed_limit",
        disabled=not use_speed_limit,
        help=(
            "Off by default: there is no universal biological speed limit. "
            "Only set this when you know the calibrated scale."
        ),
    )
    enable_swap = right.checkbox(
        "Enable pairwise ID-swap candidates", value=True, key="cfg_enable_swap"
    )
    swap_ratio = right.slider(
        "Swap candidate: max C_swap / C_same",
        min_value=0.05,
        max_value=1.0,
        value=0.5,
        step=0.05,
        key="cfg_swap_ratio",
        disabled=not enable_swap,
    )
    swap_margin = right.number_input(
        f"Swap candidate: min margin C_same - C_swap ({unit}^2)",
        min_value=0.0,
        value=0.0,
        step=0.5,
        key="cfg_swap_margin",
        disabled=not enable_swap,
    )
    st.markdown(
        "**Division semantics:** the child-count rule only fires on an "
        "explicit event declaration. `division_complete` on a parent "
        "requires exactly two child tracklets; `division_partial` allows "
        "one or two; with no declaration, a single child is not an error. "
        "Gap warnings likewise follow `max_gap_frames` above and are "
        "ERROR only under strict continuity."
    )
    config = AuditConfig(
        max_gap_frames=int(max_gap),
        strict_continuity=bool(strict),
        allow_external_parents=bool(allow_external),
        coordinate_unit=unit,
        frame_interval=frame_interval,
        absolute_speed_limit=float(speed_limit) if use_speed_limit else None,
        robust_z_threshold=float(robust_z),
        swap_improvement_ratio=float(swap_ratio),
        swap_min_margin=float(swap_margin),
        enable_swap_candidates=bool(enable_swap),
    )
    return config, unit, frame_interval


def _issue_label(issue: Issue) -> str:
    frames = (
        f"frames {issue.frame_range[0]}-{issue.frame_range[1]}"
        if issue.frame_range is not None
        else "no frame range"
    )
    return (
        f"{issue.severity.value} · {issue.rule_id} · {issue.sequence_id} · "
        f"tracks {', '.join(issue.track_ids) or 'n/a'} · {frames}"
    )


def _apply_pending_lineage_click(report: AuditReport) -> None:
    """Apply a lineage-graph click queued by the previous run (FR-04/A9).

    Runs before any results widget is instantiated, so it may set the
    issue selector, severity filter, graph sequence and inspector
    sequence/track state. Clicking a node/edge locates its worst issue;
    when no issue touches it, the inspector still moves to the clicked
    track and the banner in ``_render_results`` says so.
    """
    pending = st.session_state.pop("_pending_lineage_click", None)
    if not isinstance(pending, LineageSelection):
        return
    st.session_state["cl_clicked"] = pending
    st.session_state["lineage_sequence"] = pending.sequence_id
    st.session_state["inspector_sequence"] = pending.sequence_id
    st.session_state["inspector_track"] = pending.focus_track_id
    if pending.issue_id is None:
        return
    issue = next((i for i in report.issues if i.issue_id == pending.issue_id), None)
    if issue is None:
        return
    st.session_state["selected_issue_id"] = issue.issue_id
    # The located issue must pass the severity filter, or the selector
    # would silently fall back to a different issue.
    severity_filter = st.session_state.get("severity_filter")
    if isinstance(severity_filter, list) and issue.severity.value not in severity_filter:
        st.session_state["severity_filter"] = [*severity_filter, issue.severity.value]
    # The graph/inspector are already positioned by the click; stop
    # their selectbox-linkage markers from overriding the clicked track.
    st.session_state["_lineage_located_issue"] = issue.issue_id
    st.session_state["_inspector_located_issue"] = issue.issue_id


def _render_results() -> None:
    report: AuditReport = st.session_state["cl_report"]
    normalized = st.session_state["cl_normalized"]
    _apply_pending_lineage_click(report)
    filtered = render_overview(report)

    selected_issue: Issue | None = None
    if filtered:
        by_id = {issue.issue_id: issue for issue in filtered}
        if st.session_state.get("selected_issue_id") not in by_id:
            default = next(
                (i for i in filtered if i.severity is Severity.ERROR), filtered[0]
            )
            st.session_state["selected_issue_id"] = default.issue_id
        chosen_id = st.selectbox(
            "Select an issue to locate it in the lineage graph and inspector",
            options=list(by_id),
            format_func=lambda issue_id: _issue_label(by_id[issue_id]),
            key="selected_issue_id",
        )
        selected_issue = by_id[str(chosen_id)]
    else:
        st.info("No issue passes the severity filter.")

    clicked = render_lineage_view(normalized, report, selected_issue)
    if clicked is not None and (
        st.session_state.get("_handled_lineage_click") != clicked.signature
    ):
        # New click: queue it and rerun so _apply_pending_lineage_click
        # can move the selector/inspector before those widgets exist.
        # The signature guard keeps the persisting selection from
        # re-triggering on every later rerun.
        st.session_state["_handled_lineage_click"] = clicked.signature
        st.session_state["_pending_lineage_click"] = clicked
        st.rerun()
    last_clicked = st.session_state.get("cl_clicked")
    if isinstance(last_clicked, LineageSelection):
        if last_clicked.issue_id is not None:
            located = next(
                (i for i in report.issues if i.issue_id == last_clicked.issue_id),
                None,
            )
            detail = (
                f"{located.severity.value} {located.rule_id}"
                if located is not None
                else last_clicked.issue_id
            )
            st.info(
                f"Clicked {last_clicked.label} in "
                f"{last_clicked.sequence_id}: located issue {detail} "
                "(shown in the selector and inspector)."
            )
        else:
            st.info(
                f"Clicked {last_clicked.label} in "
                f"{last_clicked.sequence_id}: no issue touches it; the "
                f"inspector shows track {last_clicked.focus_track_id}."
            )
    render_track_inspector(normalized, report, selected_issue)

    st.subheader("Export")
    st.caption(
        "Deterministic celllineage.report/1 exports with minimal evidence "
        "witnesses; the raw input table is not copied into the report."
    )
    exports = st.session_state.get("cl_exports")
    if exports is None:
        exports = export_bytes(report)
        st.session_state["cl_exports"] = exports
    download_columns = st.columns(3)
    download_columns[0].download_button(
        "Download report.json",
        data=exports["json"],
        file_name="report.json",
        mime="application/json",
        key="download_json",
    )
    download_columns[1].download_button(
        "Download issues.csv",
        data=exports["csv"],
        file_name="issues.csv",
        mime="text/csv",
        key="download_csv",
    )
    download_columns[2].download_button(
        "Download report.html",
        data=exports["html"],
        file_name="report.html",
        mime="text/html",
        key="download_html",
    )


def main() -> None:
    """Streamlit page: import -> mapping -> config -> audit -> inspect."""
    st.set_page_config(page_title="CellLineage audit", layout="wide")
    st.title("CellLineage -- cell-tracking output audit")
    st.caption(
        "A deterministic quality gate for exported trajectory tables: hard "
        "structural invariants, motion outliers and pairwise ID-swap "
        "candidates with minimal evidence. It does not re-segment, "
        "re-track or edit trajectories, and a smooth identity exchange "
        "with no coordinate signature stays UNDETERMINED rather than "
        "being guessed. Validation data is synthetic only."
    )
    _render_sidebar()

    table = st.session_state.get("cl_table")
    if table is None:
        st.info(
            "Load the synthetic demo from the sidebar, or upload a "
            "trajectory CSV (UTF-8, comma or tab separated, at most "
            "50 MiB). TrackMate spots-in-tracks exports map through the "
            "guessed column mapping."
        )
        return

    st.subheader("Input")
    st.markdown(
        f"**File:** {table['file_name']} · **Bytes:** {table['size_bytes']} · "
        f"**Rows:** {len(table['rows'])} · **SHA-256:** `{table['sha256']}`  \n"
        f"{table['source']}"
    )
    preview = [
        {key: value for key, value in row.items() if key != SOURCE_ROW_KEY}
        for row in table["rows"][:20]
    ]
    st.dataframe(preview, width="stretch", hide_index=True)

    column_map = _render_mapping(table)
    config, unit, frame_interval = _render_config()
    if st.button("Run audit", key="run_audit", disabled=column_map is None):
        assert column_map is not None  # button disabled without a mapping
        try:
            normalized = normalize_table(
                table["rows"],
                column_map,
                coordinate_unit=unit,
                frame_interval=frame_interval,
            )
            report = run_audit(normalized, config=config)
        except (CsvInputError, ValidationError, ValueError) as exc:
            st.error(f"Audit could not run: {exc}")
        else:
            st.session_state["cl_normalized"] = normalized
            st.session_state["cl_report"] = report
            st.session_state.pop("cl_exports", None)
            st.session_state.pop("selected_issue_id", None)
            st.session_state.pop("severity_filter", None)
            st.session_state.pop("_pending_lineage_click", None)
            st.session_state.pop("_handled_lineage_click", None)
            st.session_state.pop("cl_clicked", None)

    if "cl_report" in st.session_state:
        _render_results()


if __name__ == "__main__":
    main()
