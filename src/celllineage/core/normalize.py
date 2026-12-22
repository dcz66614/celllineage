"""Normalize raw trajectory rows into the frozen schema (T002).

Contract (PROJECT_BOOK sections 9.1, 10.2; FR-02, FR-03):

- ``normalize_table(rows, column_map, coordinate_unit="px", frame_interval=None)``
- Missing parents are never guessed; unmapped/absent parent stays ``None``.
- ``source_row`` (1-based input line, header = 1) is retained per detection.
  Rows may carry an explicit ``_source_row`` (the CSV reader sets it);
  otherwise rows are numbered from 2, as if under a header line.
- Row-level data problems (empty required values, non-finite coordinates,
  illegal frames) become ``VALIDATION.*`` issues citing the source row, and
  the row is excluded from detections. Duplicate node keys are reported and
  *kept*, so structural rules still see them.
- Output ordering is deterministic: detections sorted by
  (sequence_id, track_id, frame, source_row), tracklets by
  (sequence_id, track_id), issues by (rule_id, sequence_id, source rows).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from celllineage.core.types import (
    DEFAULT_SEQUENCE_ID,
    ColumnMap,
    Detection,
    Issue,
    NormalizedSequenceSet,
    Severity,
    Tracklet,
)

SOURCE_ROW_KEY = "_source_row"

_MISSING_STRINGS = {"", "nan", "none", "null", "na", "n/a"}


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and value.strip().lower() in _MISSING_STRINGS


def _as_id(value: Any) -> str | None:
    """Normalize an ID cell to a string; integral floats lose the ``.0``."""
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return str(int(value)) if value.is_integer() else repr(value)
    text = str(value).strip()
    if text.lower() in _MISSING_STRINGS:
        return None
    # CSV exports often render integer IDs as "10.0".
    try:
        number = float(text)
    except ValueError:
        return text
    if math.isfinite(number) and number.is_integer() and _looks_numeric(text):
        return str(int(number))
    return text


def _looks_numeric(text: str) -> bool:
    return all(ch.isdigit() or ch in "+-.eE" for ch in text)


def _as_frame(value: Any) -> int | None:
    """Parse a non-negative integer frame; ``None`` when illegal."""
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    try:
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not number.is_integer() or number < 0:
        return None
    return int(number)


def _as_finite_float(value: Any) -> float | None:
    if _is_missing(value) or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _issue(
    rule_id: str,
    sequence_id: str,
    track_ids: tuple[str, ...],
    frame_range: tuple[int, int] | None,
    source_rows: list[int],
    explanation: str,
    extra_evidence: dict[str, Any] | None = None,
) -> Issue:
    evidence: dict[str, Any] = {"source_rows": source_rows}
    if extra_evidence:
        evidence.update(extra_evidence)
    suffix = "-".join(str(r) for r in source_rows)
    return Issue(
        issue_id=f"{sequence_id}:{rule_id}:{suffix}",
        rule_id=rule_id,
        severity=Severity.ERROR,
        sequence_id=sequence_id,
        track_ids=track_ids,
        frame_range=frame_range,
        evidence=evidence,
        explanation=explanation,
    )


def _rows_as_mappings(rows: Any) -> list[Mapping[str, Any]]:
    """Accept an iterable of mappings or a pandas DataFrame (duck-typed)."""
    to_dict = getattr(rows, "to_dict", None)
    if callable(to_dict) and hasattr(rows, "columns"):
        records = to_dict("records")
        return [dict(record) for record in records]
    return list(rows)


def normalize_table(
    rows: Iterable[Mapping[str, Any]] | Any,
    column_map: ColumnMap | Mapping[str, str | None],
    coordinate_unit: str = "px",
    frame_interval: float | None = None,
) -> NormalizedSequenceSet:
    """Normalize raw rows according to ``column_map``.

    Raises ``ValueError`` only for contract-level problems (empty coordinate
    unit, non-positive frame interval, invalid column map). Row-level data
    problems are reported as issues in the result, never raised.
    """
    if not coordinate_unit or not coordinate_unit.strip():
        raise ValueError("coordinate_unit must be a non-empty string")
    if frame_interval is not None and (
        not math.isfinite(frame_interval) or frame_interval <= 0
    ):
        raise ValueError("frame_interval must be a positive finite number")
    cmap = (
        column_map
        if isinstance(column_map, ColumnMap)
        else ColumnMap.model_validate(dict(column_map))
    )

    detections: list[Detection] = []
    issues: list[Issue] = []

    for index, row in enumerate(_rows_as_mappings(rows)):
        raw_source_row = row.get(SOURCE_ROW_KEY)
        source_row = (
            int(raw_source_row)
            if isinstance(raw_source_row, int) and not isinstance(raw_source_row, bool)
            else index + 2
        )

        def cell(field: str, _row: Mapping[str, Any] = row) -> Any:
            column = getattr(cmap, field)
            return _row.get(column) if column else None

        sequence_id = _as_id(cell("sequence_id")) or DEFAULT_SEQUENCE_ID
        track_id = _as_id(cell("track_id"))
        frame = _as_frame(cell("frame"))
        x = _as_finite_float(cell("x"))
        y = _as_finite_float(cell("y"))

        problems: list[tuple[str, str, dict[str, Any]]] = []
        if track_id is None:
            problems.append(
                (
                    "VALIDATION.MISSING_TRACK_ID",
                    "Required track_id is empty or missing.",
                    {"column": cmap.track_id},
                )
            )
        if frame is None:
            problems.append(
                (
                    "VALIDATION.ILLEGAL_FRAME",
                    "Frame must be a non-negative integer.",
                    {"column": cmap.frame, "value": repr(cell("frame"))},
                )
            )
        for field, parsed in (("x", x), ("y", y)):
            if parsed is None:
                problems.append(
                    (
                        "VALIDATION.NON_FINITE_COORDINATE",
                        f"Coordinate {field} is empty, non-numeric, or non-finite.",
                        {"column": getattr(cmap, field), "value": repr(cell(field))},
                    )
                )
        if problems:
            for rule_id, explanation, extra in problems:
                issues.append(
                    _issue(
                        rule_id,
                        sequence_id,
                        (track_id,) if track_id else (),
                        (frame, frame) if frame is not None else None,
                        [source_row],
                        explanation,
                        extra,
                    )
                )
            continue

        assert track_id is not None and frame is not None and x is not None and y is not None

        optional_floats: dict[str, float | None] = {}
        for field in ("z", "timestamp", "confidence", "area", "mean_intensity"):
            raw = cell(field)
            parsed_optional = _as_finite_float(raw)
            if getattr(cmap, field) and not _is_missing(raw) and parsed_optional is None:
                issues.append(
                    _issue(
                        "VALIDATION.INVALID_OPTIONAL_VALUE",
                        sequence_id,
                        (track_id,),
                        (frame, frame),
                        [source_row],
                        f"Optional field {field} is non-numeric or non-finite; treated as absent.",
                        {"column": getattr(cmap, field), "value": repr(raw)},
                    )
                )
            optional_floats[field] = parsed_optional

        event_raw = cell("event")
        event = None if _is_missing(event_raw) else str(event_raw).strip() or None

        detections.append(
            Detection(
                sequence_id=sequence_id,
                frame=frame,
                track_id=track_id,
                x=x,
                y=y,
                z=optional_floats["z"],
                timestamp=optional_floats["timestamp"],
                source_row=source_row,
                parent_track_id=_as_id(cell("parent_track_id")),
                event=event,
                confidence=optional_floats["confidence"],
                area=optional_floats["area"],
                mean_intensity=optional_floats["mean_intensity"],
                source_node_id=_as_id(cell("source_node_id")),
            )
        )

    detections.sort(key=lambda d: (d.sequence_id, d.track_id, d.frame, d.source_row))

    # Duplicate node keys: report once per key, keep every row.
    by_key: dict[tuple[str, int, str], list[Detection]] = {}
    for detection in detections:
        by_key.setdefault(detection.node_key, []).append(detection)
    for (sequence_id, frame, track_id), group in sorted(by_key.items()):
        if len(group) > 1:
            issues.append(
                _issue(
                    "VALIDATION.DUPLICATE_NODE_KEY",
                    sequence_id,
                    (track_id,),
                    (frame, frame),
                    sorted(d.source_row for d in group),
                    "Duplicate node key (sequence_id, frame, track_id); all rows kept "
                    "for structural rules.",
                    {"node_key": [sequence_id, frame, track_id]},
                )
            )

    tracklets = _build_tracklets(detections)
    issues.sort(
        key=lambda i: (
            i.rule_id,
            i.sequence_id,
            i.track_ids,
            [int(r) for r in i.evidence.get("source_rows", [])],
        )
    )
    return NormalizedSequenceSet(
        detections=tuple(detections),
        tracklets=tuple(tracklets),
        issues=tuple(issues),
        coordinate_unit=coordinate_unit,
        frame_interval=frame_interval,
    )


def _build_tracklets(detections: list[Detection]) -> list[Tracklet]:
    grouped: dict[tuple[str, str], list[Detection]] = {}
    for detection in detections:
        grouped.setdefault((detection.sequence_id, detection.track_id), []).append(detection)

    tracklets: list[Tracklet] = []
    for (sequence_id, track_id), group in sorted(grouped.items()):
        ordered = sorted(group, key=lambda d: (d.frame, d.source_row))
        parents: list[str] = []
        for detection in ordered:
            parent = detection.parent_track_id
            if parent is not None and parent not in parents:
                parents.append(parent)
        events: list[str] = []
        for detection in ordered:
            if detection.event is not None and detection.event not in events:
                events.append(detection.event)
        tracklets.append(
            Tracklet(
                sequence_id=sequence_id,
                track_id=track_id,
                start_frame=ordered[0].frame,
                end_frame=ordered[-1].frame,
                detections=tuple(ordered),
                parent_track_id=parents[0] if len(parents) == 1 else None,
                parent_track_ids=tuple(parents),
                end_event=ordered[-1].event,
                events=tuple(events),
            )
        )
    return tracklets
