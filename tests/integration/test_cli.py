"""CLI integration tests (P061-T008): audit / synthetic / validate-report.

Exit-code contract under test: audit 0 = no ERROR issue, 1 = ERROR
issue found, 2 = input/usage error; validate-report 0 = valid,
1 = invalid report, 2 = missing file / bad JSON. All data is synthetic.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from celllineage import __version__
from celllineage.cli import demo_csv_text, main
from celllineage.core.report import report_hash, validate_report_dict
from celllineage.io.csv import TRACKMATE_COLUMN_MAP

REPO_ROOT = Path(__file__).resolve().parents[2]
SMOKE_CSV = REPO_ROOT / "tests" / "fixtures" / "smoke.csv"
TRACKMATE_PRESET_JSON = REPO_ROOT / "presets" / "trackmate_csv.json"


def _read_report(output_dir: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((output_dir / "report.json").read_text(encoding="utf-8"))
    return data


def _severities(report: dict[str, Any]) -> set[str]:
    return {issue["severity"] for issue in report["issues"]}


def _write_csv(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# version / help
# ---------------------------------------------------------------------------


def test_version_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == f"celllineage {__version__}"


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.strip() == f"celllineage {__version__}"


def test_help_lists_subcommands_and_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for name in ("audit", "synthetic", "validate-report", "version"):
        assert name in out
    assert "Exit codes" in out


def test_no_command_prints_help_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: celllineage" in capsys.readouterr().out


def test_unknown_argument_is_usage_error_two() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["audit", "x.csv", "--output", "out", "--bogus"])
    assert excinfo.value.code == 2


# ---------------------------------------------------------------------------
# audit: happy paths and export
# ---------------------------------------------------------------------------


def test_audit_smoke_exports_three_files_and_validates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "out"
    assert main(["audit", str(SMOKE_CSV), "--output", str(output)]) == 0
    summary_line = capsys.readouterr().out.strip()
    assert summary_line.startswith("audit: ")
    assert "errors=0" in summary_line
    assert "\n" not in summary_line  # one-line summary

    for name in ("report.json", "issues.csv", "report.html"):
        assert (output / name).is_file(), name
    report = _read_report(output)
    assert report["schema"] == "celllineage.report/1"
    assert validate_report_dict(report) == []
    # Raw-file provenance is in run_metadata; schema stays frozen.
    raw_sha = hashlib.sha256(SMOKE_CSV.read_bytes()).hexdigest()
    assert report["run_metadata"]["input_file_sha256"] == raw_sha
    assert report["run_metadata"]["input_file_name"] == "smoke.csv"
    # P2-7: stdout names the raw-file hash input_file_sha256, distinct
    # from the report's top-level normalized-input input_sha256.
    assert f"input_file_sha256={raw_sha}" in summary_line
    assert f" input_sha256={raw_sha}" not in summary_line
    assert report["input_sha256"] != raw_sha
    assert report["run_metadata"]["report_hash"] == report_hash(report)

    assert main(["validate-report", str(output / "report.json")]) == 0
    assert "valid:" in capsys.readouterr().out


def test_audit_formats_subset(tmp_path: Path) -> None:
    output = tmp_path / "out"
    code = main(["audit", str(SMOKE_CSV), "--output", str(output), "--formats", "json"])
    assert code == 0
    assert (output / "report.json").is_file()
    assert not (output / "issues.csv").exists()
    assert not (output / "report.html").exists()


def test_audit_repeat_report_hash_stable_except_generated_at(tmp_path: Path) -> None:
    reports = []
    for name in ("first", "second"):
        output = tmp_path / name
        assert main(["audit", str(SMOKE_CSV), "--output", str(output)]) == 0
        reports.append(_read_report(output))
    first, second = reports
    assert first["run_metadata"]["report_hash"] == second["run_metadata"]["report_hash"]
    assert report_hash(first) == report_hash(second)
    for report in reports:
        report["run_metadata"].pop("generated_at", None)
    assert first == second


def test_audit_trackmate_preset_and_preset_file_agree(tmp_path: Path) -> None:
    rows = ["ID,TRACK_ID,FRAME,POSITION_X,POSITION_Y,POSITION_Z,POSITION_T,QUALITY"]
    rows += [f"{i + 1},7,{i},{10.0 + i},20.0,0.0,{i}.0,0.9" for i in range(6)]
    source = _write_csv(tmp_path / "trackmate.csv", "\n".join(rows) + "\n")

    hashes = []
    for name, map_arg in (("preset", "trackmate"), ("file", str(TRACKMATE_PRESET_JSON))):
        output = tmp_path / name
        assert main(["audit", str(source), "--map", map_arg, "--output", str(output)]) == 0
        report = _read_report(output)
        assert report["summary"]["detections"] == 6
        assert validate_report_dict(report) == []
        hashes.append(report["run_metadata"]["report_hash"])
    assert hashes[0] == hashes[1]


def test_trackmate_preset_json_mirrors_io_preset() -> None:
    data = json.loads(TRACKMATE_PRESET_JSON.read_text(encoding="utf-8"))
    assert data == TRACKMATE_COLUMN_MAP.mapped_columns()


def test_audit_custom_map_json(tmp_path: Path) -> None:
    source = _write_csv(
        tmp_path / "custom.csv",
        "seq,f,tid,cx,cy\nS1,0,1,0.0,0.0\nS1,1,1,1.0,0.1\nS1,2,1,2.0,0.0\n"
        "S1,3,1,3.0,0.1\nS1,4,1,4.0,0.0\nS1,5,1,5.0,0.1\n",
    )
    mapping = tmp_path / "map.json"
    mapping.write_text(
        json.dumps({"sequence_id": "seq", "frame": "f", "track_id": "tid", "x": "cx", "y": "cy"}),
        encoding="utf-8",
    )
    output = tmp_path / "out"
    assert main(["audit", str(source), "--map", str(mapping), "--output", str(output)]) == 0
    assert _read_report(output)["summary"]["detections"] == 6


# ---------------------------------------------------------------------------
# audit: exit-code semantics
# ---------------------------------------------------------------------------


def test_audit_error_issue_exits_one(tmp_path: Path) -> None:
    source = _write_csv(tmp_path / "demo.csv", demo_csv_text())
    output = tmp_path / "out"
    assert main(["audit", str(source), "--output", str(output)]) == 1
    assert "ERROR" in _severities(_read_report(output))


def test_audit_gap_warn_only_exits_zero_strict_exits_one(tmp_path: Path) -> None:
    rows = ["sequence_id,frame,track_id,x,y"]
    rows += [f"S1,{f},1,{float(f)},0.0" for f in (*range(4), *range(9, 15))]
    source = _write_csv(tmp_path / "gap.csv", "\n".join(rows) + "\n")

    output = tmp_path / "warn"
    assert main(["audit", str(source), "--output", str(output)]) == 0
    severities = _severities(_read_report(output))
    assert "WARN" in severities
    assert "ERROR" not in severities

    strict = tmp_path / "strict"
    code = main(["audit", str(source), "--output", str(strict), "--strict-continuity"])
    assert code == 1
    assert "ERROR" in _severities(_read_report(strict))

    # A generous max-gap policy makes the same table clean of gap findings.
    relaxed = tmp_path / "relaxed"
    code = main(["audit", str(source), "--output", str(relaxed), "--max-gap-frames", "5"])
    assert code == 0
    rule_ids = {issue["rule_id"] for issue in _read_report(relaxed)["issues"]}
    assert "TIME.GAP_EXCEEDED" not in rule_ids


def test_audit_allow_external_parents(tmp_path: Path) -> None:
    rows = ["sequence_id,frame,track_id,x,y,parent_track_id"]
    rows += [f"S1,{f},2,{float(f)},0.0,999" for f in range(6)]
    source = _write_csv(tmp_path / "orphan.csv", "\n".join(rows) + "\n")

    output = tmp_path / "default"
    assert main(["audit", str(source), "--output", str(output)]) == 1

    allowed = tmp_path / "allowed"
    code = main(["audit", str(source), "--output", str(allowed), "--allow-external-parents"])
    assert code == 0
    assert "ERROR" not in _severities(_read_report(allowed))


def test_audit_no_swap_and_speed_limit_flags(tmp_path: Path) -> None:
    source = _write_csv(tmp_path / "demo.csv", demo_csv_text())
    output = tmp_path / "out"
    code = main(
        [
            "audit",
            str(source),
            "--output",
            str(output),
            "--no-swap",
            "--absolute-speed-limit",
            "100",
            "--coordinate-unit",
            "um",
            "--frame-interval",
            "0.5",
        ]
    )
    assert code == 1  # duplicate ERROR remains
    rule_ids = {issue["rule_id"] for issue in _read_report(output)["issues"]}
    assert "MOTION.PAIRWISE_ID_SWAP_CANDIDATE" not in rule_ids


@pytest.mark.parametrize(
    "argv",
    [
        ["audit", "does-not-exist.csv", "--output", "OUT"],
        ["audit", "SMOKE", "--output", "OUT", "--map", "bogus-preset"],
        ["audit", "SMOKE", "--output", "OUT", "--formats", "json,pdf"],
        ["audit", "SMOKE", "--output", "OUT", "--formats", ""],
        ["audit", "SMOKE", "--output", "OUT", "--max-gap-frames", "-1"],
        ["audit", "SMOKE", "--output", "OUT", "--frame-interval", "0"],
        ["audit", "SMOKE", "--output", "OUT", "--absolute-speed-limit", "-3"],
    ],
)
def test_audit_usage_errors_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    resolved = [
        str(SMOKE_CSV) if arg == "SMOKE" else str(tmp_path / "out") if arg == "OUT" else arg
        for arg in argv
    ]
    assert main(resolved) == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_audit_bad_map_file_and_missing_columns_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_json = tmp_path / "map.json"
    bad_json.write_text("{not json", encoding="utf-8")
    assert (
        main(["audit", str(SMOKE_CSV), "--map", str(bad_json), "--output", str(tmp_path / "a")])
        == 2
    )
    assert "error:" in capsys.readouterr().err

    wrong = tmp_path / "wrong.json"
    wrong.write_text(
        json.dumps({"frame": "nope", "track_id": "track_id", "x": "x", "y": "y"}), encoding="utf-8"
    )
    assert (
        main(["audit", str(SMOKE_CSV), "--map", str(wrong), "--output", str(tmp_path / "b")]) == 2
    )
    err = capsys.readouterr().err
    assert "nope" in err
    assert not (tmp_path / "b" / "report.json").exists()


# ---------------------------------------------------------------------------
# synthetic + demo
# ---------------------------------------------------------------------------


def test_synthetic_writes_fixtures_manifest_and_demo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "synthetic"
    code = main(["synthetic", "--seed", "20261129", "--fixtures", "10", "--output", str(output)])
    assert code == 0
    assert capsys.readouterr().out.startswith("synthetic: ")

    lines = (output / "fixtures.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 10
    for line in lines:
        fixture = json.loads(line)
        assert fixture["fixture_id"].startswith("SYN-")
        assert fixture["rows"]

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["seed"] == 20261129
    assert manifest["fixture_count"] == 10
    assert manifest["dev_count"] + manifest["holdout_count"] == 10
    assert len(manifest["sha256"]) == 64

    demo = output / "demo.csv"
    assert demo.is_file()
    assert "SYN-DEMO" in demo.read_text(encoding="utf-8")


def test_synthetic_demo_audit_has_error_warn_undetermined(tmp_path: Path) -> None:
    synthetic_dir = tmp_path / "synthetic"
    assert main(["synthetic", "--fixtures", "5", "--output", str(synthetic_dir)]) == 0
    output = tmp_path / "audit"
    assert main(["audit", str(synthetic_dir / "demo.csv"), "--output", str(output)]) == 1
    report = _read_report(output)
    assert {"ERROR", "WARN", "UNDETERMINED"} <= _severities(report)
    assert validate_report_dict(report) == []
    for name in ("report.json", "issues.csv", "report.html"):
        assert (output / name).is_file(), name


def test_synthetic_invalid_fixture_count_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["synthetic", "--fixtures", "0", "--output", str(tmp_path / "s")]) == 2
    assert capsys.readouterr().err.startswith("error: ")


# ---------------------------------------------------------------------------
# validate-report
# ---------------------------------------------------------------------------


def _valid_report_file(tmp_path: Path) -> Path:
    output = tmp_path / "out"
    assert main(["audit", str(SMOKE_CSV), "--output", str(output)]) == 0
    return output / "report.json"


def test_validate_report_invalid_prints_each_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report_path = _valid_report_file(tmp_path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    data["summary"]["error_count"] = 99
    data["schema"] = "celllineage.report/999"
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()  # drain the audit summary line

    assert main(["validate-report", str(broken)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("invalid: ")
    problem_lines = [line for line in out.splitlines() if line.startswith("- ")]
    assert len(problem_lines) >= 2


def test_validate_report_tampered_issue_fails_hash_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report_path = _valid_report_file(tmp_path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["issues"], "smoke report is expected to carry abstention issues"
    data["issues"][0]["explanation"] = "edited after the fact"
    broken = tmp_path / "tampered.json"
    broken.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()  # drain the audit summary line

    assert main(["validate-report", str(broken)]) == 1
    assert "report_hash" in capsys.readouterr().out


def test_validate_report_missing_hash_is_invalid_not_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """P2-5: deleting run_metadata.report_hash must fail closed."""
    report_path = _valid_report_file(tmp_path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    del data["run_metadata"]["report_hash"]
    data["summary"]["detections"] = 99999
    broken = tmp_path / "no-hash.json"
    broken.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()  # drain the audit summary line

    assert main(["validate-report", str(broken)]) == 1
    out = capsys.readouterr().out
    assert "report_hash" in out


def test_validate_report_missing_and_bad_json_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["validate-report", str(tmp_path / "nope.json")]) == 2
    assert "error:" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text("not json at all", encoding="utf-8")
    assert main(["validate-report", str(bad)]) == 2
    assert "not valid JSON" in capsys.readouterr().err
