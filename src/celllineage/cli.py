"""Command-line interface: audit / synthetic / validate-report / version.

Spec anchors: PROJECT_BOOK.md section 4 (user flow), section 10.2/10.3
(interfaces and the ``celllineage.report/1`` schema), FR-11 (export
``report.json`` / ``issues.csv`` / ``report.html``), and
IMPLEMENTATION_PLAN.md section 2.2 (command contract), section 4.3
(CLI contract) and task card T008.

Exit-code semantics (also shown by ``--help``):

- ``audit``: 0 = audit ran, no ERROR issue; 1 = audit ran, at least one
  ERROR issue (WARN / UNDETERMINED / UNASSESSED alone do not fail the
  gate); 2 = input or usage error, with a readable message on stderr
  and no report written.
- ``synthetic``: 0 = fixtures, manifest and demo written; 2 = usage or
  output error.
- ``validate-report``: 0 = the file is a valid ``celllineage.report/1``
  document; 1 = the file parsed as JSON but is not a valid report
  (every problem is printed); 2 = file missing or not valid JSON.
- ``version`` / ``--version`` / ``--help``: 0. Unknown arguments are
  rejected by argparse with exit code 2.

Provenance: the report's top-level ``input_sha256`` is the hash of the
*normalized* input (see :mod:`celllineage.core.audit`). The SHA-256 of
the raw input file bytes is a different value, always spelled
``input_file_sha256`` -- in ``run_metadata`` (with the file name, size
and resolved column map; run metadata is excluded from the stable
report hash by design) and in the ``audit`` stdout summary line, which
prints ``input_file_sha256=<raw file SHA>`` and never reuses the
top-level field's name for it (T013 review P2-7).

Everything runs locally and offline; the input file is only read.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from celllineage import __version__
from celllineage.core.audit import run_audit
from celllineage.core.normalize import normalize_table
from celllineage.core.report import export_report, validate_report_dict
from celllineage.core.types import AuditConfig, ColumnMap
from celllineage.io.csv import PRESETS, CsvInputError, CsvTable, read_csv_table
from celllineage.synthetic.generator import (
    DEFAULT_FIXTURE_COUNT,
    DEFAULT_SEED,
    build_manifest,
    generate_fixtures,
)

__all__ = ["build_parser", "demo_csv_text", "main"]

_EXPORT_FORMATS = ("json", "csv", "html")


# ---------------------------------------------------------------------------
# Synthetic demo (hand-written rows; labelled synthetic, seed-independent)
# ---------------------------------------------------------------------------


def demo_csv_text() -> str:
    """Return the synthetic demo CSV: one ERROR, one WARN, one UNDETERMINED.

    Hand-written synthetic rows (sequence ``SYN-DEMO``), built so a first
    run shows all three outcomes within seconds (PROJECT_BOOK section
    6.3):

    - track 10 repeats frame 4 -> ``STRUCT.DUPLICATE_TRACK_FRAME`` ERROR;
    - track 20 is missing frames 4-8 (5 missing > the default
      ``max_gap_frames=2``) -> ``TIME.GAP_EXCEEDED`` WARN;
    - tracks 30/31 move together 0.12 px apart, far inside one step
      length, so identity cannot be resolved from coordinates alone ->
      ``MOTION.PAIRWISE_ID_SWAP_CANDIDATE`` UNDETERMINED (an abstention,
      never a confirmed ID swap; section 9.4).

    The demo is fixed illustrative data: it does not depend on the
    synthetic seed or fixture count, and it is not real tracking data.
    """
    rows: list[tuple[str, int, str, float, float]] = []
    jitter = (-0.03, 0.0, 0.03)
    for frame in range(10):
        rows.append(("SYN-DEMO", frame, "10", 10.0 + 1.5 * frame + jitter[frame % 3], 20.0))
    # Duplicate observation of track 10 at frame 4 (the hard error).
    rows.append(("SYN-DEMO", 4, "10", 10.0 + 1.5 * 4 + 0.5, 20.4))
    for frame in (*range(4), *range(9, 15)):
        rows.append(("SYN-DEMO", frame, "20", 10.0 + 1.2 * frame + jitter[frame % 3], 60.0))
    for frame in range(10):
        x = 10.0 + 2.0 * frame + jitter[frame % 3]
        rows.append(("SYN-DEMO", frame, "30", x, 100.0))
        rows.append(("SYN-DEMO", frame, "31", x, 100.12))
    rows.sort(key=lambda row: (row[1], int(row[2])))

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "sequence_id",
            "frame",
            "track_id",
            "x",
            "y",
            "parent_track_id",
            "event",
            "area",
            "mean_intensity",
        ]
    )
    for sequence_id, frame, track_id, x, y in rows:
        writer.writerow(
            [sequence_id, frame, track_id, f"{x:.4f}", f"{y:.4f}", "", "", "25.0", "0.80"]
        )
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser (``--help`` documents exit codes)."""
    parser = argparse.ArgumentParser(
        prog="celllineage",
        description=(
            "Deterministic quality gate for cell-tracking output tables. "
            "Local and offline; validation is synthetic-only and unobservable "
            "ID swaps are reported as UNDETERMINED, never confirmed."
        ),
        epilog=(
            "Exit codes: audit 0=no ERROR issue, 1=ERROR issue found, "
            "2=input/usage error; synthetic 0=written, 2=usage/output error; "
            "validate-report 0=valid, 1=invalid report (problems printed), "
            "2=file missing or not JSON."
        ),
    )
    parser.add_argument("--version", action="version", version=f"celllineage {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    audit = subparsers.add_parser(
        "audit",
        help="audit a trajectory CSV and export report.json/issues.csv/report.html",
        description=(
            "Audit a trajectory CSV. Exit 0 when no ERROR issue is found, "
            "1 when at least one ERROR issue is found (WARN/UNDETERMINED "
            "alone still exit 0), 2 on input/usage errors. The stdout "
            "summary prints input_file_sha256 (SHA-256 of the raw input "
            "file bytes, also in run_metadata); the report's top-level "
            "input_sha256 is the different normalized-input hash."
        ),
    )
    audit.add_argument("input", help="trajectory CSV file (UTF-8, comma or tab, <= 50 MiB)")
    audit.add_argument("--output", required=True, help="output directory for the report files")
    audit.add_argument(
        "--map",
        default="identity",
        metavar="MAP",
        help=(
            "column mapping: 'identity' (canonical column names), 'trackmate' "
            "(TrackMate spots-in-tracks preset), or a path to a JSON file "
            "mapping canonical fields to source columns, e.g. "
            "presets/trackmate_csv.json (default: identity)"
        ),
    )
    audit.add_argument(
        "--max-gap-frames",
        type=int,
        default=2,
        metavar="N",
        help="missing frames allowed between observations before TIME.GAP_EXCEEDED (default: 2)",
    )
    audit.add_argument(
        "--strict-continuity",
        action="store_true",
        help="upgrade gap findings from WARN to ERROR",
    )
    audit.add_argument(
        "--allow-external-parents",
        action="store_true",
        help="downgrade STRUCT.PARENT_NOT_FOUND when parents may live outside the table",
    )
    audit.add_argument(
        "--coordinate-unit",
        default="px",
        metavar="UNIT",
        help="coordinate unit label, e.g. px or um (default: px)",
    )
    audit.add_argument(
        "--frame-interval",
        type=float,
        default=None,
        metavar="X",
        help="time between frames; scales motion speeds when given",
    )
    audit.add_argument(
        "--absolute-speed-limit",
        type=float,
        default=None,
        metavar="X",
        help=(
            "optional user speed limit in coordinate-unit per frame (per "
            "frame-interval time unit when --frame-interval is set); "
            "exceeding it is WARN, never ERROR. No default limit."
        ),
    )
    audit.add_argument(
        "--no-swap",
        action="store_true",
        help="disable pairwise ID-swap candidate checks",
    )
    audit.add_argument(
        "--formats",
        default=",".join(_EXPORT_FORMATS),
        metavar="LIST",
        help="comma-separated export formats from json,csv,html (default: json,csv,html)",
    )

    synthetic = subparsers.add_parser(
        "synthetic",
        help="generate synthetic fixtures, manifest and demo.csv",
        description=(
            "Generate deterministic synthetic fixtures (fixtures.jsonl), "
            "their manifest (manifest.json) and a small synthetic demo.csv "
            "containing a hard error, a soft warning and an UNDETERMINED "
            "case for a first trial run. All data is synthetic."
        ),
    )
    synthetic.add_argument(
        "--seed", type=int, default=DEFAULT_SEED, help=f"seed (default: {DEFAULT_SEED})"
    )
    synthetic.add_argument(
        "--fixtures",
        type=int,
        default=DEFAULT_FIXTURE_COUNT,
        metavar="N",
        help=f"number of fixtures (default: {DEFAULT_FIXTURE_COUNT})",
    )
    synthetic.add_argument("--output", required=True, help="output directory")

    validate = subparsers.add_parser(
        "validate-report",
        help="validate a celllineage.report/1 JSON file",
        description=(
            "Validate a report JSON file against celllineage.report/1. "
            "Fail-closed: run_metadata.report_hash must be present and "
            "match the recomputed stable hash, and summary/graph counts "
            "must recount consistently. Exit 0 when valid, 1 when "
            "invalid (every problem is printed), 2 when the file is "
            "missing or is not valid JSON."
        ),
    )
    validate.add_argument("report", help="path to report.json")

    subparsers.add_parser("version", help="print the celllineage version")
    return parser


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------


class _UsageError(ValueError):
    """Readable CLI input/usage problem; reported on stderr with exit 2."""


def _resolve_column_map(map_arg: str, table: CsvTable) -> ColumnMap:
    """Resolve ``--map`` to a ColumnMap lenient about absent optional columns.

    Mirrors the preset leniency in :mod:`celllineage.io.csv`: optional
    mapped columns that the export does not carry are dropped (they stay
    ``None`` after normalization; parents are never guessed), while a
    missing required column is a readable usage error.
    """
    if map_arg in PRESETS:
        base = PRESETS[map_arg]
    else:
        path = Path(map_arg)
        if not path.is_file():
            raise _UsageError(
                f"--map {map_arg!r} is not a known preset {sorted(PRESETS)} "
                f"and no such mapping file exists: {map_arg}"
            )
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _UsageError(f"could not read mapping file {map_arg}: {exc}") from exc
        if not isinstance(data, dict):
            raise _UsageError(
                f"mapping file {map_arg} must contain a JSON object mapping "
                "canonical fields (frame, track_id, x, y, ...) to source column names"
            )
        try:
            base = ColumnMap.model_validate(data)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in exc.errors()
            )
            raise _UsageError(f"invalid column mapping in {map_arg}: {problems}") from exc

    kept = {
        field: column
        for field, column in base.mapped_columns().items()
        if column in table.columns or field in base.required_columns()
    }
    cmap = ColumnMap.model_validate(kept)
    missing = {
        field: column
        for field, column in cmap.mapped_columns().items()
        if column not in table.columns
    }
    if missing:
        detail = ", ".join(f"{field} -> {column!r}" for field, column in sorted(missing.items()))
        raise _UsageError(
            f"mapped column(s) not found in {table.file_name}: {detail}. "
            f"Available columns: {list(table.columns)}. "
            "Fix the export or pass a matching --map."
        )
    return cmap


def _parse_formats(raw: str) -> tuple[str, ...]:
    formats: list[str] = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in _EXPORT_FORMATS:
            raise _UsageError(
                f"unknown export format {name!r} in --formats {raw!r}; "
                f"expected a comma-separated subset of {list(_EXPORT_FORMATS)}"
            )
        if name not in formats:
            formats.append(name)
    if not formats:
        raise _UsageError("--formats must name at least one of json,csv,html")
    return tuple(formats)


def _cmd_audit(args: argparse.Namespace) -> int:
    if args.max_gap_frames < 0:
        raise _UsageError(f"--max-gap-frames must be >= 0, got {args.max_gap_frames}")
    if not args.coordinate_unit.strip():
        raise _UsageError("--coordinate-unit must be a non-empty string")
    for flag, value in (
        ("--frame-interval", args.frame_interval),
        ("--absolute-speed-limit", args.absolute_speed_limit),
    ):
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise _UsageError(f"{flag} must be a positive finite number, got {value}")
    formats = _parse_formats(args.formats)

    table = read_csv_table(args.input)
    cmap = _resolve_column_map(args.map, table)
    normalized = normalize_table(
        table.rows,
        cmap,
        coordinate_unit=args.coordinate_unit,
        frame_interval=args.frame_interval,
    )
    config = AuditConfig(
        max_gap_frames=args.max_gap_frames,
        strict_continuity=args.strict_continuity,
        allow_external_parents=args.allow_external_parents,
        coordinate_unit=args.coordinate_unit,
        frame_interval=args.frame_interval,
        absolute_speed_limit=args.absolute_speed_limit,
        enable_swap_candidates=not args.no_swap,
    )
    report = run_audit(normalized, config=config)
    # Raw-file provenance lives in run_metadata: the frozen schema is
    # unchanged and run_metadata is excluded from the stable report hash.
    report = report.model_copy(
        update={
            "run_metadata": {
                **report.run_metadata,
                "input_file_name": table.file_name,
                "input_file_sha256": table.sha256,
                "input_file_size_bytes": table.size_bytes,
                "column_map": cmap.mapped_columns(),
                "map_argument": args.map,
            }
        }
    )
    manifest = export_report(report, args.output, formats=formats)

    summary = report.summary
    files = ",".join(path.name for path in manifest.paths)
    print(
        f"audit: sequences={summary.sequences} detections={summary.detections} "
        f"tracklets={summary.tracklets} errors={summary.error_count} "
        f"warnings={summary.warning_count} undetermined={summary.undetermined_count} "
        f"input_file_sha256={table.sha256} report_hash={manifest.report_hash} "
        f"output={manifest.output_dir} files={files}"
    )
    return 1 if summary.error_count > 0 else 0


# ---------------------------------------------------------------------------
# synthetic
# ---------------------------------------------------------------------------


def _cmd_synthetic(args: argparse.Namespace) -> int:
    if args.fixtures < 1:
        raise _UsageError(f"--fixtures must be >= 1, got {args.fixtures}")
    fixtures = generate_fixtures(seed=args.seed, count=args.fixtures)
    manifest = build_manifest(fixtures, seed=args.seed)

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    fixtures_path = output_dir / "fixtures.jsonl"
    with fixtures_path.open("w", encoding="utf-8") as handle:
        for fixture in fixtures:
            handle.write(
                json.dumps(fixture.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
            )
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    demo_text = demo_csv_text()
    demo_path = output_dir / "demo.csv"
    demo_path.write_text(demo_text, encoding="utf-8")
    demo_sha256 = hashlib.sha256(demo_text.encode("utf-8")).hexdigest()

    print(
        f"synthetic: seed={args.seed} fixtures={manifest['fixture_count']} "
        f"dev={manifest['dev_count']} holdout={manifest['holdout_count']} "
        f"sha256={manifest['sha256']} demo_sha256={demo_sha256} "
        f"output={output_dir} files=fixtures.jsonl,manifest.json,demo.csv "
        "(all data synthetic; demo.csv contains a hard error, a warning "
        "and an UNDETERMINED case)"
    )
    return 0


# ---------------------------------------------------------------------------
# validate-report
# ---------------------------------------------------------------------------


def _cmd_validate_report(args: argparse.Namespace) -> int:
    path = Path(args.report)
    if not path.is_file():
        raise _UsageError(f"report file not found: {args.report}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _UsageError(f"could not read report file {args.report}: {exc}") from exc
    try:
        data: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _UsageError(f"report file is not valid JSON: {args.report}: {exc}") from exc

    # Fail-closed (P2-5): validate_report_dict requires
    # run_metadata.report_hash to be present and to match the recomputed
    # stable hash, and recounts summary/graph consistency.
    problems = validate_report_dict(data)
    if problems:
        print(f"invalid: {args.report}: {len(problems)} problem(s)")
        for problem in problems:
            print(f"- {problem}")
        return 1
    issues = data.get("issues", []) if isinstance(data, dict) else []
    print(f"valid: {args.report} (celllineage.report/1, issues={len(issues)})")
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI. Returns a process exit code (see module docstring)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "version":
        print(f"celllineage {__version__}")
        return 0
    handler = {
        "audit": _cmd_audit,
        "synthetic": _cmd_synthetic,
        "validate-report": _cmd_validate_report,
    }[args.command]
    try:
        return handler(args)
    except (CsvInputError, _UsageError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
