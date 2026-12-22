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
  *kept*, so structural rules still see them. Every ``VALIDATION.*`` issue
  carries the section 9.5 witness fields (``source_rows``, ``observed``,
  ``threshold``) and non-empty ``limitations``.
- String IDs are preserved verbatim (only surrounding whitespace is
  stripped): ``"001"``, ``"1"``, ``"1.0"``, ``"+1"``, ``"1e3"`` and
  ``"9007199254740993"`` are six distinct IDs and never collapse through a
  float round-trip. Only genuinely numeric cell values (``int``/``float``
  from a DataFrame-like input) are canonicalized, so ``10`` and ``10.0``
  both become ``"10"``. ``source_node_id`` is verbatim for string cells
  (no stripping either); the missing-value markers below still count as
  absent. A consequence: a parent declared as ``"10.0"`` does not match a
  track exported as ``"10"`` -- fix the export, the audit does not guess.
- One source column may not feed two canonical fields: a column map that
  maps the same source column to more than one field raises ``ValueError``
  instead of silently duplicating the values (e.g. ``x`` and ``y`` both
  reading column ``"x"``).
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
    """Normalize an ID cell to a string without collapsing distinct IDs.

    String cells are verbatim apart from surrounding whitespace: ``"001"``,
    ``"1e3"`` and ``"9007199254740993"`` stay exactly as exported and never
    pass through ``float`` (which would merge them with ``"1"``, ``"1000"``
    and ``"9007199254740992"``). Only numeric-typed cells are
    canonicalized: ``int`` keeps its exact decimal form and an integral
    ``float`` loses the ``.0``.
    """
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return str(int(value)) if value.is_integer() else repr(value)
    text = str(value).strip()
    if text.lower() in _MISSING_STRINGS:
        return None
    return text


def _as_verbatim_id(value: Any) -> str | None:
    """``source_node_id``: string cells are preserved exactly as exported.

    No stripping and no numeric reinterpretation; only the missing-value
    markers (empty, ``nan``, ``none``, ...) count as absent. Numeric-typed
    cells fall back to the canonical form of :func:`_as_id`.
    """
    if isinstance(value, str):
        if value.strip().lower() in _MISSING_STRINGS:
            return None
        return value
    return _as_id(value)


def duplicate_mapped_columns(column_map: ColumnMap) -> dict[str, list[str]]:
    """Source columns mapped to more than one canonical field.

    Returns ``{source_column: [field, ...]}`` for every reused column;
    empty when the mapping is one-to-one.
    """
    by_column: dict[str, list[str]] = {}
    for field, column in column_map.mapped_columns().items():
        by_column.setdefault(column, []).append(field)
    return {
        column: sorted(fields)
        for column, fields in sorted(by_column.items())
        if len(fields) > 1
    }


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


def _observed_value(value: Any) -> Any:
    """JSON-safe rendering of a raw cell for the evidence witness."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    return repr(value)


def _issue(
    rule_id: str,
    sequence_id: str,
    track_ids: tuple[str, ...],
    frame_range: tuple[int, int] | None,
    source_rows: list[int],
    explanation: str,
    *,
    observed: Any,
    threshold: Any,
    limitations: tuple[str, ...],
    extra_evidence: dict[str, Any] | None = None,
) -> Issue:
    evidence: dict[str, Any] = {
        "source_rows": source_rows,
        "observed": _observed_value(observed),
        "threshold": threshold,
    }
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
        limitations=limitations,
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
    unit, non-positive frame interval, invalid column map, one source
    column mapped to several canonical fields). Row-level data problems
    are reported as issues in the result, never raised.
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
    reused = duplicate_mapped_columns(cmap)
    if reused:
        detail = "; ".join(
            f"column {column!r} mapped to {', '.join(fields)}"
            for column, fields in reused.items()
        )
        raise ValueError(
            "One source column may not feed several canonical fields: "
            + detail
            + ". Map each canonical field to its own column."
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

        # (rule_id, explanation, observed, threshold, limitations, extra)
        problems: list[
            tuple[str, str, Any, Any, tuple[str, ...], dict[str, Any]]
        ] = []
        row_excluded = (
            "The row is excluded from detections; no value was imputed "
            "or guessed for it.",
        )
        if track_id is None:
            problems.append(
                (
                    "VALIDATION.MISSING_TRACK_ID",
                    "Required track_id is empty or missing.",
                    cell("track_id"),
                    "non-empty track_id",
                    row_excluded,
                    {"column": cmap.track_id, "value": repr(cell("track_id"))},
                )
            )
        if frame is None:
            problems.append(
                (
                    "VALIDATION.ILLEGAL_FRAME",
                    "Frame must be a non-negative integer.",
                    cell("frame"),
                    "non-negative integer frame",
                    row_excluded,
                    {"column": cmap.frame, "value": repr(cell("frame"))},
                )
            )
        for field, parsed in (("x", x), ("y", y)):
            if parsed is None:
                problems.append(
                    (
                        "VALIDATION.NON_FINITE_COORDINATE",
                        f"Coordinate {field} is empty, non-numeric, or non-finite.",
                        cell(field),
                        "finite number",
                        row_excluded,
                        {"column": getattr(cmap, field), "value": repr(cell(field))},
                    )
                )
        if problems:
            for rule_id, explanation, observed, threshold, limits, extra in problems:
                issues.append(
                    _issue(
                        rule_id,
                        sequence_id,
                        (track_id,) if track_id else (),
                        (frame, frame) if frame is not None else None,
                        [source_row],
                        explanation,
                        observed=observed,
                        threshold=threshold,
                        limitations=limits,
                        extra_evidence=extra,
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
                        observed=raw,
                        threshold="finite number or empty",
                        limitations=(
                            "The row is kept and the field is treated as "
                            "absent; checks needing it skip this row.",
                        ),
                        extra_evidence={
                            "column": getattr(cmap, field),
                            "value": repr(raw),
                        },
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
                source_node_id=_as_verbatim_id(cell("source_node_id")),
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
                    observed=len(group),
                    threshold=1,
                    limitations=(
                        "All duplicate rows are kept; the audit cannot "
                        "tell which one is correct.",
                    ),
                    extra_evidence={"node_key": [sequence_id, frame, track_id]},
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
