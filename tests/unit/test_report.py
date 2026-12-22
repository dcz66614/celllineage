"""T006 tests: audit orchestration, report schema, export, determinism.

Anchors: PROJECT_BOOK.md sections 9.5/10.3/13, SPEC_FREEZE A7 (same
input/config -> same canonical report hash, generation time excluded)
and A10 (``celllineage.report/1`` fields + minimal evidence witness).
All data is synthetic.
"""

from __future__ import annotations

import csv
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from celllineage.core.audit import run_audit
from celllineage.core.normalize import normalize_table
from celllineage.core.report import (
    CSV_COLUMNS,
    canonical_json,
    export_report,
    issue_sort_key,
    report_hash,
    report_to_dict,
    validate_report_dict,
)
from celllineage.core.rules_motion import MotionConfig
from celllineage.core.types import (
    REPORT_SCHEMA,
    AuditConfig,
    ColumnMap,
    Issue,
    NormalizedSequenceSet,
    Severity,
)
from celllineage.io.csv import load_csv

SMOKE_CSV = Path(__file__).resolve().parents[1] / "fixtures" / "smoke.csv"

COLUMN_MAP = ColumnMap(
    sequence_id="sequence_id",
    frame="frame",
    track_id="track_id",
    x="x",
    y="y",
    parent_track_id="parent_track_id",
    event="event",
)


def _rows() -> list[dict[str, Any]]:
    """Synthetic rows: a clean parent, two children, one duplicate, one gap."""
    rows: list[dict[str, Any]] = []
    for frame in range(3):
        rows.append(
            {
                "sequence_id": "SYN-001",
                "frame": frame,
                "track_id": "10",
                "x": 10.0 + frame,
                "y": 5.0,
                "parent_track_id": "",
                "event": "division_complete" if frame == 2 else "",
            }
        )
    for track_id, x0 in (("11", 11.1), ("12", 13.0)):
        for frame in (3, 4, 5, 6, 7, 8):
            rows.append(
                {
                    "sequence_id": "SYN-001",
                    "frame": frame,
                    "track_id": track_id,
                    "x": x0 + 0.3 * (frame - 3),
                    "y": 6.0,
                    "parent_track_id": "10",
                    "event": "",
                }
            )
    # Duplicate node key for track 11 at frame 4 (kept + reported).
    rows.append(
        {
            "sequence_id": "SYN-001",
            "frame": 4,
            "track_id": "11",
            "x": 999.5,
            "y": 6.0,
            "parent_track_id": "10",
            "event": "",
        }
    )
    # Track 13 with a gap beyond max_gap_frames=2 and a distinctive
    # coordinate that must not be copied into the report.
    for frame, x in ((0, 12345.678), (1, 12346.678), (9, 12354.678)):
        rows.append(
            {
                "sequence_id": "SYN-001",
                "frame": frame,
                "track_id": "13",
                "x": x,
                "y": 40.0,
                "parent_track_id": "",
                "event": "",
            }
        )
    return rows


def _normalized() -> NormalizedSequenceSet:
    return normalize_table(_rows(), COLUMN_MAP)


# ---------------------------------------------------------------------------
# Schema validation: positive and negative
# ---------------------------------------------------------------------------


def test_report_schema_positive() -> None:
    report = run_audit(_normalized())
    data = report_to_dict(report)
    assert data["schema"] == REPORT_SCHEMA == "celllineage.report/1"
    assert validate_report_dict(data) == []
    assert set(data) == {
        "schema",
        "project_version",
        "input_sha256",
        "config_sha256",
        "summary",
        "issues",
        "graph",
        "run_metadata",
    }
    assert len(data["input_sha256"]) == 64
    assert len(data["config_sha256"]) == 64
    for issue in data["issues"]:
        assert set(issue) == {
            "issue_id",
            "rule_id",
            "severity",
            "sequence_id",
            "track_ids",
            "frame_range",
            "evidence",
            "explanation",
            "limitations",
        }
        assert issue["severity"] in {member.value for member in Severity}


def _mutated(mutator: Any) -> dict[str, Any]:
    data = deepcopy(report_to_dict(run_audit(_normalized())))
    mutator(data)
    return data


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update(schema="celllineage.report/2"),
        lambda d: d.pop("summary"),
        lambda d: d.update(unexpected_field=1),
        lambda d: d.update(input_sha256="not-a-hash"),
        lambda d: d.update(config_sha256=""),
        lambda d: d["summary"].update(error_count=d["summary"]["error_count"] + 1),
        lambda d: d["summary"].update(detections=-1),
        lambda d: d["summary"].update(tracklets="many"),
        lambda d: d["issues"][0].update(severity="CRITICAL"),
        lambda d: d["issues"][0].pop("evidence"),
        lambda d: d["issues"][0].update(frame_range=[5, 2]),
        lambda d: d["issues"][0].update(track_ids="10"),
        lambda d: d["issues"].append(deepcopy(d["issues"][0])),
        lambda d: d["graph"].update(nodes=[{"sequence_id": "SYN-001"}]),
        lambda d: d.update(issues="none"),
        # P2-5 fail-closed: hash/metadata/summary/graph tampering.
        lambda d: d["run_metadata"].pop("report_hash"),
        lambda d: d["run_metadata"].update(report_hash="0" * 64),
        lambda d: d["run_metadata"].pop("generated_at"),
        lambda d: d["run_metadata"].update(severity_counts={"ERROR": 99}),
        lambda d: d["summary"].update(detections=99999),
        lambda d: d["summary"].update(tracklets=d["summary"]["tracklets"] + 1),
        lambda d: d["summary"].update(sequences=d["summary"]["sequences"] + 1),
        lambda d: d["summary"].update(
            lineage_components=d["summary"]["lineage_components"] + 1
        ),
        lambda d: d["graph"]["nodes"].append(deepcopy(d["graph"]["nodes"][0])),
        lambda d: d["graph"]["nodes"][0].update(start_frame=99, end_frame=1),
        lambda d: d["graph"]["edges"].append(deepcopy(d["graph"]["edges"][0])),
        lambda d: d["graph"]["edges"][0].update(child_track_id="no-such-track"),
        lambda d: d["graph"]["nodes"][1].update(parent_track_id=None),
        lambda d: d["issues"][0].update(evidence={}),
    ],
)
def test_report_schema_negative(mutator: Any) -> None:
    assert validate_report_dict(_mutated(mutator)) != []


def test_validate_report_fail_closed_on_review_probe() -> None:
    """T013 P2-5 probe: deleted hash + edited summary/graph must fail."""

    def tamper(data: dict[str, Any]) -> None:
        data["run_metadata"].pop("report_hash")
        data["summary"].update(detections=99999, tracklets=99999)
        data["graph"]["nodes"].append(deepcopy(data["graph"]["nodes"][0]))
        data["graph"]["nodes"][0].update(start_frame=99, end_frame=1)

    problems = validate_report_dict(_mutated(tamper))
    assert problems
    assert any("report_hash" in problem for problem in problems)
    assert any("duplicate graph node" in problem for problem in problems)
    assert any("start_frame" in problem for problem in problems)


def test_validate_report_recount_catches_rehashed_tamper() -> None:
    """Even with a recomputed hash, summary/graph edits fail the recount."""

    def tamper(data: dict[str, Any]) -> None:
        data["summary"]["tracklets"] += 1
        data["graph"]["nodes"][0].update(start_frame=99, end_frame=1)
        data["run_metadata"]["report_hash"] = report_hash(data)

    problems = validate_report_dict(_mutated(tamper))
    assert any("summary.tracklets" in problem for problem in problems)
    assert any("start_frame" in problem for problem in problems)
    assert not any("report_hash" in problem for problem in problems)


def test_validate_report_dict_rejects_non_object() -> None:
    assert validate_report_dict([1, 2, 3]) != []
    assert validate_report_dict(None) != []
    assert validate_report_dict("report") != []


# ---------------------------------------------------------------------------
# Determinism (A7) and config sensitivity
# ---------------------------------------------------------------------------


def test_same_input_same_config_same_hash() -> None:
    first = run_audit(_normalized())
    second = run_audit(_normalized())
    assert report_hash(first) == report_hash(second)
    assert first.input_sha256 == second.input_sha256
    assert first.config_sha256 == second.config_sha256
    assert [issue.issue_id for issue in first.issues] == [issue.issue_id for issue in second.issues]
    assert first.run_metadata["report_hash"] == report_hash(first)
    # Generation time is recorded but excluded from the stable hash.
    retimed = first.model_copy(
        update={
            "run_metadata": {
                **first.run_metadata,
                "generated_at": "2099-01-01T00:00:00+00:00",
            }
        }
    )
    assert report_hash(retimed) == report_hash(first)


def test_explicit_default_config_hashes_like_none() -> None:
    implicit = run_audit(_normalized())
    explicit = run_audit(_normalized(), config=AuditConfig(), motion_config=MotionConfig())
    assert implicit.config_sha256 == explicit.config_sha256
    assert report_hash(implicit) == report_hash(explicit)


def test_changed_config_changes_hash() -> None:
    baseline = run_audit(_normalized())
    changed = run_audit(_normalized(), config=AuditConfig(max_gap_frames=9))
    assert changed.config_sha256 != baseline.config_sha256
    assert report_hash(changed) != report_hash(baseline)
    changed_motion = run_audit(_normalized(), motion_config=MotionConfig(min_samples=3))
    assert changed_motion.config_sha256 != baseline.config_sha256


def test_unknown_ruleset_rejected() -> None:
    with pytest.raises(ValueError, match="unknown ruleset"):
        run_audit(_normalized(), ruleset="default-v2")


# ---------------------------------------------------------------------------
# Ordering, de-duplication, summary counting
# ---------------------------------------------------------------------------


def test_issue_ordering_is_deterministic() -> None:
    normalized = _normalized()
    reversed_issues = normalized.model_copy(update={"issues": tuple(reversed(normalized.issues))})
    first = run_audit(normalized)
    second = run_audit(reversed_issues)
    assert [issue.issue_id for issue in first.issues] == [issue.issue_id for issue in second.issues]
    assert list(first.issues) == sorted(first.issues, key=issue_sort_key)


def test_conflicting_duplicate_issue_id_keeps_most_severe() -> None:
    normalized = _normalized()
    warn = Issue(
        issue_id="SYN-001:TEST.CONFLICT:1",
        rule_id="TEST.CONFLICT",
        severity=Severity.WARN,
        sequence_id="SYN-001",
        track_ids=("11",),
        frame_range=(3, 3),
        evidence={"source_rows": [5]},
        explanation="warning version",
    )
    error = warn.model_copy(update={"severity": Severity.ERROR, "explanation": "error version"})
    injected = normalized.model_copy(update={"issues": (*normalized.issues, warn, error, error)})
    report = run_audit(injected)
    kept = [i for i in report.issues if i.issue_id == "SYN-001:TEST.CONFLICT:1"]
    assert len(kept) == 1
    assert kept[0].severity is Severity.ERROR
    assert any("Duplicate issue_id" in note for note in kept[0].limitations)
    assert report.run_metadata["conflicting_duplicate_issue_ids_discarded"] == 1


def test_summary_counts_and_undetermined_basis() -> None:
    report = run_audit(_normalized())
    summary = report.summary
    assert summary.sequences == 1
    assert summary.detections == len(_normalized().detections)
    assert summary.tracklets == 4
    # {10, 11, 12} are one component; orphan track 13 is another.
    assert summary.lineage_components == 2
    recount = {severity: 0 for severity in Severity}
    for issue in report.issues:
        recount[issue.severity] += 1
    assert summary.error_count == recount[Severity.ERROR] > 0
    assert summary.warning_count == recount[Severity.WARN]
    # undetermined_count = UNDETERMINED + UNASSESSED (abstentions).
    assert summary.undetermined_count == (
        recount[Severity.UNDETERMINED] + recount[Severity.UNASSESSED]
    )
    assert summary.undetermined_count > 0  # short/uniform tracks abstain
    assert report.run_metadata["severity_counts"]["UNASSESSED"] == recount[Severity.UNASSESSED]
    # Graph references: every tracklet a node, both division edges kept.
    assert len(report.graph.nodes) == 4
    assert {(e.parent_track_id, e.child_track_id) for e in report.graph.edges} == {
        ("10", "11"),
        ("10", "12"),
    }


def test_report_does_not_copy_raw_input() -> None:
    report = run_audit(_normalized())
    serialized = canonical_json(report_to_dict(report))
    assert "12345.678" not in serialized
    assert "detections" not in report_to_dict(report)


# ---------------------------------------------------------------------------
# Export: re-read JSON/CSV/HTML, counts agree, HTML is standalone
# ---------------------------------------------------------------------------


def test_export_reread_counts_agree(tmp_path: Path) -> None:
    report = run_audit(_normalized())
    manifest = export_report(report, tmp_path / "out")
    assert manifest.formats == ("json", "csv", "html")
    assert manifest.issue_count == len(report.issues)
    assert manifest.report_hash == report_hash(report)

    data = json.loads(manifest.files["json"].read_text(encoding="utf-8"))
    assert validate_report_dict(data) == []
    assert len(data["issues"]) == len(report.issues)
    assert report_hash(data) == report_hash(report)
    assert data["summary"] == report_to_dict(report)["summary"]

    with manifest.files["csv"].open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert tuple(rows[0]) == CSV_COLUMNS if rows else True
    assert len(rows) == len(report.issues)
    assert [row["issue_id"] for row in rows] == [issue.issue_id for issue in report.issues]
    for row in rows:
        json.loads(row["evidence"])  # evidence cell is valid JSON

    page = manifest.files["html"].read_text(encoding="utf-8")
    assert str(report.summary.error_count) in page
    for issue in report.issues:
        assert issue.issue_id in page


def test_issues_csv_escapes_formula_injection(tmp_path: Path) -> None:
    """P2-6: cells starting with =/+/-/@ get a single-quote prefix."""
    from celllineage.core.types import AuditReport

    payload = "=2+5+cmd|' /C calc'!A0"
    issues = tuple(
        Issue(
            issue_id=f"SYN-001:TEST.FORMULA:{index}",
            rule_id="TEST.FORMULA",
            severity=Severity.WARN,
            sequence_id=f"{lead}sequence",
            track_ids=(payload if index == 0 else f"{lead}track",),
            frame_range=(0, 1),
            evidence={"source_rows": [2]},
            explanation=f"{lead}explanation",
            limitations=(f" {lead}limitation",),
        )
        for index, lead in enumerate(("=", "+", "-", "@"))
    )
    report = AuditReport(
        project_version="0.1.0",
        input_sha256="0" * 64,
        config_sha256="1" * 64,
        issues=issues,
    )
    manifest = export_report(report, tmp_path, formats=("csv",))
    with manifest.files["csv"].open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 4
    by_lead = {row["sequence_id"][1]: row for row in rows}
    assert set(by_lead) == {"=", "+", "-", "@"}
    for lead, row in by_lead.items():
        assert row["sequence_id"] == f"'{lead}sequence"
        assert row["explanation"] == f"'{lead}explanation"
        assert row["limitations"] == f"' {lead}limitation"
        assert row["track_ids"].startswith("'")
    assert by_lead["="]["track_ids"] == "'" + payload
    # Ordinary cells are untouched.
    assert by_lead["="]["rule_id"] == "TEST.FORMULA"
    assert by_lead["="]["frame_start"] == "0"


def test_html_has_no_external_resources_and_states_boundary(
    tmp_path: Path,
) -> None:
    report = run_audit(_normalized())
    manifest = export_report(report, tmp_path, formats=("html",))
    page = manifest.files["html"].read_text(encoding="utf-8")
    assert "http://" not in page
    assert "https://" not in page
    assert "<script" not in page
    assert "<link" not in page
    assert "src=" not in page
    assert "<style>" in page  # embedded CSS
    assert "synthetic" in page
    assert "UNDETERMINED" in page


def test_export_format_validation(tmp_path: Path) -> None:
    report = run_audit(_normalized())
    manifest = export_report(report, tmp_path, formats=("json", "json"))
    assert manifest.formats == ("json",)
    assert manifest.path_for("csv") is None
    with pytest.raises(ValueError, match="unknown export format"):
        export_report(report, tmp_path, formats=("pdf",))
    with pytest.raises(ValueError, match="at least one"):
        export_report(report, tmp_path, formats=())


# ---------------------------------------------------------------------------
# Full chain on the smoke fixture: csv -> normalize -> audit -> export
# ---------------------------------------------------------------------------


def test_smoke_csv_full_chain(tmp_path: Path) -> None:
    normalized = load_csv(SMOKE_CSV)
    report = run_audit(normalized)
    assert report.summary.sequences == 1
    assert report.summary.detections == 7
    assert report.summary.tracklets == 3
    assert report.summary.lineage_components == 1
    assert {(e.parent_track_id, e.child_track_id) for e in report.graph.edges} == {
        ("10", "11"),
        ("10", "12"),
    }
    manifest = export_report(report, tmp_path / "smoke-out")
    data = json.loads(manifest.files["json"].read_text(encoding="utf-8"))
    assert validate_report_dict(data) == []
    assert report_hash(data) == report_hash(report)
    with manifest.files["csv"].open(newline="", encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == len(report.issues)
    assert manifest.files["html"].is_file()
    # Re-running the whole chain reproduces the identical hash (A7).
    assert report_hash(run_audit(load_csv(SMOKE_CSV))) == report_hash(report)
