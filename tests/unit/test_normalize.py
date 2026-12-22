"""T002 tests: column mapping, validation issues, TrackMate preset.

All data here is synthetic and hand-written for the input contract
(PROJECT_BOOK FR-01..FR-03, sections 9.1/10.1).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from celllineage.core.normalize import normalize_table
from celllineage.core.types import ColumnMap, Severity
from celllineage.io.csv import CsvInputError, guess_column_map, load_csv, read_csv_table

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
IDENTITY = ColumnMap(sequence_id="sequence_id", frame="frame", track_id="track_id", x="x", y="y")


def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "sequence_id": "S1",
        "frame": "0",
        "track_id": "10",
        "x": "1.0",
        "y": "2.0",
    }
    row.update(overrides)
    return row


def test_smoke_fixture_normalizes_with_parents_and_event() -> None:
    normalized = load_csv(FIXTURES / "smoke.csv")
    assert normalized.issues == ()
    assert len(normalized.detections) == 7
    assert normalized.sequence_ids == ("SYN-001",)
    by_id = {t.track_id: t for t in normalized.tracklets}
    assert set(by_id) == {"10", "11", "12"}
    assert by_id["10"].end_event == "division_complete"
    assert by_id["10"].parent_track_id is None
    assert by_id["11"].parent_track_id == "10"
    assert by_id["12"].parent_track_ids == ("10",)
    assert (by_id["11"].start_frame, by_id["11"].end_frame) == (3, 4)
    # Source rows are file line numbers, header = 1.
    assert [d.source_row for d in by_id["10"].detections] == [2, 3, 4]


def test_explicit_column_mapping_success() -> None:
    rows = [{"Frame": "0", "Track": "7", "X": "1.5", "Y": "-2.5", "Parent": ""}]
    normalized = normalize_table(
        rows,
        {"frame": "Frame", "track_id": "Track", "x": "X", "y": "Y", "parent_track_id": "Parent"},
    )
    assert normalized.issues == ()
    (detection,) = normalized.detections
    assert detection.sequence_id == "default"
    assert detection.track_id == "7"
    assert (detection.x, detection.y) == (1.5, -2.5)
    assert detection.parent_track_id is None  # empty parent is never guessed
    assert detection.source_row == 2


def test_missing_mapped_column_is_readable_error(tmp_path: Path) -> None:
    path = tmp_path / "tracks.csv"
    path.write_text("frame,track_id,x\n0,10,1.0\n", encoding="utf-8")
    with pytest.raises(CsvInputError) as excinfo:
        load_csv(path)
    message = str(excinfo.value)
    assert "y" in message
    assert "Available columns" in message


def test_bad_headers_are_readable_errors(tmp_path: Path) -> None:
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(CsvInputError, match="empty"):
        read_csv_table(empty)

    duplicated = tmp_path / "dup.csv"
    duplicated.write_text("frame,frame,track_id,x,y\n0,0,1,1,2\n", encoding="utf-8")
    with pytest.raises(CsvInputError, match="duplicated"):
        read_csv_table(duplicated)

    no_delimiter = tmp_path / "plain.csv"
    no_delimiter.write_text("justonecolumn\nvalue\n", encoding="utf-8")
    with pytest.raises(CsvInputError, match="delimiter"):
        read_csv_table(no_delimiter)


def test_tab_delimited_and_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / "tracks.tsv"
    path.write_bytes("﻿frame\ttrack_id\tx\ty\n0\t10\t1.0\t2.0\n".encode())
    table = read_csv_table(path)
    assert table.delimiter == "\t"
    normalized = load_csv(path)
    assert len(normalized.detections) == 1
    assert normalized.detections[0].track_id == "10"


def test_empty_values_and_missing_track_id() -> None:
    rows = [_row(track_id=""), _row(frame="1", x="")]
    normalized = normalize_table(rows, IDENTITY)
    assert normalized.detections == ()
    rule_ids = [issue.rule_id for issue in normalized.issues]
    assert "VALIDATION.MISSING_TRACK_ID" in rule_ids
    assert "VALIDATION.NON_FINITE_COORDINATE" in rule_ids
    assert all(issue.severity is Severity.ERROR for issue in normalized.issues)
    assert all(issue.evidence["source_rows"] for issue in normalized.issues)


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "abc", ""])
def test_non_finite_or_non_numeric_coordinates(bad: str) -> None:
    normalized = normalize_table([_row(x=bad)], IDENTITY)
    assert normalized.detections == ()
    assert [i.rule_id for i in normalized.issues] == ["VALIDATION.NON_FINITE_COORDINATE"]


@pytest.mark.parametrize("bad_frame", ["-1", "1.5", "first", "", "nan"])
def test_illegal_frames(bad_frame: str) -> None:
    normalized = normalize_table([_row(frame=bad_frame)], IDENTITY)
    assert normalized.detections == ()
    assert [i.rule_id for i in normalized.issues] == ["VALIDATION.ILLEGAL_FRAME"]


def test_integral_float_frame_and_id_are_normalized() -> None:
    normalized = normalize_table([_row(frame="3.0", track_id="10.0")], IDENTITY)
    (detection,) = normalized.detections
    assert detection.frame == 3
    assert detection.track_id == "10"


def test_duplicate_node_key_reported_and_rows_kept() -> None:
    rows = [_row(), _row(x="9.0"), _row(frame="1")]
    normalized = normalize_table(rows, IDENTITY)
    assert len(normalized.detections) == 3
    (issue,) = normalized.issues
    assert issue.rule_id == "VALIDATION.DUPLICATE_NODE_KEY"
    assert issue.track_ids == ("10",)
    assert issue.frame_range == (0, 0)
    assert issue.evidence["source_rows"] == [2, 3]


def test_inconsistent_parents_preserved_not_picked() -> None:
    cmap = ColumnMap(
        frame="frame", track_id="track_id", x="x", y="y", parent_track_id="parent_track_id"
    )
    rows = [
        {"frame": "0", "track_id": "11", "x": "0", "y": "0", "parent_track_id": "10"},
        {"frame": "1", "track_id": "11", "x": "1", "y": "0", "parent_track_id": "12"},
    ]
    normalized = normalize_table(rows, cmap)
    (tracklet,) = normalized.tracklets
    assert tracklet.parent_track_id is None
    assert tracklet.parent_track_ids == ("10", "12")


def test_invalid_optional_value_keeps_row() -> None:
    cmap = ColumnMap(frame="frame", track_id="track_id", x="x", y="y", area="area")
    rows = [{"frame": "0", "track_id": "1", "x": "0", "y": "0", "area": "huge"}]
    normalized = normalize_table(rows, cmap)
    (detection,) = normalized.detections
    assert detection.area is None
    assert [i.rule_id for i in normalized.issues] == ["VALIDATION.INVALID_OPTIONAL_VALUE"]


def test_trackmate_preset(tmp_path: Path) -> None:
    path = tmp_path / "spots.csv"
    path.write_text(
        "LABEL,ID,TRACK_ID,QUALITY,POSITION_X,POSITION_Y,POSITION_Z,POSITION_T,FRAME\n"
        "spot1,101,5,0.9,10.0,20.0,0.0,0.0,0\n"
        "spot2,102,5,0.8,11.0,20.5,0.0,30.0,1\n",
        encoding="utf-8",
    )
    normalized = load_csv(path, preset="trackmate")
    assert normalized.issues == ()
    assert len(normalized.detections) == 2
    first = normalized.detections[0]
    assert first.track_id == "5"
    assert first.source_node_id == "101"
    assert first.confidence == 0.9
    assert first.z == 0.0
    # The spots export has no parent column; none is invented.
    assert first.parent_track_id is None
    assert normalized.tracklets[0].parent_track_ids == ()


def test_trackmate_preset_missing_required_column(tmp_path: Path) -> None:
    path = tmp_path / "spots.csv"
    path.write_text("TRACK_ID,POSITION_X,POSITION_Y\n5,1.0,2.0\n", encoding="utf-8")
    with pytest.raises(CsvInputError, match="FRAME"):
        load_csv(path, preset="trackmate")


def test_guess_column_map_suggests_aliases() -> None:
    suggestion = guess_column_map(["FRAME", "TRACK_ID", "POSITION_X", "POSITION_Y"])
    assert suggestion == {
        "frame": "FRAME",
        "track_id": "TRACK_ID",
        "x": "POSITION_X",
        "y": "POSITION_Y",
    }


def test_coordinate_unit_and_frame_interval_validation() -> None:
    with pytest.raises(ValueError, match="coordinate_unit"):
        normalize_table([], IDENTITY, coordinate_unit=" ")
    with pytest.raises(ValueError, match="frame_interval"):
        normalize_table([], IDENTITY, frame_interval=0)
    normalized = normalize_table([_row()], IDENTITY, coordinate_unit="um", frame_interval=30.0)
    assert normalized.coordinate_unit == "um"
    assert normalized.frame_interval == 30.0
