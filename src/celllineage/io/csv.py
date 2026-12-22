"""CSV input: reading, delimiter sniffing, column mapping (T002).

Contract (PROJECT_BOOK FR-01/FR-02, section 11):

- UTF-8 (a BOM is tolerated), comma or tab delimited, at most 50 MiB.
- The file is only read; it is never modified, uploaded, or copied into a
  report. Rows keep their 1-based source line number (header = 1).
- A bad header (empty file, blank or duplicated column names, missing mapped
  columns) raises :class:`CsvInputError` with a readable message naming what
  was expected and what was found. Mapping one source column to several
  canonical fields (e.g. ``x`` and ``y`` both reading ``"x"``) is likewise a
  :class:`CsvInputError`, never a silent duplication of values. Row-level
  data problems are *not* raised here; normalization reports them as issues.
- The TrackMate preset maps the spots-in-tracks export columns. That export
  carries no parent or event column, so those stay unmapped and therefore
  ``None`` after normalization — parents are never guessed.
"""

from __future__ import annotations

import csv as _csv
import hashlib
import io as _io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from celllineage.core.normalize import (
    SOURCE_ROW_KEY,
    duplicate_mapped_columns,
    normalize_table,
)
from celllineage.core.types import ColumnMap, NormalizedSequenceSet

MAX_CSV_BYTES = 50 * 1024 * 1024

IDENTITY_COLUMN_MAP = ColumnMap(
    sequence_id="sequence_id",
    frame="frame",
    track_id="track_id",
    x="x",
    y="y",
    z="z",
    timestamp="timestamp",
    parent_track_id="parent_track_id",
    event="event",
    confidence="confidence",
    area="area",
    mean_intensity="mean_intensity",
)

TRACKMATE_COLUMN_MAP = ColumnMap(
    frame="FRAME",
    track_id="TRACK_ID",
    x="POSITION_X",
    y="POSITION_Y",
    z="POSITION_Z",
    timestamp="POSITION_T",
    confidence="QUALITY",
    mean_intensity="MEAN_INTENSITY_CH1",
    source_node_id="ID",
)

PRESETS: dict[str, ColumnMap] = {
    "identity": IDENTITY_COLUMN_MAP,
    "trackmate": TRACKMATE_COLUMN_MAP,
}

# Header aliases used only to *suggest* a mapping in the UI; the user confirms.
_ALIASES: dict[str, tuple[str, ...]] = {
    "sequence_id": ("sequence_id", "sequence", "movie_id", "field_id"),
    "frame": ("frame", "FRAME", "frame_id", "t", "time_frame"),
    "track_id": ("track_id", "TRACK_ID", "trackid", "track", "label_id"),
    "x": ("x", "POSITION_X", "pos_x", "centroid_x"),
    "y": ("y", "POSITION_Y", "pos_y", "centroid_y"),
    "z": ("z", "POSITION_Z", "pos_z", "centroid_z"),
    "timestamp": ("timestamp", "POSITION_T", "time", "time_s"),
    "parent_track_id": ("parent_track_id", "parent_id", "parent", "PARENT_TRACK_ID"),
    "event": ("event", "EVENT"),
    "confidence": ("confidence", "QUALITY", "score"),
    "area": ("area", "AREA"),
    "mean_intensity": ("mean_intensity", "MEAN_INTENSITY_CH1", "intensity_mean"),
    "source_node_id": ("source_node_id", "ID", "spot_id", "SPOT_ID"),
}


class CsvInputError(ValueError):
    """Readable input problem: unreadable file, bad header, missing columns."""


@dataclass(frozen=True)
class CsvTable:
    """Raw CSV content plus provenance, before normalization."""

    columns: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]
    delimiter: str
    size_bytes: int
    sha256: str
    file_name: str


def _sniff_delimiter(header_line: str) -> str:
    tabs = header_line.count("\t")
    commas = header_line.count(",")
    if tabs == 0 and commas == 0:
        raise CsvInputError(
            "Could not detect a comma or tab delimiter in the header line: "
            f"{header_line.strip()!r}. Expected a comma- or tab-separated table."
        )
    return "\t" if tabs > commas else ","


def read_csv_table(path: str | Path) -> CsvTable:
    """Read a UTF-8 comma/tab CSV file, preserving source line numbers."""
    file_path = Path(path)
    if not file_path.is_file():
        raise CsvInputError(f"Input file not found: {file_path}")
    size_bytes = file_path.stat().st_size
    if size_bytes > MAX_CSV_BYTES:
        raise CsvInputError(
            f"Input file is {size_bytes} bytes, above the 50 MiB "
            f"({MAX_CSV_BYTES} bytes) limit: {file_path.name}"
        )
    raw = file_path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvInputError(
            f"Input file is not valid UTF-8 ({exc.reason} at byte {exc.start}): "
            f"{file_path.name}. Re-export the table as UTF-8 CSV."
        ) from exc

    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines) if line.strip()), None)
    if header_index is None:
        raise CsvInputError(f"Input file is empty; expected a header row: {file_path.name}")
    delimiter = _sniff_delimiter(lines[header_index])

    # line_num is the physical line a record ends on; correct even when a
    # quoted field contains newlines.
    reader = _csv.reader(_io.StringIO(text), delimiter=delimiter)
    numbered: list[tuple[int, list[str]]] = []
    for record in reader:
        numbered.append((reader.line_num, record))

    header_line_no, header = numbered[header_index]
    columns = tuple(name.strip() for name in header)
    if not columns or any(not name for name in columns):
        raise CsvInputError(
            f"Bad header on line {header_line_no}: column names must all be non-empty, "
            f"got {list(header)!r}."
        )
    seen: set[str] = set()
    duplicate_set: set[str] = set()
    for name in columns:
        if name in seen:
            duplicate_set.add(name)
        seen.add(name)
    duplicates = sorted(duplicate_set)
    if duplicates:
        raise CsvInputError(
            f"Bad header on line {header_line_no}: duplicated column name(s) "
            f"{duplicates}. Rename them so each column is unique."
        )

    rows: list[dict[str, Any]] = []
    for line_no, record in numbered[header_index + 1 :]:
        if not record or all(not cell.strip() for cell in record):
            continue
        if len(record) != len(columns):
            raise CsvInputError(
                f"Line {line_no} has {len(record)} field(s) but the header has "
                f"{len(columns)} column(s) {list(columns)}. Fix the row or the delimiter."
            )
        row: dict[str, Any] = dict(zip(columns, record, strict=True))
        row[SOURCE_ROW_KEY] = line_no
        rows.append(row)

    return CsvTable(
        columns=columns,
        rows=tuple(rows),
        delimiter=delimiter,
        size_bytes=size_bytes,
        sha256=hashlib.sha256(raw).hexdigest(),
        file_name=file_path.name,
    )


def guess_column_map(columns: tuple[str, ...] | list[str]) -> dict[str, str]:
    """Suggest canonical field -> column from known header aliases.

    A suggestion only; callers (UI) must let the user confirm before use.
    """
    available = {name: name for name in columns}
    lowered = {name.lower(): name for name in columns}
    suggestion: dict[str, str] = {}
    for field, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in available:
                suggestion[field] = available[alias]
                break
            if alias.lower() in lowered:
                suggestion[field] = lowered[alias.lower()]
                break
    return suggestion


def _resolve_map(
    table: CsvTable,
    column_map: ColumnMap | dict[str, str | None] | None,
    preset: str | None,
) -> ColumnMap:
    if preset is not None and column_map is not None:
        raise CsvInputError("Pass either column_map or preset, not both.")
    if preset is not None:
        if preset not in PRESETS:
            raise CsvInputError(
                f"Unknown preset {preset!r}; available presets: {sorted(PRESETS)}."
            )
        base = PRESETS[preset]
        # Presets are lenient about optional columns a given export may lack
        # (e.g. MEAN_INTENSITY_CH1), strict about required ones.
        kept = {
            field: column
            for field, column in base.mapped_columns().items()
            if column in table.columns or field in base.required_columns()
        }
        cmap = ColumnMap.model_validate(kept)
    elif column_map is not None:
        cmap = (
            column_map
            if isinstance(column_map, ColumnMap)
            else ColumnMap.model_validate(column_map)
        )
    else:
        cmap = IDENTITY_COLUMN_MAP
        kept = {
            field: column
            for field, column in cmap.mapped_columns().items()
            if column in table.columns or field in cmap.required_columns()
        }
        cmap = ColumnMap.model_validate(kept)

    reused = duplicate_mapped_columns(cmap)
    if reused:
        detail = "; ".join(
            f"column {column!r} mapped to {', '.join(fields)}"
            for column, fields in reused.items()
        )
        raise CsvInputError(
            "One source column may not feed several canonical fields: "
            + detail
            + ". Map each canonical field to its own column."
        )
    missing = {
        field: column
        for field, column in cmap.mapped_columns().items()
        if column not in table.columns
    }
    if missing:
        detail = ", ".join(f"{field} -> {column!r}" for field, column in sorted(missing.items()))
        raise CsvInputError(
            f"Mapped column(s) not found in {table.file_name}: {detail}. "
            f"Available columns: {list(table.columns)}."
        )
    return cmap


def load_csv(
    path: str | Path,
    column_map: ColumnMap | dict[str, str | None] | None = None,
    preset: str | None = None,
    coordinate_unit: str = "px",
    frame_interval: float | None = None,
) -> NormalizedSequenceSet:
    """Read ``path`` and normalize it in one step.

    With neither ``column_map`` nor ``preset``, the identity mapping is used
    (canonical column names, optional columns only when present).
    """
    table = read_csv_table(path)
    cmap = _resolve_map(table, column_map, preset)
    return normalize_table(
        table.rows,
        cmap,
        coordinate_unit=coordinate_unit,
        frame_interval=frame_interval,
    )
