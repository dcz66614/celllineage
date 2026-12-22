"""P061-T009/T010 UI smoke tests: demo flow, figures, privacy scan.

Spec anchors: PROJECT_BOOK.md section 6.2 (import/config, overview KPI,
lineage graph, track inspector, issue detail), section 6.3 (demo shows
ERROR + WARN + UNDETERMINED; selecting an issue locates it; export
JSON/CSV/HTML), section 9.4 (swap candidate shows same/swap costs and
never claims a proven identity exchange) and section 11 / SPEC_FREEZE A8
(no telemetry, no external resources, no network client code in the UI).

No browser is used: the page is driven with Streamlit's AppTest harness,
and the figure builders are tested as pure functions.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[1]
for _path in (str(_REPO / "src"),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from celllineage.core.audit import run_audit  # noqa: E402
from celllineage.core.normalize import normalize_table  # noqa: E402
from celllineage.core.types import Severity  # noqa: E402
from celllineage.io.csv import IDENTITY_COLUMN_MAP, CsvInputError  # noqa: E402
from celllineage.ui import app as ui_app  # noqa: E402
from celllineage.ui.app import build_demo_table, export_bytes, parse_uploaded_bytes  # noqa: E402
from celllineage.ui.lineage_view import build_lineage_figure, edge_severity  # noqa: E402
from celllineage.ui.overview import (  # noqa: E402
    filter_issues,
    kpi_values,
    rule_category_counts,
)
from celllineage.ui.track_inspector import build_track_figure, track_table  # noqa: E402

_UI_DIR = _REPO / "src" / "celllineage" / "ui"


@pytest.fixture(scope="module")
def demo() -> tuple[object, object]:
    table = build_demo_table()
    normalized = normalize_table(table["rows"], IDENTITY_COLUMN_MAP)
    return normalized, run_audit(normalized)


# ---------------------------------------------------------------------------
# Synthetic demo: ERROR + WARN + UNDETERMINED in one load (section 6.3)
# ---------------------------------------------------------------------------


def test_demo_contains_error_warn_and_undetermined(demo: tuple[object, object]) -> None:
    _, report = demo
    severities = {issue.severity for issue in report.issues}  # type: ignore[attr-defined]
    assert Severity.ERROR in severities
    assert Severity.WARN in severities
    assert Severity.UNDETERMINED in severities
    # The clean division sequence must stay clean (no false positives).
    clean_issues = [
        issue
        for issue in report.issues  # type: ignore[attr-defined]
        if issue.sequence_id == "DEMO-clean-division"
    ]
    assert clean_issues == []
    # Swap candidate carries both costs; the abstention is the same rule.
    swap = [
        issue
        for issue in report.issues  # type: ignore[attr-defined]
        if issue.rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"
    ]
    assert {issue.severity for issue in swap} == {Severity.WARN, Severity.UNDETERMINED}
    for issue in swap:
        assert issue.evidence["swap_cost"] < issue.evidence["same_cost"]


def test_demo_is_deterministic() -> None:
    first, second = build_demo_table(), build_demo_table()
    assert first["sha256"] == second["sha256"]
    assert first["rows"] == second["rows"]


def test_overview_helpers(demo: tuple[object, object]) -> None:
    _, report = demo
    kpis = kpi_values(report)  # type: ignore[arg-type]
    assert kpis["detections"] == report.summary.detections  # type: ignore[attr-defined]
    assert kpis["error"] >= 1 and kpis["warn"] >= 1 and kpis["undetermined"] >= 1
    categories = {row["category"]: row for row in rule_category_counts(report.issues)}  # type: ignore[attr-defined]
    assert categories["STRUCT"]["ERROR"] >= 1
    assert categories["MOTION"]["UNDETERMINED"] >= 1
    errors_only = filter_issues(report.issues, [Severity.ERROR])  # type: ignore[attr-defined]
    assert errors_only and all(i.severity is Severity.ERROR for i in errors_only)


# ---------------------------------------------------------------------------
# Figures and tables (pure builders)
# ---------------------------------------------------------------------------


def test_lineage_figure_colours_anomalous_edges(demo: tuple[object, object]) -> None:
    normalized, report = demo
    clean = build_lineage_figure(normalized, report, "DEMO-clean-division")  # type: ignore[arg-type]
    assert len(clean.data) >= 4  # two edges + three tracklet lanes
    assert edge_severity(report.issues, "DEMO-clean-division", "10", "11") is None  # type: ignore[attr-defined]
    duplicate_issue = next(
        i for i in report.issues if i.severity is Severity.ERROR  # type: ignore[attr-defined]
    )
    figure = build_lineage_figure(
        normalized, report, duplicate_issue.sequence_id, duplicate_issue  # type: ignore[arg-type]
    )
    colours = {trace.line.color for trace in figure.data if trace.line is not None}
    assert "#c0392b" in colours  # ERROR red present on node/edge traces
    assert figure.layout.shapes  # selected-issue frame band drawn


def test_track_figure_and_table(demo: tuple[object, object]) -> None:
    normalized, report = demo
    swap_issue = next(
        i
        for i in report.issues  # type: ignore[attr-defined]
        if i.rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"
        and i.severity is Severity.WARN
    )
    figure = build_track_figure(
        normalized,  # type: ignore[arg-type]
        swap_issue.sequence_id,
        swap_issue.track_ids,
        swap_issue,
    )
    names = {trace.name for trace in figure.data}
    assert any(name.startswith("issue frames") for name in names)
    tracklet = next(
        t
        for t in normalized.tracklets  # type: ignore[attr-defined]
        if t.sequence_id == swap_issue.sequence_id and t.track_id == "10"
    )
    rows = track_table(tracklet)
    assert [row["frame"] for row in rows] == sorted(row["frame"] for row in rows)
    speeds = [row["speed_per_frame"] for row in rows if row["speed_per_frame"] is not None]
    assert speeds and all(speed >= 0 for speed in speeds)


# ---------------------------------------------------------------------------
# Upload parsing and export bytes
# ---------------------------------------------------------------------------


def test_parse_uploaded_bytes_trackmate_header() -> None:
    csv_text = (
        "ID,TRACK_ID,FRAME,POSITION_X,POSITION_Y,POSITION_Z,POSITION_T,QUALITY\n"
        "1,10,0,10.0,5.0,0.0,0.0,0.9\n"
        "2,10,1,11.0,5.2,0.0,1.0,0.9\n"
    )
    table = parse_uploaded_bytes("spots.csv", csv_text.encode("utf-8"))
    assert table["columns"][1] == "TRACK_ID"
    assert len(table["rows"]) == 2
    assert len(table["sha256"]) == 64


def test_parse_uploaded_bytes_rejects_oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui_app, "MAX_CSV_BYTES", 10)
    with pytest.raises(CsvInputError, match="50 MiB"):
        parse_uploaded_bytes("big.csv", b"x" * 11)


def test_export_bytes_formats(demo: tuple[object, object]) -> None:
    _, report = demo
    exports = export_bytes(report)  # type: ignore[arg-type]
    document = json.loads(exports["json"].decode("utf-8"))
    assert document["schema"] == "celllineage.report/1"
    assert exports["csv"].decode("utf-8").startswith("issue_id,rule_id,severity")
    html = exports["html"].decode("utf-8")
    assert "CellLineage audit report" in html
    assert "http://" not in html and "https://" not in html


# ---------------------------------------------------------------------------
# Privacy / honesty source scan (section 11, A8)
# ---------------------------------------------------------------------------


def test_ui_source_has_no_network_or_external_resources() -> None:
    forbidden = [
        r"\bimport\s+(requests|urllib|socket|httpx|aiohttp)\b",
        r"\bfrom\s+(requests|urllib|socket|httpx|aiohttp)\b",
        r"https?://",
        r"cdn\.",
        r"@import",
        r"url\(\s*['\"]?https?",
    ]
    for path in sorted(_UI_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            assert not re.search(pattern, source), f"{path.name}: {pattern}"


def test_ui_source_never_claims_proven_swap_or_offers_repair() -> None:
    for path in sorted(_UI_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert "已确认身份交换" not in source, path.name
        for line in source.splitlines():
            if "button(" in line:
                lowered = line.lower()
                assert "repair" not in lowered and "fix" not in lowered, (
                    f"{path.name}: {line.strip()}"
                )


# ---------------------------------------------------------------------------
# AppTest: load demo -> run audit -> KPI/issues -> select issue -> export
# ---------------------------------------------------------------------------


def test_app_demo_flow_with_apptest() -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(_UI_DIR / "app.py"), default_timeout=60).run()
    assert not at.exception
    at.sidebar.button(key="load_demo").click().run()
    assert not at.exception
    at.button(key="run_audit").click().run()
    assert not at.exception

    metrics = {metric.label: metric.value for metric in at.metric}
    assert int(metrics["Detections"]) > 0
    assert int(metrics["Tracklets"]) > 0
    assert int(metrics["ERROR"]) >= 1
    assert int(metrics["WARN"]) >= 1
    assert int(metrics["UNDETERMINED + UNASSESSED"]) >= 1
    assert len(at.download_button) == 3
    assert len(at.dataframe) >= 3

    issue_selector = at.selectbox(key="selected_issue_id")
    labels = list(issue_selector.options)
    assert any(label.startswith("ERROR") for label in labels)
    assert any(label.startswith("WARN") for label in labels)
    assert any(label.startswith("UNDETERMINED") for label in labels)

    # Selecting the UNDETERMINED issue moves graph + inspector to its
    # sequence and renders the abstention wording in the detail pane.
    undetermined_label = next(
        label for label in labels if label.startswith("UNDETERMINED")
    )
    issue_selector.set_value(undetermined_label).run()
    assert not at.exception
    assert at.selectbox(key="lineage_sequence").value == "DEMO-unobservable-swap"
    assert at.selectbox(key="inspector_sequence").value == "DEMO-unobservable-swap"
    rendered = "\n".join(
        [element.value for element in at.markdown]
        + [element.value for element in at.info]
        + [element.value for element in at.caption]
    )
    assert "UNDETERMINED" in rendered
    assert "abstention" in rendered
    assert "does not" in rendered and "prove the identities were exchanged" in rendered
