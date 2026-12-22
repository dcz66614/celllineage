"""P061-T007 end-to-end audit tests: CSV -> normalize -> audit -> export.

Spec anchors: PROJECT_BOOK.md FR-01/FR-02 (CSV import, column mapping,
TrackMate preset), FR-03 (row-level validation with source rows),
FR-05/FR-06/FR-07 (gap policy, parent rules, division semantics),
FR-11 (JSON/CSV/HTML export), section 9.2 (hard invariants, unsupported
fusion), section 10.3 (``celllineage.report/1`` schema and stable hash),
section 11 (input file never modified; standalone HTML, no external
resources) and SPEC_FREEZE anchors A7/A10/A11/A13.

Written by the independent T007 reviewer against the public interfaces
only (``load_csv`` / ``normalize_table`` / ``run_audit`` /
``export_report`` / ``validate_report_dict``).  All data is synthetic
and constructed inline; bad inputs must fail readably or become
``VALIDATION.*`` issues, never crash the audit or silently pass.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[1]
for _path in (str(_REPO / "src"),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from celllineage.core.audit import run_audit  # noqa: E402
from celllineage.core.report import (  # noqa: E402
    export_report,
    report_hash,
    validate_report_dict,
)
from celllineage.core.types import AuditConfig, Severity  # noqa: E402
from celllineage.io.csv import CsvInputError, load_csv, read_csv_table  # noqa: E402

IDENTITY_HEADER = "sequence_id,frame,track_id,x,y,parent_track_id,event,area,mean_intensity"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _track_rows(
    track_id: int,
    frames: range,
    *,
    start: tuple[float, float] = (10.0, 20.0),
    velocity: tuple[float, float] = (1.5, 0.2),
    parent: str = "",
    event_last: str = "",
    sequence: str = "SEQ-1",
) -> list[str]:
    rows = []
    frame_list = list(frames)
    for index, frame in enumerate(frame_list):
        x = start[0] + velocity[0] * index
        y = start[1] + velocity[1] * index
        event = event_last if index == len(frame_list) - 1 else ""
        rows.append(
            f"{sequence},{frame},{track_id},{x:.2f},{y:.2f},{parent},{event},25.0,0.80"
        )
    return rows


def _division_csv(child_count: int, event: str) -> str:
    """Parent track 10 (frames 0-7) dividing into children from frame 8."""
    rows = _track_rows(10, range(8), event_last=event)
    for child in range(child_count):
        rows += _track_rows(
            11 + child,
            range(8, 20),
            start=(22.0, 18.0 + 4.0 * child),
            velocity=(1.5, -0.4 + 0.8 * child),
            parent="10",
        )
    return IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n"


def _rule_ids(report) -> list[str]:  # type: ignore[no-untyped-def]
    return [issue.rule_id for issue in report.issues]


# ---------------------------------------------------------------------------
# Full chain: generic CSV -> audit -> JSON/CSV/HTML export
# ---------------------------------------------------------------------------


def test_generic_csv_full_chain_and_exports(tmp_path: Path) -> None:
    rows = _track_rows(10, range(8), event_last="division_complete")
    rows += _track_rows(11, range(8, 20), start=(22.0, 18.0), velocity=(1.5, -0.4), parent="10")
    rows += _track_rows(12, range(8, 20), start=(22.0, 22.0), velocity=(1.5, 0.4), parent="10")
    # One duplicate node key (track 11, frame 10) and one time gap
    # (track 13 missing frames 6-10, beyond max_gap_frames=2).
    rows.append("SEQ-1,10,11,25.00,17.20,10,,25.0,0.80")
    rows += _track_rows(13, range(6), start=(5.0, 60.0))
    rows += _track_rows(13, range(11, 18), start=(21.5, 61.2))
    source = _write(tmp_path / "tracks.csv", IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n")
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    report = run_audit(load_csv(source))

    assert report.schema_ == "celllineage.report/1"
    assert report.summary.sequences == 1
    assert report.summary.tracklets == 4
    rule_ids = _rule_ids(report)
    assert "STRUCT.DUPLICATE_NODE" in rule_ids
    assert "STRUCT.DUPLICATE_TRACK_FRAME" in rule_ids
    assert "TIME.GAP_EXCEEDED" in rule_ids
    assert "STRUCT.DIVISION_COUNT" not in rule_ids  # exactly two children
    gap = next(i for i in report.issues if i.rule_id == "TIME.GAP_EXCEEDED")
    assert gap.severity is Severity.WARN  # default policy, not ERROR (A11)
    assert gap.track_ids == ("13",)
    assert gap.evidence  # minimal witness present (A10)
    assert gap.explanation

    manifest = export_report(report, tmp_path / "out")
    assert set(manifest.formats) == {"json", "csv", "html"}
    assert manifest.issue_count == len(report.issues)
    assert manifest.report_hash == report_hash(report)
    assert report.run_metadata["report_hash"] == manifest.report_hash

    document = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert validate_report_dict(document) == []
    assert document["schema"] == "celllineage.report/1"
    # Re-reading the exported JSON reproduces the stable hash (A7).
    assert report_hash(document) == manifest.report_hash
    assert document["summary"]["error_count"] == report.summary.error_count
    assert document["summary"]["warning_count"] == report.summary.warning_count

    csv_text = (tmp_path / "out" / "issues.csv").read_text(encoding="utf-8")
    parsed = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(parsed) == len(report.issues)
    assert {row["issue_id"] for row in parsed} == {i.issue_id for i in report.issues}
    assert {row["rule_id"] for row in parsed} == set(rule_ids)

    html_text = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    assert "STRUCT.DUPLICATE_NODE" in html_text
    assert "UNDETERMINED" in html_text  # honesty boundary is stated
    # Standalone/offline: no scripts or external resources (section 11).
    assert "<script" not in html_text
    assert "http://" not in html_text
    assert "https://" not in html_text
    assert "src=" not in html_text

    # The input file is never modified (section 11).
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_smoke_fixture_csv_is_clean_division() -> None:
    report = run_audit(load_csv(_REPO / "tests" / "fixtures" / "smoke.csv"))
    assert report.summary.detections == 7
    assert report.summary.tracklets == 3
    assert report.summary.error_count == 0
    assert report.summary.warning_count == 0
    # Short tracklets cannot support a motion judgement: UNASSESSED,
    # never a fabricated pass/fail (A12).
    assert report.issues
    assert all(i.severity is Severity.UNASSESSED for i in report.issues)


def test_tsv_input_and_custom_column_map(tmp_path: Path) -> None:
    lines = ["movie\tframe_id\tlabel_id\tcentroid_x\tcentroid_y"]
    for frame in range(10):
        lines.append(f"M1\t{frame}\t7\t{10.0 + frame:.1f}\t{20.0 + 0.1 * frame:.1f}")
    source = _write(tmp_path / "tracks.tsv", "\n".join(lines) + "\n")
    table = read_csv_table(source)
    assert table.delimiter == "\t"
    normalized = load_csv(
        source,
        column_map={
            "sequence_id": "movie",
            "frame": "frame_id",
            "track_id": "label_id",
            "x": "centroid_x",
            "y": "centroid_y",
        },
    )
    report = run_audit(normalized)
    assert report.summary.sequences == 1
    assert report.summary.detections == 10
    assert report.summary.error_count == 0
    assert {d.sequence_id for d in normalized.detections} == {"M1"}


# ---------------------------------------------------------------------------
# TrackMate preset
# ---------------------------------------------------------------------------


def test_trackmate_preset_full_chain(tmp_path: Path) -> None:
    header = (
        "ID,TRACK_ID,FRAME,POSITION_X,POSITION_Y,POSITION_Z,POSITION_T,"
        "QUALITY,MEAN_INTENSITY_CH1"
    )
    rows = [header]
    node_id = 1000
    for frame in range(12):
        node_id += 1
        rows.append(
            f"{node_id},1,{frame},{10.0 + 1.5 * frame:.2f},{30.0:.2f},2.0,"
            f"{frame * 0.5:.1f},0.95,120.5"
        )
    for frame in list(range(6)) + list(range(11, 17)):  # gap: frames 6-10 missing
        node_id += 1
        rows.append(
            f"{node_id},2,{frame},{10.0 + 1.2 * frame:.2f},{60.0:.2f},2.0,"
            f"{frame * 0.5:.1f},0.93,118.0"
        )
    # Duplicate spot for track 1 frame 5.
    rows.append("9999,1,5,17.50,30.00,2.0,2.5,0.95,120.5")
    source = _write(tmp_path / "trackmate.csv", "\n".join(rows) + "\n")

    normalized = load_csv(source, preset="trackmate")
    # No parent/event column in this export: parents stay unguessed.
    assert all(d.parent_track_id is None for d in normalized.detections)
    assert all(d.event is None for d in normalized.detections)
    assert {d.sequence_id for d in normalized.detections} == {"default"}
    assert {d.source_node_id for d in normalized.detections} >= {"1001", "9999"}
    assert all(d.z == 2.0 for d in normalized.detections)

    report = run_audit(normalized)
    assert report.summary.tracklets == 2
    assert "STRUCT.DUPLICATE_TRACK_FRAME" in _rule_ids(report)
    assert "TIME.GAP_EXCEEDED" in _rule_ids(report)
    assert "STRUCT.PARENT_NOT_FOUND" not in _rule_ids(report)

    manifest = export_report(report, tmp_path / "tm-out", formats=("json",))
    document = json.loads(manifest.path_for("json").read_text(encoding="utf-8"))  # type: ignore[union-attr]
    assert validate_report_dict(document) == []


def test_trackmate_preset_tolerates_absent_optional_columns(tmp_path: Path) -> None:
    rows = ["ID,TRACK_ID,FRAME,POSITION_X,POSITION_Y"]
    for frame in range(8):
        rows.append(f"{2000 + frame},3,{frame},{5.0 + frame:.1f},9.0")
    source = _write(tmp_path / "trackmate-min.csv", "\n".join(rows) + "\n")
    normalized = load_csv(source, preset="trackmate")
    assert len(normalized.detections) == 8
    assert all(d.z is None and d.mean_intensity is None for d in normalized.detections)
    assert run_audit(normalized).summary.error_count == 0


# ---------------------------------------------------------------------------
# Division / gap / parent semantics through the public config (A11/A13)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("child_count", "event", "expect_error"),
    [
        (2, "division_complete", False),
        (1, "division_complete", True),
        (3, "division_complete", True),
        (0, "division_complete", True),
        (1, "division_partial", False),
        (2, "division_partial", False),
        (1, "", False),  # undeclared: never a hard error
    ],
)
def test_division_count_semantics(
    tmp_path: Path, child_count: int, event: str, expect_error: bool
) -> None:
    source = _write(tmp_path / "division.csv", _division_csv(child_count, event))
    report = run_audit(load_csv(source))
    division = [i for i in report.issues if i.rule_id == "STRUCT.DIVISION_COUNT"]
    if expect_error:
        assert len(division) == 1
        assert division[0].severity is Severity.ERROR
        assert "10" in division[0].track_ids
    else:
        assert division == []


def test_gap_policy_default_warn_strict_error_and_budget(tmp_path: Path) -> None:
    rows = _track_rows(10, range(6)) + _track_rows(10, range(11, 18), start=(26.5, 21.2))
    source = _write(tmp_path / "gap.csv", IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n")
    normalized = load_csv(source)

    default = run_audit(normalized)
    gaps = [i for i in default.issues if i.rule_id == "TIME.GAP_EXCEEDED"]
    assert len(gaps) == 1 and gaps[0].severity is Severity.WARN

    strict = run_audit(normalized, config=AuditConfig(strict_continuity=True))
    gaps = [i for i in strict.issues if i.rule_id == "TIME.GAP_EXCEEDED"]
    assert len(gaps) == 1 and gaps[0].severity is Severity.ERROR

    generous = run_audit(normalized, config=AuditConfig(max_gap_frames=9))
    assert [i for i in generous.issues if i.rule_id == "TIME.GAP_EXCEEDED"] == []
    # Different policy, different config hash (A7/A10).
    assert default.config_sha256 != strict.config_sha256 != generous.config_sha256


def test_multiple_parents_reported_as_unsupported_fusion(tmp_path: Path) -> None:
    rows = _track_rows(10, range(8), start=(10.0, 20.0))
    rows += _track_rows(11, range(8), start=(10.0, 60.0))
    child = _track_rows(12, range(8, 20), start=(24.0, 40.0), parent="10")
    # Alternate the declared parent: the child claims two parents.
    child = [
        row.replace(",10,", ",11,") if index % 2 else row
        for index, row in enumerate(child)
    ]
    rows += child
    source = _write(tmp_path / "fusion.csv", IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n")
    report = run_audit(load_csv(source))
    fusion = [i for i in report.issues if i.rule_id == "STRUCT.MULTIPLE_PARENTS"]
    assert len(fusion) == 1
    assert fusion[0].severity is Severity.ERROR
    assert "UNSUPPORTED_FUSION" in fusion[0].explanation
    assert set(fusion[0].track_ids) == {"10", "11", "12"}
    # Edges are never silently dropped from the report graph.
    edges = {(e.parent_track_id, e.child_track_id) for e in report.graph.edges}
    assert ("10", "12") in edges and ("11", "12") in edges


def test_parent_not_found_and_external_parent_downgrade(tmp_path: Path) -> None:
    rows = _track_rows(11, range(4, 16), parent="999")
    source = _write(tmp_path / "orphan.csv", IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n")
    normalized = load_csv(source)

    report = run_audit(normalized)
    missing = [i for i in report.issues if i.rule_id == "STRUCT.PARENT_NOT_FOUND"]
    assert len(missing) == 1 and missing[0].severity is Severity.ERROR
    assert set(missing[0].track_ids) == {"11", "999"}

    external = run_audit(normalized, config=AuditConfig(allow_external_parents=True))
    missing = [i for i in external.issues if i.rule_id == "STRUCT.PARENT_NOT_FOUND"]
    assert len(missing) == 1 and missing[0].severity is Severity.INFO


def test_lineage_cycle_detected_end_to_end(tmp_path: Path) -> None:
    rows = _track_rows(10, range(8), parent="11")
    rows += _track_rows(11, range(8, 16), start=(24.0, 30.0), parent="10")
    source = _write(tmp_path / "cycle.csv", IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n")
    report = run_audit(load_csv(source))
    cycles = [i for i in report.issues if i.rule_id == "STRUCT.LINEAGE_CYCLE"]
    assert len(cycles) == 1
    assert cycles[0].severity is Severity.ERROR
    assert set(cycles[0].track_ids) == {"10", "11"}


# ---------------------------------------------------------------------------
# Bad inputs: readable errors or VALIDATION issues, never a crash
# ---------------------------------------------------------------------------


def test_row_level_bad_data_becomes_validation_issues(tmp_path: Path) -> None:
    rows = _track_rows(10, range(10))
    rows.append("SEQ-1,10,10,inf,22.0,,,25.0,0.80")  # non-finite x (line 12)
    rows.append("SEQ-1,11,10,26.5,nan,,,25.0,0.80")  # non-finite y (line 13)
    rows.append("SEQ-1,-1,10,8.5,19.8,,,25.0,0.80")  # illegal frame (line 14)
    rows.append("SEQ-1,2.5,10,13.75,20.5,,,25.0,0.80")  # fractional frame (line 15)
    rows.append("SEQ-1,12,,28.0,22.4,,,25.0,0.80")  # missing track id (line 16)
    rows.append("SEQ-1,5,10,17.50,21.00,,,25.0,0.80")  # valid duplicate (line 17)
    source = _write(tmp_path / "bad-rows.csv", IDENTITY_HEADER + "\n" + "\n".join(rows) + "\n")

    normalized = load_csv(source)
    # The five bad rows are excluded; the valid duplicate is kept.
    assert len(normalized.detections) == 11
    report = run_audit(normalized)
    by_rule: dict[str, list] = {}
    for issue in report.issues:
        by_rule.setdefault(issue.rule_id, []).append(issue)
    assert len(by_rule["VALIDATION.NON_FINITE_COORDINATE"]) == 2
    assert len(by_rule["VALIDATION.ILLEGAL_FRAME"]) == 2
    assert len(by_rule["VALIDATION.MISSING_TRACK_ID"]) == 1
    cited_rows = {
        row
        for rule in (
            "VALIDATION.NON_FINITE_COORDINATE",
            "VALIDATION.ILLEGAL_FRAME",
            "VALIDATION.MISSING_TRACK_ID",
        )
        for issue in by_rule[rule]
        for row in issue.evidence["source_rows"]
    }
    assert cited_rows == {12, 13, 14, 15, 16}
    # Valid rows are still audited: the duplicate is a structural ERROR.
    assert "STRUCT.DUPLICATE_TRACK_FRAME" in by_rule
    manifest = export_report(report, tmp_path / "bad-out", formats=("json",))
    document = json.loads(manifest.path_for("json").read_text(encoding="utf-8"))  # type: ignore[union-attr]
    assert validate_report_dict(document) == []


@pytest.mark.parametrize(
    ("name", "content", "message_part"),
    [
        ("empty.csv", "", "empty"),
        ("no-delimiter.csv", "frame track x y\n0 1 2 3\n", "delimiter"),
        ("dup-header.csv", "frame,frame,track_id,x,y\n0,0,1,2,3\n", "duplicated"),
        ("blank-header.csv", "frame,,track_id,x,y\n0,,1,2,3\n", "non-empty"),
        ("ragged.csv", "frame,track_id,x,y\n0,1,2\n", "field"),
        (
            "missing-column.csv",
            "sequence_id,frame,track_id,x\nSEQ-1,0,10,1.0\n",
            "not found",
        ),
    ],
)
def test_bad_csv_headers_fail_readably(
    tmp_path: Path, name: str, content: str, message_part: str
) -> None:
    source = _write(tmp_path / name, content)
    with pytest.raises(CsvInputError, match=message_part):
        load_csv(source)


def test_missing_file_unknown_preset_and_conflicting_map(tmp_path: Path) -> None:
    with pytest.raises(CsvInputError, match="not found"):
        load_csv(tmp_path / "does-not-exist.csv")
    one_row = IDENTITY_HEADER + "\n" + _track_rows(10, range(3))[0] + "\n"
    source = _write(tmp_path / "ok.csv", one_row)
    with pytest.raises(CsvInputError, match="Unknown preset"):
        load_csv(source, preset="cellpose")
    with pytest.raises(CsvInputError, match="either column_map or preset"):
        load_csv(source, preset="identity", column_map={"frame": "frame"})


def test_non_utf8_input_fails_readably(tmp_path: Path) -> None:
    source = tmp_path / "latin.csv"
    source.write_bytes(b"frame,track_id,x,y\n0,1,\xff\xfe,3\n")
    with pytest.raises(CsvInputError, match="UTF-8"):
        load_csv(source)


def test_header_only_csv_audits_to_empty_report(tmp_path: Path) -> None:
    source = _write(tmp_path / "header-only.csv", IDENTITY_HEADER + "\n")
    report = run_audit(load_csv(source))
    assert report.summary.detections == 0
    assert report.summary.tracklets == 0
    assert report.summary.error_count == 0
    manifest = export_report(report, tmp_path / "empty-out")
    document = json.loads((tmp_path / "empty-out" / "report.json").read_text(encoding="utf-8"))
    assert validate_report_dict(document) == []
    assert manifest.issue_count == len(report.issues)


def test_unknown_ruleset_and_export_format_rejected(tmp_path: Path) -> None:
    source = _write(
        tmp_path / "ok.csv",
        IDENTITY_HEADER + "\n" + "\n".join(_track_rows(10, range(10))) + "\n",
    )
    normalized = load_csv(source)
    with pytest.raises(ValueError, match="unknown ruleset"):
        run_audit(normalized, ruleset="experimental-v9")
    report = run_audit(normalized)
    with pytest.raises(ValueError, match="unknown export format"):
        export_report(report, tmp_path / "out", formats=("pdf",))
    with pytest.raises(ValueError, match="at least one export format"):
        export_report(report, tmp_path / "out", formats=())


def test_repeat_audit_and_export_are_byte_stable(tmp_path: Path) -> None:
    """A7: same CSV audited/exported twice -> same hash, same issues.csv."""
    source = _write(tmp_path / "division.csv", _division_csv(1, "division_complete"))
    first = run_audit(load_csv(source))
    second = run_audit(load_csv(source))
    assert report_hash(first) == report_hash(second)
    assert [i.issue_id for i in first.issues] == [i.issue_id for i in second.issues]
    export_report(first, tmp_path / "a", formats=("csv",))
    export_report(second, tmp_path / "b", formats=("csv",))
    assert (tmp_path / "a" / "issues.csv").read_bytes() == (
        tmp_path / "b" / "issues.csv"
    ).read_bytes()
