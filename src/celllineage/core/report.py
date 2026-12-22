"""Canonical ``celllineage.report/1`` serialization and export (P061-T006).

Spec anchors: PROJECT_BOOK.md section 9.5 (minimal evidence witness; the
report never copies the whole raw input), section 10.3 (report schema;
generation time is stored separately and excluded from the stable result
hash), FR-10/FR-11, and acceptance anchors A7/A8/A10 in
``handoff/SPEC_FREEZE.md``.

Contract for downstream tasks (T008 CLI ``validate-report``, T009/T010 UI):

- ``canonical_json(value) -> str`` / ``canonical_json_bytes(value)``
  Deterministic JSON: keys sorted, no insignificant whitespace, tuples and
  sets normalized to lists (sets in canonical order), enums to their
  values, ``-0.0`` to ``0.0``. Finite floats use Python's shortest
  round-trip ``repr`` (via :mod:`json`), so the same computed value always
  serializes byte-identically. Non-finite floats have no JSON form; they
  are encoded as the strings ``"Infinity"`` / ``"-Infinity"`` / ``"NaN"``
  so hashing never crashes on a stray evidence value, and
  :func:`validate_report_dict` flags them in a report document.
- ``report_to_dict(report) -> dict`` -- the report as a plain dict with the
  ``schema`` key spelled as in section 10.3 and issues in canonical order.
- ``report_hash(report) -> str`` -- SHA-256 of the canonical form of
  ``{schema, project_version, input_sha256, config_sha256, summary,
  issues, graph}`` with issues canonically ordered. ``run_metadata``
  (including generation time) is excluded, so the same input and config
  always produce the same hash (A7) even though each run is timestamped.
  Accepts an :class:`AuditReport` or an already-parsed report dict, so a
  re-read ``report.json`` can be re-hashed for verification.
- ``export_report(report, output_dir, formats=("json", "csv", "html"))``
  Writes ``report.json`` / ``issues.csv`` / ``report.html`` and returns an
  :class:`ExportManifest`. The HTML file is standalone: embedded CSS, no
  scripts, no external resources of any kind (A8).
- ``validate_report_dict(data) -> list[str]`` -- schema validation for the
  CLI ``validate-report`` command. Returns a list of human-readable
  problems; an empty list means valid. Beyond field/type checks it
  verifies the severity enum, the ``celllineage.report/1`` schema string,
  64-hex input/config hashes, unique ``issue_id`` values, and that the
  summary severity counts match a recount of the issues (with
  ``undetermined_count`` counting ``UNDETERMINED`` + ``UNASSESSED``).

Issue ordering (shared with :mod:`celllineage.core.audit`): by
``(sequence_id, rule_id, track_ids, frame_range, severity, issue_id)``
with numeric track ids ordered numerically, matching the rule modules.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from celllineage.core.graph import track_sort_key
from celllineage.core.types import REPORT_SCHEMA, AuditReport, Issue, Severity

__all__ = [
    "CSV_COLUMNS",
    "ExportManifest",
    "canonical_json",
    "canonical_json_bytes",
    "canonicalize",
    "export_report",
    "issue_sort_key",
    "report_hash",
    "report_to_dict",
    "sha256_canonical",
    "validate_report_dict",
]

#: ``issues.csv`` columns, aligned with the section 10.3 issue fields.
#: ``frame_range`` is split into ``frame_start``/``frame_end`` (blank when
#: the issue has no frame range); ``track_ids`` is ``;``-joined,
#: ``evidence`` is canonical JSON, ``limitations`` is `` | ``-joined.
CSV_COLUMNS: tuple[str, ...] = (
    "issue_id",
    "rule_id",
    "severity",
    "sequence_id",
    "track_ids",
    "frame_start",
    "frame_end",
    "evidence",
    "explanation",
    "limitations",
)

_FORMAT_FILENAMES = {"json": "report.json", "csv": "issues.csv", "html": "report.html"}

_SEVERITY_RANK = {
    Severity.ERROR: 0,
    Severity.WARN: 1,
    Severity.UNDETERMINED: 2,
    Severity.UNASSESSED: 3,
    Severity.INFO: 4,
}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


# ---------------------------------------------------------------------------
# Canonical JSON
# ---------------------------------------------------------------------------


def canonicalize(value: Any) -> Any:
    """Return ``value`` in canonical JSON-ready form (see module docstring)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return 0.0 if value == 0.0 else value  # normalize -0.0
    if isinstance(value, Enum):
        return canonicalize(value.value)
    if isinstance(value, BaseModel):
        return canonicalize(value.model_dump(by_alias=True))
    if isinstance(value, Mapping):
        return {str(key): canonicalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonicalize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [canonicalize(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"value of type {type(value).__name__} is not canonicalizable")


def canonical_json(value: Any) -> str:
    """Canonical JSON text: sorted keys, compact separators, ASCII-safe."""
    return json.dumps(
        canonicalize(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def canonical_json_bytes(value: Any) -> bytes:
    """Canonical JSON as UTF-8 bytes (the exact bytes that get hashed)."""
    return canonical_json(value).encode("utf-8")


def sha256_canonical(value: Any) -> str:
    """SHA-256 hex digest of the canonical JSON form of ``value``."""
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


# ---------------------------------------------------------------------------
# Issue ordering and report dict / hash
# ---------------------------------------------------------------------------


def issue_sort_key(issue: Issue) -> tuple[Any, ...]:
    """Canonical deterministic ordering key for one issue."""
    return (
        issue.sequence_id,
        issue.rule_id,
        tuple(track_sort_key(track_id) for track_id in issue.track_ids),
        issue.frame_range if issue.frame_range is not None else (-1, -1),
        _SEVERITY_RANK[issue.severity],
        issue.issue_id,
    )


def _issue_dict_sort_key(issue: Mapping[str, Any]) -> tuple[Any, ...]:
    frame_range = issue.get("frame_range")
    frames = (
        (int(frame_range[0]), int(frame_range[1]))
        if isinstance(frame_range, (list, tuple)) and len(frame_range) == 2
        else (-1, -1)
    )
    try:
        severity_rank = _SEVERITY_RANK[Severity(str(issue.get("severity")))]
    except ValueError:
        severity_rank = len(_SEVERITY_RANK)
    track_ids = issue.get("track_ids") or ()
    return (
        str(issue.get("sequence_id", "")),
        str(issue.get("rule_id", "")),
        tuple(track_sort_key(str(track_id)) for track_id in track_ids),
        frames,
        severity_rank,
        str(issue.get("issue_id", "")),
    )


def report_to_dict(report: AuditReport) -> dict[str, Any]:
    """Plain-dict form of ``report`` with issues in canonical order."""
    data = canonicalize(report)
    assert isinstance(data, dict)
    issues = data.get("issues") or []
    data["issues"] = sorted(issues, key=_issue_dict_sort_key)
    return data


def report_hash(report: AuditReport | Mapping[str, Any]) -> str:
    """Stable result hash (A7): canonical issues + summary, no run metadata.

    Generation time and every other ``run_metadata`` field are excluded, so
    re-running the same input with the same config reproduces this hash
    exactly, and re-reading an exported ``report.json`` re-hashes to the
    same value.
    """
    data = report_to_dict(report) if isinstance(report, AuditReport) else dict(report)
    issues = sorted(data.get("issues") or [], key=_issue_dict_sort_key)
    payload = {
        "schema": data.get("schema"),
        "project_version": data.get("project_version"),
        "input_sha256": data.get("input_sha256"),
        "config_sha256": data.get("config_sha256"),
        "summary": data.get("summary"),
        "issues": issues,
        "graph": data.get("graph"),
    }
    return sha256_canonical(payload)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExportManifest:
    """Result of :func:`export_report`: which files were written where."""

    output_dir: Path
    files: dict[str, Path] = field(default_factory=dict)  # format -> path
    report_hash: str = ""
    issue_count: int = 0

    @property
    def formats(self) -> tuple[str, ...]:
        """Exported formats, in the order they were requested."""
        return tuple(self.files)

    @property
    def paths(self) -> tuple[Path, ...]:
        """Written file paths, in format order."""
        return tuple(self.files.values())

    def path_for(self, format_name: str) -> Path | None:
        """Path written for ``format_name``, or ``None`` if not exported."""
        return self.files.get(format_name)


def _render_json(report: AuditReport) -> str:
    data = report_to_dict(report)
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _render_csv(report: AuditReport) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for issue in sorted(report.issues, key=issue_sort_key):
        frame_start, frame_end = issue.frame_range if issue.frame_range is not None else ("", "")
        writer.writerow(
            [
                issue.issue_id,
                issue.rule_id,
                issue.severity.value,
                issue.sequence_id,
                ";".join(issue.track_ids),
                frame_start,
                frame_end,
                canonical_json(issue.evidence),
                issue.explanation,
                " | ".join(issue.limitations),
            ]
        )
    return buffer.getvalue()


_HONESTY_BOUNDARY = (
    "Honest boundary: this tool audits an exported tracking table; it does "
    "not re-segment images, re-track cells, or repair trajectories. Its "
    "validation used synthetic data only, so findings on any real export "
    "are review candidates, not biological conclusions. A pairwise "
    "ID-swap candidate only means the swapped assignment fits "
    "constant-velocity motion better; it is not proof of an identity "
    "exchange. UNDETERMINED and UNASSESSED are abstentions, not passes: "
    "a smooth identity exchange with no coordinate signature cannot be "
    "identified from coordinates and IDs alone and must remain "
    "UNDETERMINED. Each issue carries only its minimal evidence witness; "
    "the raw input table is not copied into this report."
)

_HTML_CSS = """
body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
       margin: 2rem auto; max-width: 1100px; padding: 0 1rem;
       color: #1a1a1a; background: #ffffff; line-height: 1.45; }
h1 { font-size: 1.4rem; } h2 { font-size: 1.1rem; margin-top: 2rem; }
table { border-collapse: collapse; width: 100%; margin: 0.5rem 0 1rem; }
th, td { border: 1px solid #d0d0d0; padding: 0.35rem 0.5rem;
         text-align: left; vertical-align: top; font-size: 0.9rem; }
th { background: #f2f2f2; }
code { font-family: ui-monospace, Consolas, monospace; font-size: 0.82rem;
       word-break: break-all; }
.sev-ERROR { color: #b00020; font-weight: 700; }
.sev-WARN { color: #b26a00; font-weight: 700; }
.sev-UNDETERMINED, .sev-UNASSESSED { color: #666666; font-weight: 700; }
.sev-INFO { color: #555555; }
.boundary { border: 1px solid #d0d0d0; background: #fafafa;
            padding: 0.75rem 1rem; }
""".strip()


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _render_html(report: AuditReport) -> str:
    summary = report.summary
    metadata = report.run_metadata
    summary_rows = [
        ("Sequences", summary.sequences),
        ("Detections", summary.detections),
        ("Tracklets", summary.tracklets),
        ("Lineage components", summary.lineage_components),
        ("Errors (ERROR)", summary.error_count),
        ("Warnings (WARN)", summary.warning_count),
        (
            "Undetermined (UNDETERMINED + UNASSESSED)",
            summary.undetermined_count,
        ),
        ("Issues total", len(report.issues)),
    ]
    meta_rows = [
        ("Report schema", report.schema_),
        ("Project version", report.project_version),
        ("Ruleset", metadata.get("ruleset", "")),
        ("Input SHA-256", report.input_sha256),
        ("Config SHA-256", report.config_sha256),
        ("Report hash (excludes generation time)", report_hash(report)),
        ("Generated at (UTC)", metadata.get("generated_at", "")),
    ]
    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>CellLineage audit report</title>",
        f"<style>{_HTML_CSS}</style>",
        "</head>",
        "<body>",
        "<h1>CellLineage audit report</h1>",
        "<h2>Summary</h2>",
        "<table><tr><th>Metric</th><th>Count</th></tr>",
    ]
    parts.extend(
        f"<tr><td>{_esc(name)}</td><td>{_esc(value)}</td></tr>" for name, value in summary_rows
    )
    parts.append("</table>")
    parts.append("<h2>Run metadata</h2>")
    parts.append("<table><tr><th>Field</th><th>Value</th></tr>")
    parts.extend(
        f"<tr><td>{_esc(name)}</td><td><code>{_esc(value)}</code></td></tr>"
        for name, value in meta_rows
    )
    parts.append("</table>")
    parts.append(f'<div class="boundary"><p>{_esc(_HONESTY_BOUNDARY)}</p></div>')
    parts.append("<h2>Issues</h2>")
    if report.issues:
        parts.append(
            "<table><tr><th>Severity</th><th>Rule</th><th>Sequence</th>"
            "<th>Track IDs</th><th>Frames</th><th>Explanation</th>"
            "<th>Evidence</th><th>Limitations</th></tr>"
        )
        for issue in sorted(report.issues, key=issue_sort_key):
            frames = (
                f"{issue.frame_range[0]}-{issue.frame_range[1]}"
                if issue.frame_range is not None
                else ""
            )
            parts.append(
                "<tr>"
                f'<td class="sev-{_esc(issue.severity.value)}">'
                f"{_esc(issue.severity.value)}</td>"
                f"<td><code>{_esc(issue.rule_id)}</code><br>"
                f"<code>{_esc(issue.issue_id)}</code></td>"
                f"<td>{_esc(issue.sequence_id)}</td>"
                f"<td>{_esc(', '.join(issue.track_ids))}</td>"
                f"<td>{_esc(frames)}</td>"
                f"<td>{_esc(issue.explanation)}</td>"
                f"<td><code>{_esc(canonical_json(issue.evidence))}</code></td>"
                f"<td>{_esc(' | '.join(issue.limitations))}</td>"
                "</tr>"
            )
        parts.append("</table>")
    else:
        parts.append("<p>No issues.</p>")
    parts.extend(["</body>", "</html>", ""])
    return "\n".join(parts)


_RENDERERS = {"json": _render_json, "csv": _render_csv, "html": _render_html}


def export_report(
    report: AuditReport,
    output_dir: str | Path,
    formats: Iterable[str] = ("json", "csv", "html"),
) -> ExportManifest:
    """Write ``report`` to ``output_dir`` in each requested format.

    Filenames are fixed (``report.json``, ``issues.csv``, ``report.html``).
    Each file is written to a temporary sibling and atomically renamed, so
    an interrupted export never leaves a truncated report behind. The
    report contains only minimal evidence witnesses, never a copy of the
    raw input table (section 9.5).
    """
    if report.schema_ != REPORT_SCHEMA:
        raise ValueError(
            f"unsupported report schema {report.schema_!r}; expected {REPORT_SCHEMA!r}"
        )
    requested: list[str] = []
    for format_name in formats:
        normalized_name = str(format_name).lower()
        if normalized_name not in _FORMAT_FILENAMES:
            raise ValueError(
                f"unknown export format {format_name!r}; "
                f"expected one of {sorted(_FORMAT_FILENAMES)}"
            )
        if normalized_name not in requested:
            requested.append(normalized_name)
    if not requested:
        raise ValueError("at least one export format is required")

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}
    for format_name in requested:
        target = directory / _FORMAT_FILENAMES[format_name]
        temporary = directory / f".{target.name}.tmp"
        temporary.write_text(_RENDERERS[format_name](report), encoding="utf-8")
        temporary.replace(target)
        files[format_name] = target
    return ExportManifest(
        output_dir=directory,
        files=files,
        report_hash=report_hash(report),
        issue_count=len(report.issues),
    )


# ---------------------------------------------------------------------------
# Schema validation (for the T008 CLI validate-report command)
# ---------------------------------------------------------------------------

_TOP_LEVEL_KEYS = {
    "schema",
    "project_version",
    "input_sha256",
    "config_sha256",
    "summary",
    "issues",
    "graph",
    "run_metadata",
}
_SUMMARY_KEYS = {
    "sequences",
    "detections",
    "tracklets",
    "lineage_components",
    "error_count",
    "warning_count",
    "undetermined_count",
}
_ISSUE_KEYS = {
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
_NODE_KEYS = {"sequence_id", "track_id", "start_frame", "end_frame", "parent_track_id"}
_EDGE_KEYS = {"sequence_id", "parent_track_id", "child_track_id"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_keys(errors: list[str], where: str, data: Mapping[str, Any], expected: set[str]) -> None:
    for key in sorted(expected - set(data)):
        errors.append(f"{where}: missing required field {key!r}")
    for key in sorted(set(data) - expected):
        errors.append(f"{where}: unexpected field {key!r}")


def _check_non_finite(errors: list[str], where: str, value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        errors.append(f"{where}: non-finite number {value!r} is not valid JSON data")
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _check_non_finite(errors, f"{where}.{key}", item)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _check_non_finite(errors, f"{where}[{index}]", item)


def validate_report_dict(data: Any) -> list[str]:
    """Validate a parsed report document against ``celllineage.report/1``.

    Returns a list of problems (empty when valid); never raises on bad
    input, so the CLI can print every problem at once. Checks, beyond
    presence/types: the schema string, 64-hex input/config hashes, the
    severity enum, frame-range sanity, unique issue ids, graph node/edge
    shapes, absence of non-finite numbers, and summary severity counts
    matching a recount (``undetermined_count`` = UNDETERMINED + UNASSESSED;
    INFO issues count toward none of the three).
    """
    errors: list[str] = []
    if not isinstance(data, Mapping):
        return [f"report: expected a JSON object, got {type(data).__name__}"]
    _check_keys(errors, "report", data, _TOP_LEVEL_KEYS)

    if data.get("schema") != REPORT_SCHEMA:
        errors.append(f"report.schema: expected {REPORT_SCHEMA!r}, got {data.get('schema')!r}")
    if not isinstance(data.get("project_version"), str) or not data.get("project_version"):
        errors.append("report.project_version: expected a non-empty string")
    for field_name in ("input_sha256", "config_sha256"):
        value = data.get(field_name)
        if not isinstance(value, str) or not _HEX64.match(value):
            errors.append(
                f"report.{field_name}: expected 64 lowercase hex characters, got {value!r}"
            )
    if not isinstance(data.get("run_metadata"), Mapping):
        errors.append("report.run_metadata: expected an object")

    summary = data.get("summary")
    if not isinstance(summary, Mapping):
        errors.append("report.summary: expected an object")
        summary = {}
    else:
        _check_keys(errors, "report.summary", summary, _SUMMARY_KEYS)
        for key in sorted(_SUMMARY_KEYS & set(summary)):
            if not _is_int(summary[key]) or summary[key] < 0:
                errors.append(
                    f"report.summary.{key}: expected a non-negative integer, got {summary[key]!r}"
                )

    issues = data.get("issues")
    if not isinstance(issues, list):
        errors.append("report.issues: expected a list")
        issues = []
    seen_ids: set[str] = set()
    recount = {"error_count": 0, "warning_count": 0, "undetermined_count": 0}
    for index, issue in enumerate(issues):
        where = f"report.issues[{index}]"
        if not isinstance(issue, Mapping):
            errors.append(f"{where}: expected an object")
            continue
        _check_keys(errors, where, issue, _ISSUE_KEYS)
        for field_name in ("issue_id", "rule_id", "sequence_id", "explanation"):
            if not isinstance(issue.get(field_name), str) or (
                field_name != "explanation" and not issue.get(field_name)
            ):
                errors.append(f"{where}.{field_name}: expected a non-empty string")
        issue_id = issue.get("issue_id")
        if isinstance(issue_id, str):
            if issue_id in seen_ids:
                errors.append(f"{where}.issue_id: duplicate issue_id {issue_id!r}")
            seen_ids.add(issue_id)
        severity = issue.get("severity")
        if severity not in {member.value for member in Severity}:
            errors.append(
                f"{where}.severity: expected one of "
                f"{sorted(member.value for member in Severity)}, got {severity!r}"
            )
        elif severity == Severity.ERROR.value:
            recount["error_count"] += 1
        elif severity == Severity.WARN.value:
            recount["warning_count"] += 1
        elif severity in (Severity.UNDETERMINED.value, Severity.UNASSESSED.value):
            recount["undetermined_count"] += 1
        track_ids = issue.get("track_ids")
        if not isinstance(track_ids, list) or not all(
            isinstance(track_id, str) for track_id in track_ids
        ):
            errors.append(f"{where}.track_ids: expected a list of strings")
        frame_range = issue.get("frame_range")
        if frame_range is not None and not (
            isinstance(frame_range, list)
            and len(frame_range) == 2
            and all(_is_int(frame) and frame >= 0 for frame in frame_range)
            and frame_range[0] <= frame_range[1]
        ):
            errors.append(
                f"{where}.frame_range: expected null or [start, end] with "
                f"0 <= start <= end, got {frame_range!r}"
            )
        if not isinstance(issue.get("evidence"), Mapping):
            errors.append(f"{where}.evidence: expected an object")
        limitations = issue.get("limitations")
        if not isinstance(limitations, list) or not all(
            isinstance(item, str) for item in limitations
        ):
            errors.append(f"{where}.limitations: expected a list of strings")
        _check_non_finite(errors, where, issue)

    for key, counted in recount.items():
        if _is_int(summary.get(key)) and summary[key] != counted:
            errors.append(
                f"report.summary.{key}: summary says {summary[key]} but issues recount to {counted}"
            )

    graph = data.get("graph")
    if not isinstance(graph, Mapping):
        errors.append("report.graph: expected an object")
    else:
        _check_keys(errors, "report.graph", graph, {"nodes", "edges"})
        nodes = graph.get("nodes")
        if not isinstance(nodes, list):
            errors.append("report.graph.nodes: expected a list")
        else:
            for index, node in enumerate(nodes):
                where = f"report.graph.nodes[{index}]"
                if not isinstance(node, Mapping):
                    errors.append(f"{where}: expected an object")
                    continue
                _check_keys(errors, where, node, _NODE_KEYS)
                for field_name in ("sequence_id", "track_id"):
                    if not isinstance(node.get(field_name), str) or not node.get(field_name):
                        errors.append(f"{where}.{field_name}: expected a non-empty string")
                for field_name in ("start_frame", "end_frame"):
                    if not _is_int(node.get(field_name)) or node[field_name] < 0:
                        errors.append(f"{where}.{field_name}: expected a non-negative integer")
                parent = node.get("parent_track_id")
                if parent is not None and not isinstance(parent, str):
                    errors.append(f"{where}.parent_track_id: expected a string or null")
        edges = graph.get("edges")
        if not isinstance(edges, list):
            errors.append("report.graph.edges: expected a list")
        else:
            for index, edge in enumerate(edges):
                where = f"report.graph.edges[{index}]"
                if not isinstance(edge, Mapping):
                    errors.append(f"{where}: expected an object")
                    continue
                _check_keys(errors, where, edge, _EDGE_KEYS)
                for field_name in sorted(_EDGE_KEYS):
                    if not isinstance(edge.get(field_name), str) or not edge.get(field_name):
                        errors.append(f"{where}.{field_name}: expected a non-empty string")

    _check_non_finite(errors, "report.run_metadata", data.get("run_metadata"))
    return errors
