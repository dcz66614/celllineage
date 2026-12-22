"""Command-line entry point.

T001 ships only ``--help``/``--version``. The ``audit``, ``synthetic`` and
``validate-report`` subcommands are implemented in T008/T003; until then they
exit non-zero with an explicit message instead of pretending to work.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from celllineage import __version__


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="celllineage",
        description=(
            "Deterministic quality gate for cell-tracking output tables. "
            "Local and offline; validation is synthetic-only and unobservable "
            "ID swaps are reported as UNDETERMINED, never confirmed."
        ),
    )
    parser.add_argument("--version", action="version", version=f"celllineage {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    subparsers.add_parser("audit", help="audit a trajectory CSV (implemented in T008)")
    subparsers.add_parser("synthetic", help="generate synthetic fixtures (implemented in T003)")
    subparsers.add_parser(
        "validate-report", help="validate a celllineage.report/1 JSON file (implemented in T008)"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI. Returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    print(
        f"celllineage {args.command}: not implemented yet in this build "
        "(see IMPLEMENTATION_PLAN task cards).",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
